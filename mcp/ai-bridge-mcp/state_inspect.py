"""Read-only local diagnostics. Safe to import before bridge state initialization."""
import ctypes as ct
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
import time

import platform_compat as pc


_POLICIES = {'ordinary_repo', 'state_base_parent', 'bridge_private_dir',
             'bridge_private_file', 'private_scratch_root', 'tool_state'}
_STATE_DIRS = ('jobs', 'logs', 'progress', 'runtime', 'worktrees', 'approvals', 'doctor')
_HOST_ENGINES = ('codex', 'claude', 'agy', 'opencode')
_HEX = re.compile('[0-9a-f]{64}')


def remaining(deadline):
    if deadline is None:
        return 2.0
    left = deadline - time.monotonic()
    if left <= 0:
        raise TimeoutError('inspection deadline')
    return min(left, 2.0)


def _posix_policy(row, st, policy):
    mode = stat.S_IMODE(st.st_mode)
    row.update(mode=f'{mode:04o}', actual_owner=str(st.st_uid), expected_owner=str(os.getuid()))
    if st.st_uid != os.getuid():
        return 'owner_mismatch'
    if policy == 'tool_state':
        return 'ok'
    if policy == 'bridge_private_file':
        if st.st_nlink != 1:
            return 'unsafe_permissions'
        valid = mode == 0o600
    elif policy == 'bridge_private_dir':
        valid = mode == 0o700
    else:
        valid = not mode & 0o022 and (policy == 'ordinary_repo' or mode & 0o700 == 0o700)
        if valid and policy == 'private_scratch_root' and mode & 0o077:
            row['warnings'].append('broad_read_acl')
    return 'ok' if valid else 'unsafe_permissions'


def _inspect_posix(path, row, is_dir, deadline):
    path = pc._posix_path(path, sys.platform == 'darwin')
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
    fd = os.open('/', flags)
    try:
        if path == path.parent:
            return _posix_policy(row, os.fstat(fd), row['policy']) if is_dir else 'wrong_type'
        parent = Path('/')
        for name in path.parts[1:]:
            remaining(deadline)
            child = parent / name
            try:
                st = os.lstat(name, dir_fd=fd)
            except FileNotFoundError:
                # A missing private leaf may be created in a safe, non-private base.
                outcome = _posix_policy(row, os.fstat(fd), 'state_base_parent')
                if outcome == 'ok' and not os.access('.', os.W_OK | os.X_OK, dir_fd=fd):
                    outcome = 'access_denied'
                if outcome != 'ok':
                    row['failed_component'] = str(parent)
                    return outcome
                row.update(mode=None, actual_owner=None)
                return 'missing'
            if stat.S_ISLNK(st.st_mode):
                row['failed_component'] = str(child)
                return 'unsafe_component'
            check = stat.S_ISDIR if child != path or is_dir else stat.S_ISREG
            if not check(st.st_mode):
                row['failed_component'] = str(child)
                return 'wrong_type'
            if child == path:
                return _posix_policy(row, st, row['policy'])
            if (row['policy'] not in ('ordinary_repo', 'tool_state')
                    and st.st_mode & 0o022 and not st.st_mode & stat.S_ISVTX):
                row.update(failed_component=str(child), mode=oct(stat.S_IMODE(st.st_mode)),
                           actual_owner=f'uid:{st.st_uid}')
                return 'unsafe_permissions'
            remaining(deadline)
            try:
                old, fd = fd, os.open(name, flags, dir_fd=fd)
            except PermissionError:
                row['failed_component'] = str(child)
                raise
            os.close(old)
            parent = child
    finally:
        os.close(fd)


def _check_scratch_acl(acl, owner):
    """Unlike bridge state, scratch is writable only by its owner and SYSTEM."""
    if not acl:
        raise PermissionError('missing scratch DACL')
    broad = False
    for index in range(ct.c_uint16.from_address(acl + 4).value):
        ace = pc._PTR()
        pc._check(pc._security.GetAce(acl, index, ct.byref(ace)))
        # Inherit-only grants still apply to files created in scratch.
        kind = ct.c_ubyte.from_address(ace.value).value
        if kind in (1, 6, 10, 12):
            continue
        if kind != 0:
            raise PermissionError('unsupported scratch ACE')
        sid = ace.value + 8
        if pc._security.EqualSid(sid, owner) or pc._security.IsWellKnownSid(sid, 22):
            continue
        mask = pc._DWORD.from_address(ace.value + 4).value
        if mask & ~0xa01200a9:  # only generic/file read and execute
            raise PermissionError('shared scratch write access')
        broad |= bool(mask)
    return ['broad_read_acl'] if broad else []


