"""Optional Mode B mechanical checks for an exclusive, trusted native Git checkout.

The caller must establish trust, permission, exclusive use, config, handoff and
scope gates separately. Use a trusted PATH and one foreground command for the
edit, diff review and tests. It must wait for all descendants. Never detach,
leave the process group or delegate to an existing service. On interruption or
uncertain termination, verify inactivity manually before clearing a retained lock.
Manual Mode B remains supported. No bridge state or job checks.
"""

import argparse
from contextlib import contextmanager, ExitStack
import ctypes
from dataclasses import dataclass, replace
from datetime import date
import hashlib
import json
import ntpath
import os
from pathlib import Path
import re
import secrets
import select
import signal
import stat
import subprocess
import sys
import time
from typing import NamedTuple

import platform_compat as pc
import state_inspect as si


OPERATIONS = ('MERGE_HEAD', 'rebase-merge', 'rebase-apply', 'CHERRY_PICK_HEAD',
              'REVERT_HEAD', 'sequencer', 'BISECT_START', 'index.lock')
REFS = ('refs/heads/ai-bridge', 'refs/heads/ai-bridge-*', 'refs/heads/ai-bridge-*/**',
        'refs/ai-bridge-snap', 'refs/heads/go-work')
WORKTREE_DIRS = ('worktrees.native', 'worktrees.noindex')
CANDIDATE_BRANCHES = ('refs/heads/ai-bridge', 'refs/heads/go-work')
CANDIDATE_PREFIXES = ('refs/heads/ai-bridge/', 'refs/heads/ai-bridge-', 'refs/heads/go-work/')
# Match worktree.py's UNSAFE_GIT_EXEC_KEYS by presence, even for empty or false values.
UNSAFE_GIT_EXEC_KEYS = re.compile(
    rb'filter\..+\.(smudge|clean|process|required)|diff\..+\.(command|textconv)|merge\..+\.driver',
    re.I | re.S)


class Blocked(Exception):
    pass


class InvalidRecovery(Blocked):
    pass


def environment():
    # Ignore environment overrides during Git probes.
    return {k: v for k, v in os.environ.items() if not k.upper().startswith('GIT_')}


def git(root, *args, allow_detached=False):
    env = dict(environment(), GIT_CONFIG_NOSYSTEM='1', GIT_CONFIG_GLOBAL=os.devnull,
               GIT_TERMINAL_PROMPT='0', GIT_ALLOW_PROTOCOL='', GIT_NO_REPLACE_OBJECTS='1',
               GIT_ATTR_NOSYSTEM='1', GIT_OPTIONAL_LOCKS='0')
    # Avoid Windows' implicit search of the invocation directory for git.exe.
    exe = 'git'
    config = ['-c', 'core.fsmonitor=false', '-c', 'core.hooksPath=' + os.devnull,
              '-c', 'core.untrackedCache=false']
    if os.name == 'nt':
        config.extend(['-c', 'core.longpaths=true'])
        exe = next((p for p in (Path(d) / 'git.exe' for d in os.get_exec_path())
                    if p.is_absolute() and p.is_file()), None)
        if not exe:
            raise Blocked('git.exe unavailable on PATH')
    result = subprocess.run(
        [exe, '-C', root, *config, *args],
        env=env, stdin=subprocess.DEVNULL, capture_output=True, timeout=30)
    if allow_detached and result.returncode == 1 and not result.stdout and not result.stderr:
        return None
    # Git can return success with incomplete output (e.g. a broken ref warning).
    if result.returncode or any(row and not row.startswith(b'hint:') for row in result.stderr.splitlines()):
        raise Blocked(f'git {args[0]} failed or warned')
    return result.stdout


def line(root, *args):
    value = git(root, *args).decode('utf-8').removesuffix('\n')
    if not value or '\n' in value or '\r' in value:
        raise Blocked(f'ambiguous git {args[0]} output')
    return value


