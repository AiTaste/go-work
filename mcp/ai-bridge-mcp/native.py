"""Optional Mode B mechanical checks for an exclusive, trusted native Git checkout.

The caller must establish trust, permission, exclusive use, config, handoff and
scope gates separately. Use a trusted PATH and one foreground command for the
edit, diff review and tests. It must wait for all descendants. Never detach,
leave the process group or delegate to an existing service. On interruption or
uncertain termination, verify inactivity manually before clearing a retained lock.
Manual Mode B remains supported. No bridge state or job checks.
"""

import argparse
import ctypes
import hashlib
import json
import ntpath
import os
from pathlib import Path
import re
import secrets
import signal
import stat
import subprocess
import sys
import time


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


def environment():
    # Ignore environment overrides during Git probes.
    return {k: v for k, v in os.environ.items() if not k.upper().startswith('GIT_')}


def git(root, *args):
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


def _check_worktrees(root, head, ref):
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
            if branch == ref or branch in CANDIDATE_BRANCHES or branch.startswith(CANDIDATE_PREFIXES):
                raise Blocked('candidate or target branch in sibling worktree')
            if git(root, 'check-ref-format', branch):
                raise Blocked('unexpected check-ref-format output')


def checkout(repo):
    if not repo:
        raise Blocked('empty repository path')
    root = Path(line(repo, 'rev-parse', '--show-toplevel')).resolve(strict=True)
    ref = line(root, 'symbolic-ref', '--quiet', 'HEAD')
    head = line(root, 'rev-parse', '--verify', 'HEAD')
    if not ref.startswith('refs/heads/') or not re.fullmatch('[0-9a-f]{40}|[0-9a-f]{64}', head):
        raise Blocked('invalid target branch or HEAD')
    branch = ref[len('refs/heads/'):]
    if root.name.lower().startswith('ai-bridge-') or not branch:
        raise Blocked('invalid target checkout')
    _check_worktrees(root, head, ref)
    slug = hashlib.sha256(branch.encode('utf-8')).hexdigest()
    return root, branch, head, root / 'local' / 'locks' / f'landing-{slug}.lock'


def _check_git_drivers(root):
    keys = git(root, 'config', '--includes', '--name-only', '--list', '-z').split(b'\0')
    if keys.pop() or not keys or not all(keys):
        raise Blocked('incomplete Git config output')
    if any(UNSAFE_GIT_EXEC_KEYS.fullmatch(key) for key in keys):
        raise Blocked('unsupported Git driver configuration')


def preflight(repo, target, owned=None):
    root, branch, head, lock = checkout(repo)
    if branch != target or not os.access(root, os.W_OK):
        raise Blocked('wrong target branch or checkout not writable')
    if git(root, 'for-each-ref', '--format=%(refname)', *REFS):
        raise Blocked('candidate or snapshot refs present')
    paths = git(root, 'rev-parse', *(v for name in OPERATIONS for v in ('--git-path', name)))
    paths = paths.decode('utf-8').splitlines()
    if len(paths) != len(OPERATIONS):
        raise Blocked('incomplete Git operation check')
    for name, path in zip(OPERATIONS, paths):
        try:
            (root / path).lstat()
        except FileNotFoundError:
            continue
        raise Blocked(f'Git operation present: {name}')

    # A clean index plus the exact staged entries bind the tree without write-tree.
    index = git(root, 'ls-files', '-v', '-z', '--stage')
    if index and (not index.endswith(b'\0') or any(
            not re.match(rb'H (100644|100755|120000) ([a-f0-9]{40}|[a-f0-9]{64}) 0\t.', row, re.S)
            for row in index[:-1].split(b'\0'))):
        raise Blocked('hidden, unmerged or unsupported index entries')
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
            for entry in lock.parent.iterdir():
                if entry.name.startswith('landing-') and entry != owned:
                    raise Blocked('landing lock present')

    _check_git_drivers(root)
    if git(root, 'status', '--porcelain=v2', '-z', '--untracked-files=all', '--ignore-submodules=none'):
        raise Blocked('dirty index, working tree or untracked files')
    return root, branch, head, lock, hashlib.sha256(index).digest()


def acquire(lock):
    for directory in (lock.parent.parent, lock.parent):
        directory.mkdir(mode=0o700, exist_ok=True)
        if not inspect_path(directory):
            raise Blocked('missing lock parent')
    lock.mkdir(mode=0o700)
    identity = inspect_path(lock)
    token = secrets.token_hex(32)
    data = f'owner_token={token}\npid={os.getpid()}\n'.encode('ascii')
    temp = lock / ('.owner-' + token)
    with temp.open('xb') as stream:
        stream.write(data)
    owner = lock / 'owner'
    # Atomic publish without replacement. POSIX rename would clobber an owner.
    if os.name == 'nt':
        temp.rename(owner)
    else:
        os.link(temp, owner)
        temp.unlink()
    return identity, data