def _windows_policy(path, row, policy, is_dir, identity, deadline, creating=False):
    private = policy not in ('ordinary_repo', 'tool_state')
    flags = pc._BACKUP | pc._NOFOLLOW
    if policy != 'ordinary_repo':
        remaining(deadline)
        with pc._owned(pc._create_file(path, pc._ATTR | pc._READ_CONTROL, flags=flags)) as h:
            info = pc._file_info(h, is_dir)
            if info.identity != identity:
                return 'unsafe_component'
            scratch = policy == 'private_scratch_root'
            owner, acl, sd = pc._PTR(), pc._PTR(), pc._PTR()
            code = pc._security.GetSecurityInfo(h, 1, 5 if scratch else 1, ct.byref(owner), None,
                                                ct.byref(acl) if scratch else None, None, ct.byref(sd))
            if code:
                raise ct.WinError(code)
            try:
                user = pc.current_user_id()
                actual = pc._sid_text(pc._check(owner.value))
                row.update(actual_owner=pc.format_owner_sid(actual, user),
                           expected_owner=pc.format_owner_sid(user, user))
                if not is_dir and private and info.links != 1:
                    return 'unsafe_permissions'
                if scratch or policy == 'tool_state':
                    if actual != user:
                        return 'owner_mismatch'
                    if scratch:
                        row['warnings'].extend(_check_scratch_acl(acl.value, owner.value))
                else:
                    remaining(deadline)
                    pc._verify_handle(h, is_dir, state_base=True)
            except PermissionError as exc:
                if exc.errno is not None:
                    raise
                if row['actual_owner'] != row['expected_owner']:
                    return 'owner_mismatch'
                return 'unsafe_permissions'
            finally:
                pc._kernel.LocalFree(sd)
    if private or creating:
        remaining(deadline)
        access = (1 | 2 | 4 if is_dir else pc._READ | pc._WRITE) | pc._ATTR | pc._READ_CONTROL
        with pc._owned(pc._create_file(path, access, share=pc._SHARE_ALL,
                                       disposition=pc._OPEN_EXISTING, flags=flags)) as h:
            if pc._file_info(h, is_dir).identity != identity:
                return 'unsafe_component'
    return 'ok'


def _inspect_windows(path, row, is_dir, deadline):
    target = pc._windows_path(path)
    parent = None
    for current in (*reversed(target.parents), target):
        remaining(deadline)
        try:
            h = pc._create_file(current, pc._ATTR, flags=pc._BACKUP | pc._NOFOLLOW)
        except FileNotFoundError:
            if parent is None:
                return 'access_denied'
            policy = row['policy']
            if policy in ('bridge_private_dir', 'bridge_private_file', 'private_scratch_root'):
                policy = 'state_base_parent'
            row['failed_component'] = str(current.parent)
            outcome = _windows_policy(current.parent, row, policy, True, parent, deadline, creating=True)
            if outcome != 'ok':
                return outcome
            row.pop('failed_component')
            row['actual_owner'] = None
            return 'missing'
        with pc._owned(h):
            info = pc._file_info(h, allow_symlink=True)
            if info.attributes & pc._REPARSE:
                row['failed_component'] = str(current)
                return 'unsafe_component'
            if bool(info.attributes & pc._DIRECTORY) != (current != target or is_dir):
                row['failed_component'] = str(current)
                return 'wrong_type'
            parent = info.identity
            if current == target:
                return _windows_policy(current, row, row['policy'], is_dir, parent, deadline)