def inspect_path(path, kind=stat.S_ISDIR):
    try:
        info = path.lstat()
    except FileNotFoundError:
        return None
    if not kind(info.st_mode) or getattr(info, 'st_file_attributes', 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
        raise Blocked(f'unsafe path: {path}')
    return info


def _worktree_records(root, hash_length):
    version = re.match(r'git version (\d+)\.(\d+)\b', line(root, 'version'))
    if not version:
        raise Blocked('unknown Git version')
    args = ('worktree', 'list', '--porcelain')
    nul = tuple(map(int, version.groups())) >= (2, 36)
    if nul:
        args += ('-z',)
    text = git(root, *args).decode('utf-8')
    sep = '\0' if nul else '\n'
    if not text.endswith(sep * 2) or (not nul and ('\r' in text or '\0' in text)):
        raise Blocked('ambiguous git worktree output')
    for block in text[:-2].split(sep * 2):
        fields = block.split(sep)
        # Only a main record can be bare, and we require a non-bare main.
        if len(fields) < 3 or not fields[0].startswith('worktree '):
            raise Blocked('incomplete or bare worktree record')
        path = Path(fields[0][len('worktree '):])
        if not path.is_absolute() or '..' in path.parts:
            raise Blocked('invalid worktree path')
        if not re.fullmatch(r'HEAD [0-9a-f]{%d}' % hash_length, fields[1]):
            raise Blocked('invalid worktree HEAD')
        if fields[2] == 'detached':
            branch = None
        elif fields[2].startswith('branch refs/heads/'):
            branch = fields[2][len('branch '):]
        else:
            raise Blocked('invalid worktree branch')
        attrs = fields[3:]
        for key in ('locked', 'prunable'):
            if attrs and re.fullmatch(key + r'( .+)?', attrs[0], re.S):
                attrs.pop(0)
        if attrs:
            raise Blocked('invalid worktree attributes')
        yield path, fields[1][len('HEAD '):], branch, len(fields) > 3


def _check_worktrees(root, head, ref, target=None):
    records = _worktree_records(root, len(head))
    main, sha, branch, flagged = next(records)
    if main.resolve(strict=True) != root or sha != head or branch != ref or flagged:
        raise Blocked('require registered main checkout with matching branch and HEAD')
    seen = {os.path.normcase(root)}
    candidate_dirs = [Path(os.path.normcase(root / 'local' / name)) for name in WORKTREE_DIRS]
    for path, _, branch, _ in records:
        resolved = path.resolve()
        key = os.path.normcase(resolved)
        if key in seen:
            raise Blocked('duplicate worktree path')
        seen.add(key)
        for location in (path, resolved):
            normalized = Path(os.path.normcase(location))
            if location.name.lower().startswith('ai-bridge-') or any(
                    normalized.is_relative_to(directory) for directory in candidate_dirs):
                raise Blocked('candidate sibling worktree')
        if branch:
            if branch in (ref, target) or branch in CANDIDATE_BRANCHES or branch.startswith(CANDIDATE_PREFIXES):
                raise Blocked('candidate or target branch in sibling worktree')
            if git(root, 'check-ref-format', branch):
                raise Blocked('unexpected check-ref-format output')


def checkout(repo, *, detached_target=None, allow_detached=False):
    if not repo:
        raise Blocked('empty repository path')
    directory = Path(repo).absolute()
    if not pc.is_local_absolute_path(directory):
        raise Blocked('expected local checkout path without traversal')
    with pc.open_pinned_dir(directory):
        pass
    root = Path(line(repo, 'rev-parse', '--show-toplevel'))
    si._check_git_marker(root, None)
    root = root.resolve(strict=True)
    raw = git(root, 'symbolic-ref', '--quiet', 'HEAD',
              allow_detached=allow_detached or detached_target is not None)
    ref = raw.decode('utf-8').removesuffix('\n') if raw is not None else None
    head = line(root, 'rev-parse', '--verify', 'HEAD')
    if (ref is not None and not ref.startswith('refs/heads/')
            or not re.fullmatch('[0-9a-f]{40}|[0-9a-f]{64}', head)):
        raise Blocked('invalid target branch or HEAD')
    if root.name.lower().startswith('ai-bridge-'):
        raise Blocked('invalid target checkout')
    if ref is None and allow_detached and detached_target is None:
        _check_worktrees(root, head, None)
        return root, None, head, None
    branch = ref[len('refs/heads/'):] if ref else detached_target
    if not branch:
        raise Blocked('invalid target checkout')
    target = 'refs/heads/' + branch
    if ref is None:
        git(root, 'check-ref-format', target)
    _check_worktrees(root, head, ref, target)
    slug = hashlib.sha256(branch.encode('utf-8')).hexdigest()
    return root, branch, head, root / 'local' / 'locks' / f'landing-{slug}.lock'


def _check_git_drivers(root):
    keys = git(root, 'config', '--includes', '--name-only', '--list', '-z').split(b'\0')
    if keys.pop() or not keys or not all(keys):
        raise Blocked('incomplete Git config output')
    if any(UNSAFE_GIT_EXEC_KEYS.fullmatch(key) for key in keys):
        raise Blocked('unsupported Git driver configuration')


def _operation(root):
    paths = git(root, 'rev-parse', *(v for name in OPERATIONS for v in ('--git-path', name)))
    paths = paths.decode('utf-8').splitlines()
    if len(paths) != len(OPERATIONS):
        raise Blocked('incomplete Git operation check')
    for name, path in zip(OPERATIONS, paths):
        try:
            (root / path).lstat()
        except FileNotFoundError:
            continue
        return name
    return None


def _index(root, operation):
    # A clean index plus the exact staged entries bind the tree without write-tree.
    index = git(root, 'ls-files', '-v', '-z', '--stage')
    # Conflicts use M and stages 1..3. Hidden entries remain inadmissible.
    pattern = re.compile(rb'([HM]) (?:100644|100755|120000) (?:[a-f0-9]{40}|[a-f0-9]{64}) ([0-3])\t.', re.S)
    valid = {(b'H', b'0')}
    if operation:
        valid.update((b'M', stage) for stage in (b'1', b'2', b'3'))
    if index and (not index.endswith(b'\0') or any(
            not (match := pattern.match(row)) or match.groups() not in valid for row in index[:-1].split(b'\0'))):
        raise Blocked('hidden, unmerged or unsupported index entries')
    return index


def _check_recovery_file(parent, name):
    """Inspect metadata only, including while _recovery holds the Windows byte lock."""
    try:
        before = parent.lstat(name)
        if (not stat.S_ISREG(before.st_mode) or getattr(before, 'st_file_attributes', 0) & pc._REPARSE
                or before.st_nlink != 1 or before.st_size):
            raise InvalidRecovery('unsafe recovery file')
        if pc.IS_WINDOWS:
            handle, info, _ = parent._open_child(name, pc._ATTR | pc._READ_CONTROL, False)
            with pc._owned(handle):
                pc._verify_handle(handle, False, state_base=True)
                if info.links != 1 or info.size_high or info.size_low:
                    raise InvalidRecovery('unsafe recovery file')
        else:
            flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC
            fd = os.open(name, flags, dir_fd=parent.fd)
            try:
                pc.verify_owner(fd, is_dir=False)
                st = os.fstat(fd)
                if (not os.path.samestat(before, st) or st.st_nlink != 1 or st.st_size
                        or stat.S_IMODE(st.st_mode) != 0o600):
                    raise InvalidRecovery('unsafe recovery file')
            finally:
                os.close(fd)
    except (OSError, ValueError) as exc:
        raise InvalidRecovery('cannot verify recovery file') from exc


def _check_policy(root, branch, lock, target, owned):
    if branch != target or not os.access(root, os.W_OK):
        raise Blocked('wrong target branch or checkout not writable')
    if git(root, 'for-each-ref', '--format=%(refname)', *REFS):
        raise Blocked('candidate or snapshot refs present')
    if git(root, 'ls-files', '-z', '--', 'local/'):
        raise Blocked('tracked local/ files')
    if git(root, 'check-ignore', '-q', 'local/'):
        raise Blocked('unexpected check-ignore output')
    local = root / 'local'
    if inspect_path(local):
        for name in WORKTREE_DIRS:
            directory = local / name
            if inspect_path(directory) and any(directory.iterdir()):
                raise Blocked(f'{name} residue')
        if inspect_path(lock.parent):
            with pc.open_pinned_dir(lock.parent) as parent:
                for name in parent.listdir():
                    if name.startswith('landing-') and lock.parent / name != owned:
                        raise Blocked('landing lock present')
                    if name.lower().startswith('recover-') and name.lower().endswith('.lock'):
                        _check_recovery_file(parent, name)


def _inspect_checkout(root, *, strict=False):
    try:
        operation = _operation(root)
        if strict and operation:
            raise Blocked(f'Git operation present: {operation}')
        _check_git_drivers(root)
        index = _index(root, operation)
        if operation:
            return 'git_operation', index
        if git(root, 'status', '--porcelain=v2', '-z', '--untracked-files=all', '--ignore-submodules=none'):
            if strict:
                raise Blocked('dirty index, working tree or untracked files')
            return 'dirty', index
        return 'clean', index
    except (Blocked, OSError, ValueError, subprocess.TimeoutExpired):
        if strict:
            raise
        return 'unverifiable', None


def preflight(repo, target, owned=None):
    root, branch, head, lock = checkout(repo)
    _check_policy(root, branch, lock, target, owned)
    _, index = _inspect_checkout(root, strict=True)
    return root, branch, head, lock, hashlib.sha256(index).digest()


def windows_executable(root, program, directories):
    """CreateProcess does its own search relative to the caller, even with cwd."""
    def check_name(name):
        if name.rstrip(' .').lower().endswith(('.bat', '.cmd')):
            raise Blocked('Windows batch files require a shell')

    check_name(program)
    if ntpath.basename(program) in ('', '.', '..'):
        raise Blocked('expected a Windows executable name')
    path = Path(program)
    if path.is_absolute():
        candidates = [path]
    elif ntpath.splitdrive(program)[0] or program.startswith(('\\', '/')):
        raise Blocked('ambiguous Windows drive or root')
    elif ntpath.dirname(program):
        candidates = [root / path]
    else:
        candidates = (Path(d) / path for d in directories if Path(d).is_absolute())
    for candidate in candidates:
        if not candidate.suffix:
            candidate = candidate.with_suffix('.exe')
        if candidate.is_file():
            resolved = candidate.resolve(strict=True)
            check_name(resolved.name)
            return str(resolved)
    raise Blocked('Windows executable unavailable')


class LockIdentity(NamedTuple):
    device: int
    inode: int

    @classmethod
    def from_pin(cls, pin):
        if pc.IS_WINDOWS:
            return cls(*pin.identity)  # Volume serial and file index.
        info = os.fstat(pin.fd)
        return cls(info.st_dev, info.st_ino)


@dataclass(frozen=True)
class LockRecord:
    identity: LockIdentity
    owner: bytes
    cmd: bytes = b''

    def review_token(self, lock):
        parts = [str(lock), self.identity, hashlib.sha256(self.owner).hexdigest(),
                 hashlib.sha256(self.cmd).hexdigest()]
        return hashlib.sha256(json.dumps(parts, separators=(',', ':')).encode()).hexdigest()


_HEX = re.compile('[0-9a-f]{64}')
_SCOPE_KEYS = ('machine_scope', 'boot_scope', 'pid_ns', 'win_session_id')
_LIMIT = 4096


def _job_name(key):
    return 'Local\\go-work-native-' + key[:32]


def _encode(fields):
    raw = ''.join(f'{k}={v}\n' for k, v in fields.items()).encode('ascii')
    if len(raw) > _LIMIT:
        raise Blocked('oversized native lock record')
    return raw


def _decode(raw):
    if not raw.endswith(b'\n'):
        raise ValueError('incomplete lock record')
    fields = {}
    for row in raw[:-1].decode('ascii').split('\n'):
        name, _, value = row.partition('=')
        if not name or name in fields or not value.strip() or not value.isprintable():
            raise ValueError('invalid lock record')
        fields[name] = value
    return fields


def _number(value, minimum=0):
    if not re.fullmatch(r'0|[1-9][0-9]{0,9}', value) or not minimum <= int(value) < 2**32:
        raise ValueError('invalid process field')
    return int(value)


def _valid_started(value):
    if not isinstance(value, str):
        return False
    if pc.IS_WINDOWS:
        return bool(re.fullmatch(r'win:[1-9][0-9]{0,19}', value) and int(value[4:]) < 2**64)
    # process_identity uses LC_ALL=C ps lstart on all POSIX platforms, including
    # Linux, and collapses whitespace. Do not depend on the caller's LC_TIME.
    match = re.fullmatch(r'([A-Z][a-z]{2}) ([A-Z][a-z]{2}) ([1-9]|[12][0-9]|3[01]) '
                         r'(?:[01][0-9]|2[0-3]):[0-5][0-9]:[0-5][0-9] ([0-9]{4})', value)
    if not match:
        return False
    weekday, month, day, year = match.groups()
    try:
        number = 'Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec'.split().index(month) + 1
        started = date(int(year), number, int(day))
    except ValueError:
        return False
    return weekday == 'Mon Tue Wed Thu Fri Sat Sun'.split()[started.weekday()]


def _valid_group(role, pid, uid, pgid):
    if not isinstance(uid, str) or type(pgid) is not int or pgid <= 0:
        return False
    if pc.IS_WINDOWS:
        return pgid == pid and bool(re.fullmatch(r'S-1-(?:[0-9]+|0x[0-9a-fA-F]+)(?:-[0-9]+)+', uid))
    return (uid == str(os.getuid()) and pgid < 2**31 and pid < 2**31
            and (role != 'cmd' or pgid == pid))


def _process_fields(role, pid):
    state, info = pc.process_identity(pid)
    if (state != 'alive' or not isinstance(info, dict)
            or type(info.get('pid')) is not int or info['pid'] != pid
            or not _valid_started(info.get('started'))):
        raise Blocked(f'cannot verify {role} identity')
    if not _valid_group(role, pid, info.get('uid'), info.get('pgid')):
        raise Blocked(f'cannot verify {role} group or user')
    return {role + '_' + key: info[key] for key in ('pid', 'started', 'uid', 'pgid')}


def _parse_process(fields, role):
    pid = _number(fields.pop(role + '_pid'), 1)
    started = fields.pop(role + '_started')
    uid = fields.pop(role + '_uid')
    pgid = _number(fields.pop(role + '_pgid'), 1)
    if not _valid_started(started) or not _valid_group(role, pid, uid, pgid):
        raise ValueError('invalid process identity')
    return dict(pid=pid, started=started, uid=uid, pgid=pgid)


def _tree_state(scope, holder, command, job):
    match = si.execution_scope_matches(scope, si.local_execution_scope())
    if match == 'rebooted' and not pc.IS_WINDOWS:
        return 'dead_reapable'
    if match != 'match':
        return 'unknown'
    for expected in (holder, command):
        if expected is None:
            continue
        state, actual = pc.process_identity(expected['pid'])
        if state == 'alive' and isinstance(actual, dict) and all(
                actual.get(k) == v for k, v in expected.items()):
            return 'live'
        if state != 'dead':
            return 'unknown'
    if pc.IS_WINDOWS:
        result = pc.query_job_object_pids(job)
        if result != ('dead', []):
            return 'live' if result[0] == 'alive' else 'unknown'
    elif command:
        # The holder may share its group with the invoking shell. Only the gated
        # command has a dedicated group. Escaped daemons are outside this contract.
        # _group_members falls back to ps on EPERM, which can hide foreign users.
        try:
            os.killpg(command['pgid'], 0)
        except ProcessLookupError:
            pass
        except OSError:
            return 'unknown'
        else:
            return 'live'
        members = pc._group_members(command['pgid'])
        if members != []:
            return 'live' if members else 'unknown'
    return 'dead_reapable'


def _parse_record(lock, record):
    owner = _decode(record.owner)
    key = owner.pop('owner_token')
    if (not _HEX.fullmatch(key) or owner.pop('owner_format') != 'native-v2'
            or owner.pop('managed_by') != 'go-work-native'
            or lock.name != 'landing-' + owner.pop('branch_hash') + '.lock'):
        raise ValueError('invalid native owner')
    scope = {k: owner.pop(k) for k in _SCOPE_KEYS if k in owner}
    job = None
    if pc.IS_WINDOWS:
        scope['platform'] = 'windows'
        if 'win_session_id' in scope:
            scope['win_session_id'] = _number(scope['win_session_id'])
        job = owner.pop('win_job_name')
        if job != _job_name(key) or 'boot_scope' in scope or 'pid_ns' in scope:
            raise ValueError('invalid Windows job')
    else:
        scope['platform'] = sys.platform
        if 'win_session_id' in scope:
            raise ValueError('unexpected Windows session')
    holder = _parse_process(owner, 'holder')
    if owner:
        raise ValueError('unexpected owner fields')
    command = None
    if record.cmd:
        fields = _decode(record.cmd)
        command = _parse_process(fields, 'cmd')
        if command['pid'] == holder['pid'] or fields != {'owner_token': key}:
            raise ValueError('invalid command claim')
    return scope, holder, command, job


def _read_lock(pin, lock):
    names = set(pin.listdir(max_entries=2))
    if 'owner' not in names:
        return 'malformed', None
    if not names <= {'owner', 'cmd'}:
        extra = (names - {'owner'}).pop()
        if not pc.IS_WINDOWS and extra.startswith('.owner-'):
            info = pin.lstat('owner')
            if stat.S_ISREG(info.st_mode) and info.st_nlink == 2 and os.path.samestat(info, pin.lstat(extra)):
                return 'unknown', None
        return 'malformed', None
    owner = si.read_pinned_file(pin, 'owner', _LIMIT)
    _, bridge = si._owner_claim(owner)
    lines = owner.splitlines()
    if (bridge or b'owner_format=native-v2' not in lines or b'managed_by=go-work-native' not in lines
            or b'branch_hash=' + lock.stem.removeprefix('landing-').encode('ascii') not in lines):
        return ('external_valid' if names == {'owner'} else 'malformed'), None
    # Native records require the same private permissions as at publication.
    if pc.IS_WINDOWS:
        pc._verify_handle(pin.handle, True, state_base=True)
    elif stat.S_IMODE(os.fstat(pin.fd).st_mode) != 0o700:
        return 'malformed', None
    if si.read_pinned_file(pin, 'owner', _LIMIT, private=True) != owner:
        return 'unknown', None
    cmd = si.read_pinned_file(pin, 'cmd', _LIMIT, private=True) if 'cmd' in names else b''
    if 'cmd' in names and not cmd:
        return 'malformed', None
    record = LockRecord(LockIdentity.from_pin(pin), owner, cmd)
    parsed = _parse_record(lock, record)
    if set(pin.listdir(max_entries=2)) != names:
        return 'unknown', None
    return _tree_state(*parsed), record


def inspect_lock(lock):
    try:
        with pc.landing_lock_parent(lock.parents[2]) as parent:
            if parent is None:
                return 'none', None
            try:
                st = parent.lstat(lock.name)
            except FileNotFoundError:
                return 'none', None
            if not stat.S_ISDIR(st.st_mode) or getattr(st, 'st_file_attributes', 0) & pc._REPARSE:
                return 'malformed', None
            with pc._landing_dir(parent, lock.name) as pin:
                return _read_lock(pin, lock)
    except (ValueError, KeyError):
        return 'malformed', None
    except (OSError, OverflowError, subprocess.TimeoutExpired) as exc:
        if str(exc) == 'cleanup entry limit exceeded':
            return 'malformed', None
        return 'unknown', None


@contextmanager
def _recovery(lock):
    with pc.landing_lock_parent(lock.parents[2], create=True):
        path = lock.with_name('recover-' + lock.name.removeprefix('landing-'))
        fd = pc.open_persistent_lock_file(path)
        try:
            try:
                pc.lock_file(fd, exclusive=True, nonblocking=True)
            except BlockingIOError as exc:
                raise Blocked('landing lock recovery busy') from exc
            yield
        finally:
            os.close(fd)


def _require_dead(lock, expected):
    state, current = inspect_lock(lock)
    if state != 'dead_reapable' or current is None or current != expected:
        raise Blocked('landing lock changed or no longer provably dead')


def _prepare_owner(lock, hold):
    key = secrets.token_hex(32)
    fields = dict(owner_token=key, owner_format='native-v2', managed_by='go-work-native',
                  branch_hash=lock.stem.removeprefix('landing-'))
    fields.update(_process_fields('holder', os.getpid()))
    scope = si.local_execution_scope()
    if scope:
        fields.update({k: scope[k] for k in _SCOPE_KEYS if k in scope})
    job = None
    if pc.IS_WINDOWS:
        fields['win_job_name'] = _job_name(key)
        job = pc.create_job_object(fields['win_job_name'], kill_on_close=True)
        hold.callback(pc.close_handle, job)
    return _encode(fields), '.owner-' + key, job


def acquire(lock, hold, *, prior=None, before=None):
    # Close the job first, keeping the directory pinned through job teardown.
    directory_hold = hold.enter_context(ExitStack())
    data, temp, job = _prepare_owner(lock, hold)
    with _recovery(lock):
        if prior is not None:
            if not before or before[3] != lock or preflight(before[0], before[1], lock) != before:
                raise Blocked('checkout changed before recovery')
            _require_dead(lock, prior)
            _release_lock(lock, prior)
        identity = pc.acquire_landing_lock(lock.parents[2], lock.name, data, temp, hold=directory_hold)
    return LockRecord(LockIdentity(*identity), data), job


def _verify(pin, record):
    if LockIdentity.from_pin(pin) != record.identity:
        raise Blocked('lock directory changed')
    files = {'owner': record.owner}
    if record.cmd:
        files['cmd'] = record.cmd
    if set(pin.listdir(max_entries=2)) != files.keys():
        raise Blocked('lock contents changed')
    key, _ = si._owner_claim(record.owner)
    entries = {}
    for name, raw in files.items():
        entries[name] = pc._landing_file(pin, name, key, 1)
        if si.read_pinned_file(pin, name, _LIMIT, private=True) != raw:
            raise Blocked('lock ownership changed')
    return entries


@contextmanager
def _owned_lock(lock, record):
    with pc.landing_lock_parent(lock.parents[2]) as parent:
        if parent is None:
            raise Blocked('missing lock parent')
        with pc._landing_dir(parent, lock.name, private=True) as pin:
            yield pin, _verify(pin, record)


def _publish_cmd(lock, record, pid):
    key, _ = si._owner_claim(record.owner)
    data = _encode(dict(owner_token=key, **_process_fields('cmd', pid)))
    temp = '.cmd-' + key
    with _owned_lock(lock, record) as (pin, _):
        if pc.IS_WINDOWS:
            pin._verify_parent()
            path = ntpath.join(pin.final_path, temp)
            with pc._private_attributes() as sa:
                handle = pc._create_file(path, pc._WRITE | pc._ATTR | pc._READ_CONTROL, share=0,
                                         disposition=pc._CREATE_NEW, sa=ctypes.byref(sa))
            fd = pc._to_fd(handle, os.O_WRONLY)
        else:
            flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC
            fd = os.open(temp, flags, 0o600, dir_fd=pin.fd)
        try:
            if pc.IS_WINDOWS:
                pc._verify_handle(handle, False, state_base=True)
            else:
                os.fchmod(fd, 0o600)
            with os.fdopen(fd, 'wb', closefd=False) as stream:
                stream.write(data)
                stream.flush()
                os.fsync(fd)
        finally:
            os.close(fd)
        if pc.IS_WINDOWS:
            pin._verify_parent()
            os.rename(path, ntpath.join(pin.final_path, 'cmd'))
        else:
            os.link(temp, 'cmd', src_dir_fd=pin.fd, dst_dir_fd=pin.fd, follow_symlinks=False)
            os.unlink(temp, dir_fd=pin.fd)
            os.fsync(pin.fd)
    published = replace(record, cmd=data)
    with _owned_lock(lock, published):
        return published


def _remove_entry(pin, name, identity, raw=None):
    directory = raw is None
    if not pc.IS_WINDOWS:
        pc._remove_landing_entry(pin, name, identity, directory)
        return
    # Hold the checked entry against rename through disposition. Retry from
    # the full snapshot check, including the other file, on sharing violations.
    access = pc._DELETE | pc._ATTR | pc._READ_CONTROL | (1 if directory else pc._READ)
    handle, info, _ = pin._open_child(name, access, directory)
    with pc._owned(handle):
        pc._verify_handle(handle, directory, state_base=True)
        if info.identity != identity or (not directory and (
                info.links != 1 or pc._read_windows(handle, _LIMIT) != raw)):
            raise Blocked('lock entry changed')
        pin._verify_parent()
        pc._check(pc._kernel.SetFileInformationByHandle(handle, 4, ctypes.byref(pc._BOOL(1)),
                                                       ctypes.sizeof(pc._BOOL)))


def _release_lock(lock, record):
    # Each successful step narrows the only state the next step may remove.
    for name in (('cmd', 'owner', None) if record.cmd else ('owner', None)):
        for delay in (0.05, 0.1, 0.2, 0.4, 0.75, None):
            try:
                if name is not None:
                    with _owned_lock(lock, record) as (pin, entries):
                        _remove_entry(pin, name, entries[name], getattr(record, name))
                else:
                    with pc.landing_lock_parent(lock.parents[2]) as parent:
                        if parent is None:
                            raise Blocked('missing lock parent')
                        with pc._landing_dir(parent, lock.name, private=True) as pin:
                            if LockIdentity.from_pin(pin) != record.identity or pin.listdir(max_entries=1):
                                raise Blocked('lock directory changed or not empty')
                        _remove_entry(parent, lock.name, record.identity)
                break
            except OSError as exc:
                retry = (5, 32, 145) if name is None else (5, 32)
                if os.name != 'nt' or delay is None or getattr(exc, 'winerror', None) not in retry:
                    raise
                time.sleep(delay)
        record = replace(record, cmd=b'')


_EXEC_GATE = """
import errno, os, signal, sys
ready, go = map(int, sys.argv[1:3])
argv = sys.argv[3:]
for name in ('SIGPIPE', 'SIGXFZ', 'SIGXFSZ', 'SIGXCPU'):
    if hasattr(signal, name):
        signal.signal(getattr(signal, name), signal.SIG_DFL)
os.set_inheritable(ready, False)
os.set_inheritable(go, False)
os.write(ready, b'R')
if os.read(go, 1) != b'G':
    os._exit(1)
os.close(go)
try:
    os.execvpe(argv[0], argv, os.environ)
except OSError as exc:
    os.write(ready, b'E' + str(exc.errno).encode('ascii'))
    os._exit(127 if exc.errno == errno.ENOENT else 126)
"""


def _gate_read(stream, deadline):
    left = deadline - time.monotonic()
    if left <= 0 or not select.select([stream], [], [], left)[0]:
        raise Blocked('command startup timed out')
    return os.read(stream.fileno(), 64)


def _pipe(stack):
    reader, writer = os.pipe()
    return (stack.enter_context(os.fdopen(reader, 'rb', buffering=0)),
            stack.enter_context(os.fdopen(writer, 'wb', buffering=0)))


def _stop_command(proc, job):
    try:
        if job is not None:
            pc.terminate_job_object(job)
        else:
            os.killpg(proc.pid, signal.SIGKILL)
    except ProcessLookupError:
        pass
    except OSError as exc:
        print(f'group termination failed: {exc}', file=sys.stderr)
    if proc.returncode is None:
        try:
            proc.kill()  # Also covers a suspended child before job assignment.
        finally:
            proc.wait(timeout=5)


def _spawn_gated(root, command, env, job, pipes):
    if job is not None:
        exe = windows_executable(root, command[0], env.get('PATH', '').split(os.pathsep))
        proc = subprocess.Popen(command, cwd=root, env=env, executable=exe,
                                creationflags=0x00000004 | 0x00000200)  # SUSPENDED | NEW_PROCESS_GROUP
        try:
            pc.assign_process_to_job(job, proc)
        except BaseException:
            _stop_command(proc, job)
            raise
        return proc, lambda: pc._resume_primary_thread(proc.pid)

    deadline = time.monotonic() + 5.0
    ready_r, ready_w = _pipe(pipes)
    go_r, go_w = _pipe(pipes)
    passed = ready_w.fileno(), go_r.fileno()
    proc = subprocess.Popen([sys.executable, '-I', '-S', '-c', _EXEC_GATE, *map(str, passed), *command],
                            cwd=root, env=env, start_new_session=True, pass_fds=passed, close_fds=True)
    try:
        ready_w.close()
        go_r.close()
        if _gate_read(ready_r, deadline) != b'R':
            raise Blocked('command gate failed before readiness')
    except BaseException:
        _stop_command(proc, None)
        raise

    def start():
        if time.monotonic() >= deadline:
            raise Blocked('command startup timed out')
        if go_w.write(b'G') != 1:
            raise Blocked('command gate write failed')
        go_w.close()
        result = _gate_read(ready_r, deadline)
        if result.startswith(b'E') and result[1:].isdigit():
            number = int(result[1:])
            print(OSError(number, os.strerror(number), command[0]), file=sys.stderr)
            # The gate exits with the shell-compatible 126/127 status.
        elif result:
            raise Blocked('invalid command gate response')

    return proc, start


def _wait_command(proc, job):
    if job is None:
        return proc.wait()
    # Give the Python Ctrl+C handler a chance to run on Windows.
    while True:
        try:
            return proc.wait(timeout=1)
        except subprocess.TimeoutExpired:
            continue


def _group_empty(proc, job):
    if job is not None:
        return pc.query_job_object_pids(job) == ('dead', [])
    try:
        os.killpg(proc.pid, 0)
    except ProcessLookupError:
        return True
    return False


def _acquire_checked(repo, target, hold):
    _, branch, _, lock = checkout(repo, detached_target=target)
    if branch != target:
        raise Blocked('wrong target branch')
    state, prior = inspect_lock(lock)
    if state not in ('none', 'dead_reapable'):
        raise Blocked(f'landing lock present ({state})')
    try:
        before = preflight(repo, target, lock if prior else None)
        if before[3] != lock:
            raise Blocked('checkout changed before acquisition')
        record, job = acquire(lock, hold, prior=prior, before=before)
    except (Blocked, OSError, ValueError, subprocess.TimeoutExpired) as exc:
        if not prior:
            raise
        raise Blocked(f'{exc}. Inspect with native.py unlock-stale --repo PATH --branch BRANCH '
                      'and, after review, add --token HEX64 --user-authorized') from exc
    return before, record, job


def run_locked(repo, target, command):
    env = os.environ.copy()
    for key in ('GIT_DIR', 'GIT_COMMON_DIR', 'GIT_WORK_TREE', 'GIT_INDEX_FILE',
                'GIT_OBJECT_DIRECTORY', 'GIT_ALTERNATE_OBJECT_DIRECTORIES'):
        env.pop(key, None)
    code = 0
    proc = None
    release = True
    with ExitStack() as hold:
        before, record, job = _acquire_checked(repo, target, hold)
        root, branch, head, lock, _ = before
        try:
            if (preflight(repo, target, lock) != before
                    or line(root, 'symbolic-ref', '--quiet', 'HEAD') != 'refs/heads/' + branch
                    or line(root, 'rev-parse', '--verify', 'HEAD') != head):
                raise Blocked('checkout changed while acquiring lock')
            with _owned_lock(lock, record):
                pass
            with ExitStack() as pipes:
                proc, start = _spawn_gated(root, command, env, job, pipes)
                record = _publish_cmd(lock, record, proc.pid)
                release = False
                start()
            code = _wait_command(proc, job)
            try:
                release = _group_empty(proc, job)
            except OSError as exc:
                if not code:
                    raise
                print(f'cannot confirm group exit: {exc}', file=sys.stderr)
            if not release and not code:
                raise Blocked('foreground command left descendants running')
        finally:
            try:
                if proc is not None and (proc.returncode is None or not release):
                    _stop_command(proc, job)
            except BaseException:
                release = False
                raise
            finally:
                hold.close()
                if not release:
                    print(f'landing lock retained, verify inactivity: {lock}', file=sys.stderr)
                else:
                    try:
                        _release_lock(lock, record)
                    except (Blocked, OSError, ValueError) as exc:
                        if not code:
                            raise
                        print(f'lock release failed: {exc}', file=sys.stderr)
    return code if code >= 0 else 128 - code


def _unlock_preview(repo, target):
    root, branch, _, lock = checkout(repo, detached_target=target)
    try:
        _check_policy(root, branch, lock, target, lock)
    except InvalidRecovery:
        inspection = 'unverifiable'
    else:
        inspection, _ = _inspect_checkout(root)
    state, record = inspect_lock(lock)
    allowed = state == 'dead_reapable' and inspection != 'unverifiable'
    return lock, record, dict(ok=True, lock=str(lock), lock_state=state, checkout_inspection=inspection,
                              can_unlock=allowed, token=record.review_token(lock) if allowed else None)


def unlock_stale(repo, target, reviewed, authorized):
    if (reviewed is not None or authorized) and not (authorized and _HEX.fullmatch(reviewed or '')):
        raise Blocked('require both --token HEX64 and --user-authorized')
    lock, record, report = _unlock_preview(repo, target)
    if reviewed is None:
        return report
    if not report['can_unlock'] or reviewed != report['token']:
        raise Blocked('lock not provably dead or review token mismatch')
    with _recovery(lock):
        current, snapshot, checked = _unlock_preview(repo, target)
        if (current != lock or snapshot != record or not checked['can_unlock']
                or reviewed != checked['token']):
            raise Blocked('lock or checkout changed after review')
        _release_lock(lock, snapshot)
    return dict(checked, lock_state='none', can_unlock=False, token=None, unlocked=True)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    actions = parser.add_subparsers(dest='action', required=True)
    for name in ('doctor', 'preflight', 'with-lock', 'unlock-stale'):
        action = actions.add_parser(name, allow_abbrev=False)
        action.add_argument('--repo', default='.')
        if name != 'doctor':
            action.add_argument('--branch', required=True, help='exact bare target branch')
        if name == 'unlock-stale':
            action.add_argument('--token')
            action.add_argument('--user-authorized', action='store_true')
        if name == 'with-lock':
            action.add_argument('command', nargs=argparse.REMAINDER,
                                help='-- PROGRAM [ARG ...] (foreground only, no detached descendants)')
    args = parser.parse_args(argv)
    try:
        if args.action == 'with-lock':
            if len(args.command) < 2 or args.command[0] != '--' or not args.command[1]:
                parser.error('expected -- PROGRAM [ARG ...]')
            return run_locked(args.repo, args.branch, args.command[1:])
        if args.action == 'unlock-stale':
            report = unlock_stale(args.repo, args.branch, args.token, args.user_authorized)
        else:
            report = dict(check=args.action)
            if args.action == 'doctor':
                root, branch, head, lock = checkout(args.repo, allow_detached=True)
                state = inspect_lock(lock)[0] if lock else 'unknown'
                report.update(lock_state=state, checkout_inspection=_inspect_checkout(root)[0])
            else:
                root, branch, head, lock, _ = preflight(args.repo, args.branch)
            report.update(root=str(root), branch=branch, head=head, lock=str(lock) if lock else None)
        print(json.dumps(report))
        return 0
    except KeyboardInterrupt:
        return 130
    except (Blocked, OSError, ValueError, subprocess.TimeoutExpired) as exc:
        print(f'go-work-native blocked: {exc}', file=sys.stderr)
        return 2


if __name__ == '__main__':
    sys.exit(main())