def _check_lock_directory(lock, identity):
    for directory in (lock.parent.parent, lock.parent):
        if not inspect_path(directory):
            raise Blocked('lock parent missing')
    current = inspect_path(lock)
    if not current or not os.path.samestat(current, identity):
        raise Blocked('lock directory changed')


def assert_owner(lock, identity, data):
    _check_lock_directory(lock, identity)
    if list(lock.iterdir()) != [lock / 'owner']:
        raise Blocked('lock directory changed')
    owner = lock / 'owner'
    info = inspect_path(owner, stat.S_ISREG)
    if not info or info.st_nlink != 1 or info.st_size != len(data) or owner.read_bytes() != data:
        raise Blocked('lock ownership changed')


def _release_lock(lock, identity, data):
    delays = (0.05, 0.1, 0.2, 0.4, 0.75)
    owner = lock / 'owner'
    attempted = False
    for delay in (*delays, None):
        try:
            if attempted:
                _check_lock_directory(lock, identity)
                if inspect_path(owner, stat.S_ISREG) is None:
                    break
            assert_owner(lock, identity, data)
            attempted = True
            try:
                owner.unlink()
            except FileNotFoundError:
                pass  # The verified owner is gone. Only an empty, unchanged lock may be removed.
            break
        except OSError as exc:
            if os.name != 'nt' or delay is None or getattr(exc, 'winerror', None) not in (5, 32):
                raise
            time.sleep(delay)

    for delay in (*delays, None):
        try:
            _check_lock_directory(lock, identity)
            if any(lock.iterdir()):
                raise Blocked('lock directory no longer empty')
            lock.rmdir()
            return
        except OSError as exc:
            if os.name != 'nt' or delay is None or getattr(exc, 'winerror', None) not in (5, 32, 145):
                raise
            time.sleep(delay)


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


class WindowsJob:
    """Assign the suspended child before it can spawn anything outside the job."""

    def __init__(self):
        self.api = ctypes.WinDLL('kernel32', use_last_error=True)
        for name in ('CreateJobObjectW', 'CreateToolhelp32Snapshot', 'OpenThread'):
            getattr(self.api, name).restype = ctypes.c_void_p
        self.handle = ctypes.c_void_p(self.api.CreateJobObjectW(None, None))
        if not self.handle:
            raise ctypes.WinError(ctypes.get_last_error())

    def attach(self, proc):
        if not self.api.AssignProcessToJobObject(self.handle, ctypes.c_void_p(int(proc._handle))):
            raise ctypes.WinError(ctypes.get_last_error())
        # Popen closed the primary thread handle. Reopen it by owner PID.
        snapshot = ctypes.c_void_p(self.api.CreateToolhelp32Snapshot(4, 0))  # TH32CS_SNAPTHREAD
        if snapshot.value == ctypes.c_void_p(-1).value:
            raise ctypes.WinError(ctypes.get_last_error())
        try:
            entry = (ctypes.c_uint32 * 7)()  # THREADENTRY32
            entry[0] = ctypes.sizeof(entry)
            more = self.api.Thread32First(snapshot, entry)
            while more:
                if entry[3] == proc.pid:
                    thread = ctypes.c_void_p(self.api.OpenThread(0x0802, False, entry[2]))
                    if not thread:
                        raise ctypes.WinError(ctypes.get_last_error())
                    try:
                        if (self.api.GetProcessIdOfThread(thread) != proc.pid
                                or self.api.ResumeThread(thread) != 1):
                            raise Blocked('cannot resume foreground command')
                        return
                    finally:
                        self.api.CloseHandle(thread)
                more = self.api.Thread32Next(snapshot, entry)
            raise Blocked('missing foreground command thread')
        finally:
            self.api.CloseHandle(snapshot)

    def empty(self):
        # JobObjectBasicAccountingInformation: four LARGE_INTEGERs, four DWORDs.
        accounting = (ctypes.c_uint32 * 12)()
        if not self.api.QueryInformationJobObject(self.handle, 1, accounting,
                                                  ctypes.sizeof(accounting), None):
            raise ctypes.WinError(ctypes.get_last_error())
        return accounting[10] == 0  # ActiveProcesses

    def wait(self, proc):
        # A single infinite WaitForSingleObject can defer Python's Ctrl+C
        # handler until a child that ignores the console event exits.
        while True:
            try:
                return proc.wait(timeout=1)
            except subprocess.TimeoutExpired:
                continue

    def terminate(self):
        if not self.api.TerminateJobObject(self.handle, 1):
            raise ctypes.WinError(ctypes.get_last_error())

    def close(self):
        self.api.CloseHandle(self.handle)