def inspect_path(path, *, policy, expected_type='dir', deadline=None):
    if policy not in _POLICIES or expected_type not in ('dir', 'file'):
        raise ValueError('unsupported inspection policy or type')
    row = dict(path=str(path), policy=policy, outcome='unknown', reason=None,
               actual_owner=None, expected_owner=None, warnings=[])
    if not pc.IS_WINDOWS:
        row['mode'] = None
    is_dir = policy != 'bridge_private_file' and (policy != 'tool_state' or expected_type == 'dir')
    try:
        remaining(deadline)
        if not pc.is_local_absolute_path(path):
            raise ValueError('local absolute path required')
        inspect = _inspect_windows if pc.IS_WINDOWS else _inspect_posix
        row['outcome'] = inspect(path, row, is_dir, deadline)
    except TimeoutError:
        row['reason'] = 'deadline'
    except (ValueError, OverflowError):
        row['outcome'] = 'unsafe_component'
    except NotADirectoryError:
        row['outcome'] = 'wrong_type'
    except PermissionError:
        row['outcome'] = 'access_denied'
    except OSError:
        row['reason'] = 'metadata_unavailable'
    if row['outcome'] not in ('ok', 'missing') and not row['reason']:
        row['reason'] = row['outcome']
    return row


def inspect_state_tree(state_dir, *, extra_dirs=(), relevant_files=(), include_by_repo=False, deadline=None):
    state = Path(state_dir)
    paths = [(state.parent, 'state_base_parent'), (state, 'bridge_private_dir')]
    dirs = list(_STATE_DIRS)
    if include_by_repo:
        dirs.append('jobs/by-repo')
    paths.extend((state / name, 'bridge_private_dir') for name in dirs)
    paths.extend((state / name, 'bridge_private_dir') for name in extra_dirs)
    paths.extend((state / name, 'bridge_private_file') for name in relevant_files)
    rows = []
    for path, policy in paths:
        rows.append(inspect_path(path, policy=policy, deadline=deadline))
        if rows[-1]['reason'] == 'deadline':
            break
    return rows


def _hash(value):
    if not isinstance(value, str) or not value.strip():
        raise ValueError('empty scope')
    return hashlib.sha256(value.strip().encode()).hexdigest()


def local_execution_scope(*, deadline=None):
    """Hash local identifiers at the source. Do not expose raw machine identifiers."""
    try:
        remaining(deadline)
        if pc.IS_WINDOWS:
            import winreg
            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r'SOFTWARE\Microsoft\Cryptography') as key:
                machine = winreg.QueryValueEx(key, 'MachineGuid')[0]
            remaining(deadline)
            session = pc.windows_process_context()['win_session_id']
            if type(session) is not int or not 0 <= session < 2**32:
                return None
            return dict(platform='windows', machine_scope=_hash(machine), win_session_id=session)
        if sys.platform == 'linux':
            for path in ('/etc/machine-id', '/var/lib/dbus/machine-id'):
                remaining(deadline)
                try:
                    machine = _hash(Path(path).read_text(encoding='ascii'))
                    break
                except (OSError, ValueError):
                    continue
            else:
                return None
            remaining(deadline)
            boot = Path('/proc/sys/kernel/random/boot_id').read_text(encoding='ascii')
            remaining(deadline)
            return dict(platform='linux', machine_scope=machine, boot_scope=_hash(boot),
                        pid_ns=_hash(os.readlink('/proc/self/ns/pid')))
        if sys.platform == 'darwin':
            def sysctl(name):
                proc = subprocess.run(['/usr/sbin/sysctl', '-n', name], stdin=subprocess.DEVNULL,
                                      stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True,
                                      timeout=remaining(deadline), check=True)
                return _hash(proc.stdout)
            return dict(platform='darwin', machine_scope=sysctl('kern.uuid'),
                        boot_scope=sysctl('kern.bootsessionuuid'))
    except (ImportError, OSError, ValueError, KeyError, subprocess.SubprocessError):
        return None


def _valid_scope(scope):
    if not isinstance(scope, dict) or scope.get('platform') not in ('windows', 'linux', 'darwin'):
        return False
    fields = ['machine_scope']
    if scope['platform'] == 'windows':
        session = scope.get('win_session_id')
        if type(session) is not int or not 0 <= session < 2**32:
            return False
    else:
        fields.append('boot_scope')
        if scope['platform'] == 'linux':
            fields.append('pid_ns')
    return all(isinstance(scope.get(key), str) and _HEX.fullmatch(scope[key]) for key in fields)


def execution_scope_matches(recorded, current):
    if not _valid_scope(recorded) or not _valid_scope(current):
        return 'unknown'
    if any(recorded.get(k) != current.get(k) for k in ('platform', 'machine_scope', 'pid_ns', 'win_session_id')):
        return 'mismatch'
    if recorded['platform'] != 'windows' and recorded['boot_scope'] != current['boot_scope']:
        return 'rebooted'
    return 'match'


def _git_env():
    path = os.pathsep.join(p for p in os.environ.get('PATH', '').split(os.pathsep)
                           if pc.is_local_absolute_path(p))
    env = dict(PATH=path or (pc.default_system_path() if pc.IS_WINDOWS else
                            '/usr/local/bin:/opt/homebrew/bin:/usr/bin:/bin:/usr/sbin:/sbin'),
               HOME=str(Path.home()), LANG=os.environ.get('LANG', 'en_US.UTF-8'), LC_ALL='C',
               GIT_TERMINAL_PROMPT='0', GIT_OPTIONAL_LOCKS='0', GIT_CONFIG_NOSYSTEM='1',
               GIT_CONFIG_GLOBAL=pc.DEVNULL_PATH, GIT_ATTR_NOSYSTEM='1', GIT_ALLOW_PROTOCOL='',
               GIT_NO_REPLACE_OBJECTS='1')
    if pc.IS_WINDOWS:
        env.update(pc.windows_essential_env())
    if 'TMPDIR' in os.environ:
        env['TMPDIR'] = os.environ['TMPDIR']
    return env


def _git(repo, deadline, *args, keep_terminator=False):
    remaining(deadline)
    env = _git_env()
    binary = pc.find_executable('git.exe', env['PATH']) if pc.IS_WINDOWS else 'git'
    if not binary:
        raise OSError('git unavailable')
    command = [binary, '-c', 'core.hooksPath=' + pc.DEVNULL_PATH, '-c', 'core.fsmonitor=false',
               '-c', 'credential.helper=', '-c', 'protocol.allow=never', '-c', 'core.pager=cat',
               '-C', str(repo), *args]
    proc = subprocess.run(command, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE, timeout=remaining(deadline))
    remaining(deadline)
    if proc.returncode == 1 and args[0] == 'symbolic-ref' and not proc.stderr:
        return None
    if proc.returncode or proc.stderr or len(proc.stdout) > 1024 * 1024:
        raise ValueError('uncertain git inventory')
    text = proc.stdout.decode('utf-8')
    return text if keep_terminator else text.rstrip('\r\n')


def _check_git_marker(repo, deadline):
    remaining(deadline)
    with pc.open_pinned_dir(Path(repo)) as pin:
        marker = pin.lstat('.git')
        if (not (stat.S_ISDIR(marker.st_mode) or stat.S_ISREG(marker.st_mode))
                or getattr(marker, 'st_file_attributes', 0) & pc._REPARSE):
            raise ValueError('unsafe git marker')