def group_empty(proc, job):
    if job:
        return job.empty()
    try:
        os.killpg(proc.pid, 0)
    except ProcessLookupError:
        return True
    return False


def stop_command(proc, job):
    try:
        if job:
            job.terminate()
        else:
            os.killpg(proc.pid, signal.SIGKILL)
    except ProcessLookupError:
        pass
    except OSError as exc:
        print(f'group termination failed: {exc}', file=sys.stderr)
    if proc.returncode is None:
        try:
            proc.kill()  # Also covers a suspended child if job assignment failed.
        except OSError as exc:
            print(f'command termination failed: {exc}', file=sys.stderr)
        try:
            proc.wait(timeout=5)
        except (OSError, subprocess.TimeoutExpired) as exc:
            print(f'command wait failed: {exc}', file=sys.stderr)


def run_locked(repo, target, command):
    # Preserve caller restrictions while preventing inherited Git path redirection.
    env = os.environ.copy()
    for key in ('GIT_DIR', 'GIT_COMMON_DIR', 'GIT_WORK_TREE', 'GIT_INDEX_FILE',
                'GIT_OBJECT_DIRECTORY', 'GIT_ALTERNATE_OBJECT_DIRECTORIES'):
        env.pop(key, None)
    before = preflight(repo, target)
    root, branch, head, lock, _ = before
    owner = acquire(lock)
    code = 0
    job = proc = None
    release = True
    try:
        assert_owner(lock, *owner)
        if (preflight(repo, target, lock) != before
                or line(root, 'symbolic-ref', '--quiet', 'HEAD') != 'refs/heads/' + branch
                or line(root, 'rev-parse', '--verify', 'HEAD') != head):
            raise Blocked('checkout changed while acquiring lock')
        options = dict(start_new_session=True)
        if os.name == 'nt':
            exe = windows_executable(root, command[0], env.get('PATH', '').split(os.pathsep))
            options = dict(executable=exe, creationflags=0x00000004)  # CREATE_SUSPENDED
            job = WindowsJob()
        assert_owner(lock, *owner)
        release = False
        try:
            proc = subprocess.Popen(command, cwd=root, env=env, shell=False, **options)
        except (OSError, ValueError):
            release = True  # Launch failed before the command could run.
            raise
        if job:
            job.attach(proc)
        code = job.wait(proc) if job else proc.wait()
        try:
            release = group_empty(proc, job)
        except OSError as exc:
            if not code:
                raise
            print(f'cannot confirm group exit: {exc}', file=sys.stderr)
        if not release and not code:
            raise Blocked('foreground command left descendants running')
    except KeyboardInterrupt:
        release = False
        raise
    finally:
        try:
            if not release and proc is not None:
                stop_command(proc, job)
        finally:
            if job:
                job.close()
        if not release:
            print(f'landing lock retained, verify inactivity: {lock}', file=sys.stderr)
        else:
            try:
                _release_lock(lock, *owner)
            except (Blocked, OSError) as exc:
                if not code:
                    raise
                print(f'lock release failed: {exc}', file=sys.stderr)
    return code if code >= 0 else 128 - code


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    actions = parser.add_subparsers(dest='action', required=True)
    for name in ('doctor', 'preflight', 'with-lock'):
        action = actions.add_parser(name, allow_abbrev=False)
        action.add_argument('--repo', default='.')
        if name != 'doctor':
            action.add_argument('--branch', required=True, help='exact bare target branch')
        if name == 'with-lock':
            action.add_argument('command', nargs=argparse.REMAINDER,
                                help='-- PROGRAM [ARG ...] (foreground only, no detached descendants)')
    args = parser.parse_args(argv)
    try:
        if args.action == 'with-lock':
            if len(args.command) < 2 or args.command[0] != '--' or not args.command[1]:
                parser.error('expected -- PROGRAM [ARG ...]')
            return run_locked(args.repo, args.branch, args.command[1:])
        if args.action == 'doctor':
            root, branch, head, lock = checkout(args.repo)
        else:
            root, branch, head, lock, _ = preflight(args.repo, args.branch)
        print(json.dumps(dict(check=args.action, root=str(root), branch=branch,
                              head=head, lock=str(lock))))
        return 0
    except KeyboardInterrupt:
        return 130
    except (Blocked, OSError, ValueError, subprocess.TimeoutExpired) as exc:
        print(f'go-work-native blocked: {exc}', file=sys.stderr)
        return 2


if __name__ == '__main__':
    sys.exit(main())