def _checkout(repo, report, deadline):
    _check_git_marker(repo, deadline)
    version = re.fullmatch(r'git version (\d+)\.(\d+)\b[^\r\n]*', _git(repo, deadline, 'version'))
    if not version:
        raise ValueError('unknown Git version')
    nul = tuple(map(int, version.groups())) >= (2, 36)
    top, common = _git(repo, deadline, 'rev-parse', '--show-toplevel', '--git-common-dir').splitlines()
    target = Path(repo) if pc.IS_WINDOWS else pc._posix_path(repo, True)
    if not pc.paths_equal(target, top):
        raise ValueError('repository root required')
    remaining(deadline)
    # Older Git lacks --path-format=absolute and reports .git for the main checkout.
    if common == '.git':
        common = str(target / common)
    if not pc.is_local_absolute_path(common):
        raise ValueError('local git directory required')
    with pc.open_pinned_dir(Path(common)):
        pass
    args = ['worktree', 'list', '--porcelain'] + (['-z'] if nul else [])
    inventory = _git(repo, deadline, *args, keep_terminator=True)
    sep = '\0' if nul else '\n'
    if not inventory.endswith(sep * 2) or (not nul and ('\r' in inventory or '\0' in inventory)):
        raise ValueError('incomplete checkout inventory')
    roots = []
    for block in inventory[:-2].split(sep * 2):
        first, _, rest = block.partition(sep)
        if not first.startswith('worktree ') or not rest.startswith('HEAD '):
            raise ValueError('unexpected checkout')
        roots.append(first[9:])
    main = Path(roots[0])
    if sum(pc.paths_equal(top, root) for root in roots) != 1:
        raise ValueError('checkout missing or ambiguous')
    if not pc.paths_equal(main, top):
        report['checks'].append(inspect_path(main, policy='ordinary_repo', deadline=deadline))
        if report['checks'][-1]['outcome'] != 'ok':
            raise ValueError('unsafe main checkout')
        _check_git_marker(main, deadline)
    main_top, git_dir = _git(main, deadline, 'rev-parse', '--show-toplevel', '--absolute-git-dir').splitlines()
    if not pc.paths_equal(main_top, main) or not pc.paths_equal(common, git_dir):
        raise ValueError('checkout mismatch')
    ref = _git(repo, deadline, 'symbolic-ref', '-q', 'HEAD')
    if ref is None:
        _git(repo, deadline, 'rev-parse', '--verify', '-q', 'HEAD')
    elif not re.fullmatch(r'refs/heads/[^\s\0]+', ref):
        raise ValueError('unexpected branch namespace')
    report.update(main_root=str(main), checkout=top, linked=not pc.paths_equal(main, top),
                  git_common_dir=common, branch=ref[11:] if ref else None)


def read_pinned_file(pin, name, limit, *, private=False, deadline=None):
    """Read a single bounded, owner-checked file from an existing pin."""
    remaining(deadline)
    before = pin.lstat(name)
    if (not stat.S_ISREG(before.st_mode) or before.st_nlink != 1
            or getattr(before, 'st_file_attributes', 0) & pc._REPARSE):
        raise ValueError('unsafe file')
    remaining(deadline)
    if pc.IS_WINDOWS:
        handle, info, _ = pin._open_child(name, pc._READ | pc._READ_CONTROL, False)
        with pc._owned(handle):
            if info.links != 1:
                raise ValueError('unexpected links')
            pc._verify_handle(handle, False, state_base=private)
            raw = pc._read_windows(handle, limit)
    else:
        if (before.st_uid != os.getuid() or before.st_mode & 0o022
                or (private and stat.S_IMODE(before.st_mode) != 0o600)):
            raise ValueError('unsafe file permissions')
        raw = pin.read_regular_file(name, max_bytes=limit)
    remaining(deadline)
    after = pin.lstat(name)
    if (not os.path.samestat(before, after) or before.st_mtime_ns != after.st_mtime_ns
            or before.st_size != len(raw) or after.st_size != len(raw)):
        raise ValueError('file changed during inspection')
    return raw


def _owner_claim(raw):
    text = raw.decode('utf-8').replace('\r\n', '\n')
    lines = [line for line in text.split('\n') if line]
    keys = [line[12:] for line in lines if line.startswith('owner_token=')]
    if not keys and len(lines) == 1 and '=' not in lines[0]:
        keys = lines
    if '\r' in text or len(keys) != 1 or not re.fullmatch(r'[A-Za-z0-9._:@/+-]{1,256}', keys[0]):
        raise ValueError('malformed owner')
    markers = [line for line in lines if line.startswith('managed_by=')]
    if 'managed_by=ai-bridge-mcp' not in markers:
        return keys[0], None
    ids = [line[7:] for line in lines if line.startswith('job_id=')]
    if len(markers) != 1 or len(ids) != 1 or not re.fullmatch('[0-9a-f]{32}', ids[0]):
        raise ValueError('malformed managed claim')
    return keys[0], ids[0]


def _unique(pairs):
    value = dict(pairs)
    if len(value) != len(pairs):
        raise ValueError('duplicate receipt key')
    return value


def _receipt(folder, name, deadline):
    raw = read_pinned_file(folder, name, 1024 * 1024, private=True, deadline=deadline)
    data = json.loads(raw.decode('utf-8'), object_pairs_hook=_unique)
    if not isinstance(data, dict):
        raise ValueError('invalid receipt')
    return data


def _process_state(row, deadline):
    """Require positive evidence of group absence before diagnosing a stale lock."""
    if row.get('launch_pending', False) is not False or row.get('unsettled_reason') is not None:
        return 'unknown'
    if not _valid_scope(row.get('execution_scope')):
        return 'unknown'
    scope = execution_scope_matches(row['execution_scope'], local_execution_scope(deadline=deadline))
    remaining(deadline)
    if scope == 'rebooted':
        return 'dead_reapable'
    if scope != 'match' or row.get('worker_pid') is None:
        return 'unknown'
    for role in ('worker', 'cli'):
        remaining(deadline)
        pid, birth = row.get(role + '_pid'), row.get(role + '_identity')
        if pid is None and not birth:
            continue
        if type(pid) is not int or not 1 < pid < 2**31 or not isinstance(birth, str) or not birth.strip():
            return 'unknown'
        if pc.IS_WINDOWS:
            status, info = pc.process_identity(pid)
            if status == 'unknown':
                return 'unknown'
            if status == 'alive':
                return 'live' if birth == f"win:{info['uid']}:{info['started']}" else 'unknown'
        else:
            try:
                os.kill(pid, 0)
            except ProcessLookupError:
                try:
                    os.killpg(pid, 0)
                except ProcessLookupError:
                    continue
                return 'unknown'
            proc = subprocess.run(['/bin/ps', '-p', str(pid), '-o', 'stat=,uid=,pgid=,lstart='],
                                  env={'PATH': '/usr/bin:/bin', 'LC_ALL': 'C'}, stdin=subprocess.DEVNULL,
                                  stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True,
                                  timeout=remaining(deadline))
            parts = proc.stdout.split()
            if not proc.returncode and len(parts) >= 8 and not parts[0].startswith('Z'):
                return 'live' if birth == ' '.join(parts[1:]) else 'unknown'
            return 'unknown'
    if pc.IS_WINDOWS:
        remaining(deadline)
        group, _ = pc.query_job_object_pids(pc.job_object_name(row['job_id']))
        if group != 'dead':
            return 'live' if group == 'alive' else 'unknown'
    return 'dead_reapable'


def _correlate(report, state, jid, owner, identity, deadline):
    report.update(lock_state='uncorrelated_bridge_claim', job_id=jid)
    for path, policy in ((state.parent, 'state_base_parent'), (state, 'bridge_private_dir'),
                         (state / 'jobs', 'bridge_private_dir')):
        check = inspect_path(path, policy=policy, deadline=deadline)
        if check['outcome'] != 'ok':
            remaining(deadline)
            report.update(coverage='partial', reason='state_unavailable')
            return
    remaining(deadline)
    with pc.open_pinned_dir(state / 'jobs', state_base=True) as folder:
        remaining(deadline)
        row = _receipt(folder, jid + '.json', deadline)
        if (row.get('job_id') != jid or row.get('engine') not in _HOST_ENGINES
                or row.get('mode') not in ('land', 'verify') or row.get('branch_name') != report['branch']
                or row.get('landing_lock_managed') is not True or row.get('landing_lock_token') != owner
                or not isinstance(row.get('git_common_dir'), str)
                or not pc.paths_equal(row['git_common_dir'], report['git_common_dir'])):
            return
        recorded_main = row.get('landing_lock_main_root', report['main_root'])
        if (not isinstance(recorded_main, str) or not pc.paths_equal(recorded_main, report['main_root'])
                or row.get('landing_lock_name', report['lock_name']) != report['lock_name']
                or row.get('full_access', True) is not True):
            return
        state_name = row.get('landing_lock_state')
        if state_name not in ('acquiring', 'held', 'release_pending'):
            return
        recorded = row.get('landing_lock_identity')
        if recorded != identity or not all(type(n) is int for n in recorded):
            if state_name == 'acquiring' and recorded is None:
                report['lock_state'] = 'unknown'
            else:
                report['lock_state'] = 'tampered'
            return
        if row.get('landing_lock_tampered') is True:
            report['lock_state'] = 'tampered'
            return
        report['lock_state'] = 'unknown'
        remaining(deadline)
        try:
            result = _receipt(folder, jid + '.result.json', deadline)
        except FileNotFoundError:
            result = {}
        if result.get('landing_lock_tampered') is True:
            report['lock_state'] = 'tampered'
            return
        if (row.get('landing_lock_tampered', False) is not False
                or result.get('landing_lock_tampered', False) is not False
                or result.get('job_id', jid) != jid or state_name == 'acquiring'
                or result.get('launch_pending', False) is not False
                or result.get('unsettled_reason') is not None
                or row.get('landing_lock_origin', 'held') != 'held'
                or (state_name == 'held' and row.get('status') not in ('running', 'unsettled'))
                or (state_name == 'release_pending' and (
                    row.get('landing_lock_release_pending') is not True or
                    row.get('status') not in ('done', 'failed', 'timed_out', 'cancelled')))):
            return
    report['lock_state'] = _process_state(row, deadline)


def _inspect_lock(report, state, deadline):
    main = Path(report['main_root'])
    name = 'landing-' + hashlib.sha256(report['branch'].encode()).hexdigest() + '.lock'
    report['lock_name'] = name
    for parent in (main / 'local', main / 'local/locks'):
        check = inspect_path(parent, policy='ordinary_repo', deadline=deadline)
        report['checks'].append(check)
        if check['outcome'] == 'missing':
            report['lock_state'] = 'none'
            return
        if check['outcome'] != 'ok':
            raise ValueError('unsafe lock parent')
    remaining(deadline)
    with pc.open_pinned_dir(main / 'local/locks', verify_owner_check=not pc.IS_WINDOWS) as locks:
        try:
            st = locks.lstat(name)
        except FileNotFoundError:
            report['lock_state'] = 'none'
            return
        report['lock_state'] = 'malformed'
        if not stat.S_ISDIR(st.st_mode) or getattr(st, 'st_file_attributes', 0) & pc._REPARSE:
            return
        remaining(deadline)
        with locks.open_subdir(name) as pin:
            if pc.IS_WINDOWS:
                pc.verify_owner(pin.final_path, is_dir=True)
                identity = list(pin.identity)
            else:
                pc.verify_owner(pin.fd, is_dir=True, allow_group_read=True)
                info = os.fstat(pin.fd)
                identity = [info.st_dev, info.st_ino]
            remaining(deadline)
            try:
                owner, jid = _owner_claim(read_pinned_file(pin, 'owner', 4096, deadline=deadline))
            except (FileNotFoundError, ValueError):
                return
            if jid is None:
                report['lock_state'] = 'external_valid'
                return
            remaining(deadline)
            try:
                pc.verify_landing_lock(main, name, identity, owner, expected_managed_job_id=jid)
            except FileNotFoundError:
                report['lock_state'] = 'none'
                return
            except ValueError:
                report['lock_state'] = 'tampered'
                return
            except OSError as exc:
                # Explicit policy failures have no OS error number.
                if isinstance(exc, PermissionError) and exc.errno is None:
                    report['lock_state'] = 'tampered'
                elif str(exc) == 'cleanup entry limit exceeded':
                    report.update(lock_state='tampered', coverage='partial', truncated=True, reason='entry_limit')
                else:
                    report.update(lock_state='unknown', coverage='partial', reason='unavailable')
                return
            _correlate(report, state, jid, owner, identity, deadline)


def inspect_repo_and_locks(repo_path, state_dir, *, deadline=None):
    report = dict(checks=[], lock_state='unknown', coverage='complete', truncated=False)
    try:
        remaining(deadline)
        check = inspect_path(repo_path, policy='ordinary_repo', deadline=deadline)
        report['checks'].append(check)
        if check['outcome'] != 'ok':
            raise ValueError('invalid repository')
        _checkout(repo_path, report, deadline)
        if report['branch'] is None:
            report.update(lock_state='none', detached=True)
        else:
            _inspect_lock(report, Path(state_dir), deadline)
        remaining(deadline)
    except (TimeoutError, subprocess.TimeoutExpired):
        report.update(coverage='partial', truncated=True, reason='deadline', lock_state='unknown')
    except (OSError, ValueError, RecursionError, subprocess.SubprocessError):
        expired = deadline is not None and time.monotonic() >= deadline
        report.update(coverage='partial', truncated=expired, reason='deadline' if expired else 'unavailable')
    return report
