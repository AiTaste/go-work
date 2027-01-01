"""Owned Git worktrees: private manifests, UID-owned roots, no push or main-tree writes."""
import codecs
from collections import Counter
import contextlib
import contextvars
import difflib
import functools
import hashlib
import json
import math
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import threading
import time
from typing import NamedTuple, Optional
import uuid

import platform_compat as pc
from platform_compat import _READ as _WIN_READ
from runner import BridgeError, STATE, _pgroup_live_members, _sanitize_path, cwd_path, depth

SAFE_BRANCH = re.compile(r'ai-bridge(?:/|-)[A-Za-z0-9][A-Za-z0-9._/-]{0,150}\Z')
SNAPSHOT_REF_PREFIX = 'refs/ai-bridge-snap/'
SNAPSHOT_REF_RE = re.compile(r'^refs/ai-bridge-snap/[A-Za-z0-9._-]+/[1-9][0-9]{0,5}$')
DIGEST_PATTERN = re.compile(r'sha256:[a-f0-9]{64}\Z')
MAX_DIGEST_BYTES = 128 * 1024 * 1024
MAX_RAW_MANIFEST_BYTES = 512 * 1024 * 1024
MAX_RAW_MANIFEST_FILES = 50000
MAX_CHECKOUT_SIDECAR_BYTES = 16 * 1024 * 1024
MAX_SUBMODULE_DEPTH = 4
MAX_ALLOWED_PATHS = 256
MAX_CLEANUP_DEPTH = 32
MAX_CLEANUP_ENTRIES = 250000
MAX_CLEANUP_JUNCTIONS = 256
MAX_REPORTED_FILES = 200
MAX_CONVERGENCE_SEGMENTS = 5
MAX_HOTSPOT_FILES = 20
MAX_IGNORED_REPORTED = 20
DEFAULT_REWORK_CAP = 1
HARD_REWORK_CAP = 2
EXTRA_REWORK_REASON_LIMIT = 500


def _env_limit(name, default, minimum, maximum):
    raw = os.environ.get(name)
    if raw is None:
        return default
    digits = raw.strip()
    if raw.isascii() and digits.isdecimal():
        # Bound conversion even on Python versions without an integer digit limit.
        significant = digits.lstrip('0') or '0'
        if len(significant) <= len(str(maximum)):
            value = int(significant)
            if minimum <= value <= maximum:
                return value
    raise BridgeError(f'{name} must be an ASCII decimal integer in {minimum}..{maximum}')


def max_digest_bytes():
    return _env_limit('AI_BRIDGE_MAX_DIGEST_BYTES', MAX_DIGEST_BYTES, 1048576, 4294967296)


def max_raw_manifest_bytes():
    return _env_limit('AI_BRIDGE_MAX_RAW_MANIFEST_BYTES', MAX_RAW_MANIFEST_BYTES, 1048576, 8589934592)


def max_raw_manifest_files():
    return _env_limit('AI_BRIDGE_MAX_RAW_MANIFEST_FILES', MAX_RAW_MANIFEST_FILES, 100, 1000000)


def max_checkout_sidecar_bytes():
    return _env_limit('AI_BRIDGE_MAX_CHECKOUT_SIDECAR_BYTES', MAX_CHECKOUT_SIDECAR_BYTES, 65536, 268435456)


def max_cleanup_depth():
    return _env_limit('AI_BRIDGE_MAX_CLEANUP_DEPTH', MAX_CLEANUP_DEPTH, 4, 256)


def max_cleanup_entries():
    return _env_limit('AI_BRIDGE_MAX_CLEANUP_ENTRIES', MAX_CLEANUP_ENTRIES, 100, 5000000)


def max_cleanup_junctions():
    return _env_limit('AI_BRIDGE_MAX_CLEANUP_JUNCTIONS', MAX_CLEANUP_JUNCTIONS, 1, 10000)


def max_submodule_depth():
    return _env_limit('AI_BRIDGE_MAX_SUBMODULE_DEPTH', MAX_SUBMODULE_DEPTH, 1, 32)


def max_allowed_paths():
    return _env_limit('AI_BRIDGE_MAX_ALLOWED_PATHS', MAX_ALLOWED_PATHS, 1, 1024)


def rework_cap_limit():
    return _env_limit('AI_BRIDGE_REWORK_CAP', 0, 0, 100) or None


def _check_limit(name, limit, need):
    if need > limit:
        label = name.lower().replace('_', ' ')
        raise BridgeError(f'{label} limit={limit} exceeded, need at least {need}. Raise AI_BRIDGE_MAX_{name}')


def _safe_git_config():
    fail = 'false' if pc.IS_WINDOWS else '/usr/bin/false'
    config = (
        '-c', 'core.hooksPath=' + pc.DEVNULL_PATH,
        '-c', 'core.fsmonitor=false',
        '-c', 'core.sshCommand=' + fail,
        '-c', 'core.askPass=' + fail,
        '-c', 'core.attributesFile=' + pc.DEVNULL_PATH,
        '-c', 'core.autocrlf=false',
        '-c', 'core.pager=cat',
        '-c', 'diff.external=',
        '-c', 'diff.ignoreSubmodules=none',
        '-c', 'credential.helper=',
        '-c', 'protocol.allow=never',
    )
    if pc.IS_WINDOWS:
        config += ('-c', 'core.longpaths=true')
    return config


SAFE_GIT_CONFIG = _safe_git_config()
_FILE_MODE = 'core.fileMode=false' if pc.IS_WINDOWS else 'core.fileMode=true'
UNSAFE_GIT_EXEC_KEYS = r'^(filter\..+\.(smudge|clean|process|required)|diff\..+\.(command|textconv)|merge\..+\.driver)$'


def safe_git_env():
    """Minimal environment for local git operations, isolating system/global config and untrusted GIT_* overrides."""
    git_path = _sanitize_path(os.environ.get('PATH', ''))
    if not git_path:
        git_path = pc.default_system_path() if pc.IS_WINDOWS else '/usr/local/bin:/opt/homebrew/bin:/usr/bin:/bin:/usr/sbin:/sbin'
    env = {
        'PATH': git_path,
        'HOME': str(Path.home()),
        'LANG': os.environ.get('LANG', 'en_US.UTF-8'),
        'LC_ALL': 'C',
        'GIT_TERMINAL_PROMPT': '0',
        'GIT_OPTIONAL_LOCKS': '0',
        'GIT_CONFIG_NOSYSTEM': '1',
        'GIT_CONFIG_GLOBAL': pc.DEVNULL_PATH,
        'GIT_ATTR_NOSYSTEM': '1',
        'GIT_ALLOW_PROTOCOL': '',
        'GIT_NO_REPLACE_OBJECTS': '1',
    }
    if pc.IS_WINDOWS:
        env.update(pc.windows_essential_env())
    if 'TMPDIR' in os.environ:
        env['TMPDIR'] = os.environ['TMPDIR']
    return env


def _git_binary():
    # CreateProcess does not use the subprocess environment to search PATH.
    if not pc.IS_WINDOWS:
        return 'git'
    binary = pc.find_executable('git.exe', safe_git_env()['PATH'])
    if not binary:
        raise BridgeError('git.exe not found on sanitized PATH')
    return binary


class ReviewEvidenceError(BridgeError):
    pass


class ReviewCancelledError(ReviewEvidenceError):
    pass


class ReviewTimeoutError(ReviewEvidenceError):
    pass


# Also bound plumbing invoked indirectly by observations and snapshot validation.
_review_limit = contextvars.ContextVar('review_limit', default=None)
_review_control = contextvars.ContextVar('review_control', default=None)


def _check_review_control(timeout=None):
    control = _review_control.get()
    if control is None:
        return timeout
    cancel, deadline = control
    if cancel is not None and cancel():
        raise ReviewCancelledError('review evidence materialization cancelled')
    if deadline is not None:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise ReviewTimeoutError('review evidence materialization timed out')
        if timeout is not None:
            return min(timeout, remaining)
    return timeout


class _BinarySummary(NamedTuple):
    size: int
    sha256: str


def _read_review_bytes(stream, limit, text_cap=None, *, blob_size=None):
    """Classify oversized blobs without buffering even their text-like prefix."""
    size = limit if blob_size is None else blob_size
    if size > limit:
        raise ReviewEvidenceError('review evidence exceeds max_bytes or Git read limit')
    if text_cap is None or size <= text_cap:
        chunks = []
        remaining = size + 1 if blob_size is None else size
        while remaining:
            _check_review_control()
            chunk = stream.read(min(65536, remaining))
            if not chunk:
                break
            chunks.append(chunk)
            remaining -= len(chunk)
        if blob_size is None and not remaining:
            raise ReviewEvidenceError('review evidence exceeds max_bytes or Git read limit')
        return b''.join(chunks)

    digest = hashlib.sha256()
    decoder = None
    remaining = size
    while remaining:
        _check_review_control()
        chunk = stream.read(min(65536, remaining))
        if not chunk:
            _check_review_control()
            raise ReviewEvidenceError('incomplete review blob')
        if remaining == size:
            encoding = 'utf-16' if chunk.startswith((b'\xff\xfe', b'\xfe\xff')) else 'utf-8'
            decoder = codecs.getincrementaldecoder(encoding)()
        remaining -= len(chunk)
        digest.update(chunk)
        if decoder:
            try:
                if '\0' in decoder.decode(chunk, final=not remaining):
                    decoder = None
            except UnicodeError:
                decoder = None
    if blob_size is None and stream.read(1):
        raise ReviewEvidenceError('working-tree size changed during review')
    if decoder:
        raise ReviewEvidenceError('mandatory review evidence exceeds max_bytes')
    return _BinarySummary(size, digest.hexdigest())


def _bounded_git_output(command, limit, timeout, env=None, text_cap=None, blob_oid=None):
    eff_timeout = _check_review_control(timeout)
    control = _review_control.get()
    cancel_fn, ctrl_deadline = control if control is not None else (None, None)
    stdin = subprocess.PIPE if blob_oid is not None else subprocess.DEVNULL
    with subprocess.Popen(command, stdin=stdin, stdout=subprocess.PIPE,
                          stderr=subprocess.DEVNULL, env=env or safe_git_env()) as proc:
        done = threading.Event()
        kill_at = time.monotonic() + eff_timeout
        if ctrl_deadline is not None:
            kill_at = min(kill_at, ctrl_deadline)
        watcher = timer = None
        if cancel_fn is not None:
            def _watch():
                while not done.is_set():
                    if cancel_fn():
                        with contextlib.suppress(OSError):
                            proc.kill()
                        return
                    rem = kill_at - time.monotonic()
                    if rem <= 0:
                        with contextlib.suppress(OSError):
                            proc.kill()
                        return
                    done.wait(min(0.05, rem))
            watcher = threading.Thread(target=_watch, name='git-review-watch', daemon=True)
            watcher.start()
        else:
            timer = threading.Timer(max(0.0, kill_at - time.monotonic()), proc.kill)
            timer.start()
        try:
            try:
                if blob_oid is None:
                    raw = _read_review_bytes(proc.stdout, limit)
                else:
                    # One cat-file --batch request supplies size and content atomically.
                    proc.stdin.write(blob_oid + b'\n')
                    proc.stdin.close()
                    header = proc.stdout.readline(128).split()
                    if len(header) != 3 or header[:2] != [blob_oid, b'blob'] or not header[2].isdigit():
                        _check_review_control()
                        raise ReviewEvidenceError('invalid review blob header')
                    size = int(header[2])
                    raw = _read_review_bytes(proc.stdout, limit, text_cap, blob_size=size)
                    if proc.stdout.read(2) != b'\n' or (isinstance(raw, bytes) and len(raw) != size):
                        _check_review_control()
                        raise ReviewEvidenceError('incomplete review blob')
                code = proc.wait()
            except OSError:
                _check_review_control()
                raise
            _check_review_control()
            return code, raw
        finally:
            done.set()
            if timer is not None:
                timer.cancel()
            if watcher is not None:
                watcher.join(1)
            if proc.poll() is None:
                with contextlib.suppress(OSError):
                    proc.kill()


def git_config_args(repo=None):
    """Return SAFE_GIT_CONFIG plus explicit CLI overrides neutralizing any repo/included filter/diff/merge executors."""
    args = list(_safe_git_config())
    if repo is None:
        return args
    try:
        command = [_git_binary(), *args, '-C', str(repo), 'config', '--includes',
                   '--name-only', '--get-regexp', UNSAFE_GIT_EXEC_KEYS]
        if _review_limit.get() is not None:
            code, raw = _bounded_git_output(command, _review_limit.get(), 10)
            probe = subprocess.CompletedProcess(command, code, raw.decode('utf-8'))
        else:
            probe = subprocess.run(command, text=True, encoding='utf-8' if pc.IS_WINDOWS else None,
                                   stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                   env=safe_git_env(), timeout=10)
    except (OSError, subprocess.TimeoutExpired):
        raise BridgeError('unable to inspect repository git config safely')
    if probe.returncode not in (0, 1):
        raise BridgeError('unable to inspect repository git config safely')
    if probe.returncode == 0:
        for key in sorted({line.strip() for line in probe.stdout.splitlines() if line.strip()}):
            args += ['-c', key + ('=false' if key.lower().endswith('.required') else '=')]
    return args


_git_configs = contextvars.ContextVar('git_configs', default={})


@contextlib.contextmanager
def scoped_git_config(repo):
    """Share a config probe only within this call and repository context."""
    configs = _git_configs.get()
    key = pc.normalize_path_key(repo)
    if key in configs:
        yield
        return
    token = _git_configs.set({**configs, key: git_config_args(repo)})
    try:
        yield
    finally:
        _git_configs.reset(token)


_STATIC_CONFIG_PLUMBING = frozenset({
    'branch', 'check-ignore', 'check-ref-format', 'commit-tree', 'for-each-ref',
    'ls-files', 'ls-tree', 'merge-base', 'mktree', 'rev-list', 'rev-parse',
    'show-ref', 'symbolic-ref', 'update-ref', 'version', 'write-tree',
})


def _git_subcommand(args):
    i = 0
    while i < len(args):
        token = args[i]
        if token == '-c':
            i += 2
            continue
        if isinstance(token, str) and not token.startswith('-'):
            return token, args[i + 1:]
        return None, ()
    return None, ()


def _can_reuse_git_config(args):
    """Allow scoped config reuse only for non-filter object/ref/index plumbing."""
    if not args:
        return False
    cmd, rest = _git_subcommand(args)
    if cmd in _STATIC_CONFIG_PLUMBING:
        return True
    opts = []
    for arg in rest:
        if not isinstance(arg, str):
            return False
        if arg == '--':
            break
        opts.append(arg)
    if cmd == 'cat-file':
        if opts == ['--batch']:
            return True
        return bool(opts) and opts[0] in ('-t', '-s', 'blob') and all(
            not a.startswith('-') or a in ('-t', '-s') for a in opts)
    if cmd == 'diff-tree':
        return '--name-only' in opts and all(
            not a.startswith('-') or a in ('-r', '--name-only', '--no-commit-id', '--no-renames', '-z',
                                           '--ignore-submodules=none') for a in opts)
    if cmd == 'diff-index':
        return '--cached' in opts and '--name-only' in opts and all(
            not a.startswith('-') or a in ('--cached', '--no-renames', '--name-only', '-z') for a in opts)
    if cmd == 'show':
        return ('-s' in opts or '--no-patch' in opts) and all(
            not a.startswith('-') or a in ('-s', '--no-patch') or a.startswith('--format=') for a in opts)
    if cmd == 'log':
        return all(not a.startswith('-') or a in ('-m', '--raw', '--root', '--no-renames', '--no-abbrev', '-z')
                   or a.startswith('--format=') for a in opts)
    if cmd == 'hash-object':
        return bool(opts) and all(a in ('-w', '--stdin') for a in opts)
    if cmd == 'read-tree':
        return all(a == '--empty' or not a.startswith('-') for a in opts)
    if cmd == 'update-index':
        return '--index-info' in opts and all(a in ('-z', '--index-info') for a in opts)
    return False


def _read_config_args(repo, args=None):
    if _can_reuse_git_config(args):
        cached = _git_configs.get().get(pc.normalize_path_key(repo))
        if cached is not None:
            return cached
    return git_config_args(repo)


class _RemovalLockError(BridgeError):
    """Git reported a filesystem failure during worktree deletion."""


def git(repo, *args):
    if _review_limit.get() is not None:
        return _git_bytes(repo, args).decode('utf-8').removesuffix('\n')
    result = subprocess.run([_git_binary(), *_read_config_args(repo, args), '-C', str(repo)] + list(args),
                            text=True, encoding='utf-8' if pc.IS_WINDOWS else None,
                            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                            env=safe_git_env(), timeout=30)
    if result.returncode:
        message = 'git ' + args[0] + ' failed (exit ' + str(result.returncode) + ')'
        # LC_ALL=C. Keep stderr private and classify only removal diagnostics.
        if (pc.IS_WINDOWS and args[:2] == ('worktree', 'remove') and re.search(
                r"^(?:error|warning|fatal): (?:failed to delete|unable to (?:unlink|rmdir|remove)) .+: "
                r"(?:Permission denied|Access is denied|Sharing violation|Directory not empty)\.?$",
                result.stderr, re.MULTILINE | re.IGNORECASE)):
            raise _RemovalLockError(message)
        raise BridgeError(message)
    return result.stdout.rstrip('\n')


def repository(value):
    if pc.IS_WINDOWS and isinstance(value, str):
        if '\x00' in value or not pc.is_abs_path(value):
            raise BridgeError('repo_path must be absolute')
        _reject_symlink_components(value)
    repo = cwd_path(value)
    try:
        root = git(repo, 'rev-parse', '--show-toplevel')
    except BridgeError:
        if any((parent / '.svn').is_dir() for parent in (Path(repo), *Path(repo).parents)):
            raise BridgeError('SVN-only repository detected; Mode A requires Git (switch to Mode B for SVN)')
        raise
    if not pc.paths_equal(root, repo):
        raise BridgeError('repo_path must be the repository root')
    return repo


def branch(value):
    if not isinstance(value, str) or not SAFE_BRANCH.fullmatch(value) or '..' in value or '@{' in value:
        raise BridgeError('branch must use owned ai-bridge/ or ai-bridge- prefix and safe characters')
    if subprocess.run([_git_binary(), *SAFE_GIT_CONFIG, 'check-ref-format', '--branch', value],
                      stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                      env=safe_git_env(), timeout=10).returncode:
        raise BridgeError('invalid branch_name')
    return value


def _private_dir(path):
    try:
        return pc.ensure_private_dir(path)
    except (OSError, ValueError) as exc:
        raise BridgeError('unsafe private directory') from exc


def _existing_worktrees_dir():
    """Verify existing state without creating directories or changing permissions."""
    state = Path(STATE)
    for path, label in ((state, 'state'), (state / 'worktrees', 'worktrees state')):
        try:
            if pc.IS_WINDOWS:
                with pc.open_pinned_dir(path, verify_owner_check=True):
                    pass
            else:
                pc.verify_owner(path, is_dir=True)
                if stat.S_IMODE(path.lstat().st_mode) != 0o700:
                    raise PermissionError('expected mode 0700')
        except FileNotFoundError:
            return None
        except (OSError, ValueError) as exc:
            raise BridgeError('unsafe bridge ' + label + ' directory') from exc
    return state / 'worktrees'


def manifest_path(path, *, create=True):
    if create:
        root = _private_dir(STATE / 'worktrees')
    else:
        root = _existing_worktrees_dir()
        if root is None:
            return None
    return root / state_filename(path)


def state_filename(path):
    return hashlib.sha256(pc.normalize_path_key(path).encode()).hexdigest() + '.json'


MAX_STATE_BYTES = 1024 * 1024
MANIFEST_HEADROOM_BYTES = 4096
MAX_RESUME_MANIFEST_BYTES = MAX_STATE_BYTES - MANIFEST_HEADROOM_BYTES


def read_state_json(path, *, dir_fd=None):
    """Read one bounded regular file, optionally relative to a pinned state directory."""
    return _read_json(path, MAX_STATE_BYTES, dir_fd=dir_fd)


def _read_json(path, limit, *, dir_fd=None, owned=False, limit_name=None):
    if pc.IS_WINDOWS or isinstance(dir_fd, (pc.PinnedDir, str, Path)):
        if dir_fd is None:
            path = Path(path).absolute()
            if owned:
                pc.verify_owner(path, is_dir=False, allow_group_read=True)
            dir_fd, path = path.parent, path.name
        elif isinstance(dir_fd, int):
            raise OSError('expected a pinned Windows directory')
        try:
            raw = pc.open_regular_readonly(dir_fd, str(path), max_bytes=limit)
        except ValueError as exc:
            if limit_name and str(exc) == 'oversized file':
                _check_limit(limit_name, limit, limit + 1)
            raise OSError('unsafe bridge state file') from exc
    else:
        flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC
        fd = os.open(str(path), flags, dir_fd=dir_fd)
        try:
            if owned:
                pc.verify_owner(fd, is_dir=False, allow_group_read=True)
            st = os.fstat(fd)
            if limit_name and stat.S_ISREG(st.st_mode):
                _check_limit(limit_name, limit, st.st_size)
            if not stat.S_ISREG(st.st_mode) or st.st_size > limit:
                raise OSError('unsafe bridge state file')
            with os.fdopen(fd, 'rb', closefd=False) as stream:
                raw = stream.read(limit + 1)
        finally:
            os.close(fd)
        if limit_name:
            _check_limit(limit_name, limit, len(raw))
        if len(raw) > limit:
            raise OSError('oversized bridge state file')
    return json.loads(raw.decode('utf-8'))


def _read_manifest_file(mp):
    """Read a regular non-symlink ownership manifest file safely; return None only when absent."""
    try:
        data = _read_json(mp, MAX_STATE_BYTES, owned=True)
    except FileNotFoundError:
        return None
    except OSError as exc:
        raise BridgeError('unsafe worktree ownership manifest') from exc
    except (ValueError, RecursionError) as exc:
        raise BridgeError('invalid worktree ownership manifest') from exc
    if not isinstance(data, dict):
        raise BridgeError('invalid worktree ownership manifest')
    return data


def _matches_path(stored, path):
    return (isinstance(stored, str) and pc.is_abs_path(stored)
            and '..' not in Path(stored).parts and pc.paths_equal(stored, path))


def git_common_dir(repo):
    return (Path(repo) / git(repo, 'rev-parse', '--git-common-dir')).resolve()


def _matches_repo(record, repo):
    if 'git_common_dir' not in record:
        return _matches_path(record.get('repo_path'), repo)
    common = record['git_common_dir']
    return (isinstance(common, str) and pc.is_local_absolute_path(common) and '\x00' not in common
            and _matches_path(common, str(git_common_dir(repo))))


def _registration_repo(record, path):
    """Use the surviving candidate's inventory only when its shared Git identity matches."""
    origin = record['repo_path']
    try:
        if not _worktree_missing(origin):
            validated = repository(origin)
            if _matches_repo(record, validated):
                return validated
    except (BridgeError, OSError):
        pass  # A former linked checkout may now contain a non-repository or unsafe link.
    if _matches_repo(record, path):
        return str(path)
    raise BridgeError('worktree registration repository mismatch')


def _resolved(path):
    if pc.IS_WINDOWS:
        _reject_symlink_components(path)
    return Path(path).resolve()


def owned_worktree_paths(cwd, *, manifests=None, create=True):
    """Find owned ancestors outermost first. A pre-read inventory or create=False avoids creating state."""
    if pc.IS_WINDOWS and manifests is not None:
        keyed = {pc.normalize_path_key(k): v for k, v in manifests.items()}
        if len(keyed) != len(manifests):
            raise BridgeError('ambiguous worktree ownership manifests')
        manifests = keyed
    try:
        cur = _resolved(cwd)
    except OSError:
        return []
    found = []
    for root in (cur, *cur.parents):
        if manifests is not None:
            record = manifests.get(pc.normalize_path_key(root))
        else:
            mp = manifest_path(root, create=create)
            record = _read_manifest_file(mp) if mp is not None else None
        if record is None:
            continue
        try:
            if (not isinstance(record, dict) or not _matches_path(record.get('worktree_path'), root)
                    or record.get('state') not in ('active', 'in_use', 'unsettled', 'removing')
                    or not isinstance(record.get('repo_path'), str)):
                raise BridgeError('invalid worktree ownership manifest')
            if root.is_dir() or record.get('state') != 'removing':
                verify_registered_branch(_registration_repo(record, root), root, branch(record.get('branch_name')))
        except BridgeError:
            raise
        except (OSError, ValueError, TypeError, KeyError) as exc:
            raise BridgeError('invalid worktree ownership manifest') from exc
        found.append(root)
    found.reverse()  # Outermost first: deterministic lock ordering.
    return found


def _assert_owned_manifests_idle(paths, exclude=(), *, create=True):
    """Fail closed if any owned worktree manifest in paths (excluding exclude) is not active and idle."""
    excluded = {_resolved(p) for p in exclude}
    for wt in paths:
        resolved = _resolved(wt)
        if resolved in excluded:
            continue
        mp = manifest_path(resolved, create=create)
        rec = _read_manifest_file(mp) if mp is not None else None
        if not isinstance(rec, dict) or not _matches_path(rec.get('worktree_path'), resolved):
            raise BridgeError('invalid worktree ownership manifest')
        state = rec.get('state')
        status = rec.get('status', 'idle')
        if state != 'active' or status != 'idle':
            label = 'ancestor worktree ' if excluded else 'worktree '
            raise BridgeError(label + str(resolved) + ' is not idle (state=' + str(state) + '); settle it first')


def owned_worktree_path(cwd):
    """Return the nearest owned worktree containing cwd, or None."""
    found = owned_worktree_paths(cwd)
    return found[-1] if found else None


def _nested_owned_worktree(parent_path):
    """Return the path of any non-removed owned worktree nested strictly inside parent_path."""
    wt_dir = STATE / 'worktrees'
    if not wt_dir.is_dir():
        return None
    target = _resolved(parent_path)
    for mp in sorted(wt_dir.glob('*.json')):
        if pc.is_reparse_point(mp):
            continue
        try:
            record = _read_json(mp, MAX_STATE_BYTES, owned=True)
        except (OSError, ValueError):
            continue
        if (not isinstance(record, dict)
                or record.get('state') in ('removed', 'cleaned', 'create_failed')):
            continue
        wt = record.get('worktree_path')
        if not isinstance(wt, str) or not wt:
            continue
        try:
            resolved = _resolved(wt)
        except OSError:
            continue
        if target in resolved.parents:
            return str(resolved)
    return None


def lease_path(path, *, create=True):
    mp = manifest_path(path, create=create)
    return None if mp is None else mp.with_suffix('.lease.lock')


def _open_lease(lp, *, readonly=False):
    fd = pc.open_lock_file(lp, readonly=readonly, create=not readonly)
    try:
        pc.verify_owner(fd, is_dir=False)
        return os.fdopen(fd, 'rb' if readonly else 'r+b')
    except BaseException:
        os.close(fd)
        raise


def _lock_lease(stream, exclusive, nonblocking):
    try:
        pc.lock_file(stream, exclusive=exclusive, nonblocking=exclusive or nonblocking)
    except BlockingIOError as exc:
        raise BridgeError('worktree is currently leased by an active task; wait or cancel first') from exc


@contextlib.contextmanager
def hold_lease(worktree_path, exclusive=False, nonblocking=False, readonly=False):
    """Hold a shared or exclusive lease without creating state for read-only callers."""
    path = _resolved(worktree_path)
    if readonly and exclusive:
        raise BridgeError('readonly lease cannot be exclusive')
    lp = lease_path(path, create=not readonly)
    if lp is None:
        yield
        return
    try:
        stream = _open_lease(lp, readonly=readonly)
    except FileNotFoundError as exc:
        if not readonly:
            raise
        mp = manifest_path(path, create=False)
        if mp is None or not os.path.lexists(mp):
            yield
            return
        raise BridgeError('missing worktree lease file; refusing unlocked read-only inspection') from exc
    except OSError as exc:
        raise BridgeError('unsafe worktree lease file') from exc
    with stream:
        _lock_lease(stream, exclusive, nonblocking)
        try:
            yield
        finally:
            pc.unlock_file(stream)


def _try_exclusive_lease(worktree_path):
    stream = _open_lease(lease_path(worktree_path))
    try:
        _lock_lease(stream, True, True)
        return stream
    except BaseException:
        stream.close()
        raise


def release_lease(stream):
    try:
        pc.unlock_file(stream)
    finally:
        stream.close()


def acquire_ancestor_leases(paths, *, missing_target=False):
    """Acquire exclusive nonblocking leases on the union, outer to inner."""
    # Cleanup must still lease the absent target, but can only verify registration of its ancestors.
    def ancestors_for(p):
        return owned_worktree_paths(p.parent if missing_target else p)

    resolved = [_resolved(p) for p in paths]
    owned = {p: ancestors_for(p) for p in resolved}
    targets = set(owned)
    for ancestors in owned.values():
        targets.update(ancestors)
    streams = []
    try:
        for target in sorted(targets):
            streams.append(_try_exclusive_lease(target))
        for p, ancestors in owned.items():
            if ancestors_for(p) != ancestors:
                raise BridgeError('worktree ownership changed while acquiring leases')
            _assert_owned_manifests_idle(ancestors, exclude=[p])
        return streams
    except BaseException:
        for stream in reversed(streams):
            release_lease(stream)
        raise


_HELD_EXCLUSIVE_ANCESTORS = threading.local()


def thread_holds_exclusive_ancestor_lease(path):
    held = getattr(_HELD_EXCLUSIVE_ANCESTORS, 'counts', None)
    if not held:
        return False
    return held.get(_resolved(path), 0) > 0


@contextlib.contextmanager
def hold_ancestor_leases(path, exclusive=True, nonblocking=True, readonly=False, *, missing_target=False):
    """Lease a target and every owned ancestor, and revalidate the ancestry."""
    resolved = _resolved(path)
    if exclusive and nonblocking:
        streams = acquire_ancestor_leases([path], missing_target=missing_target)
        held = getattr(_HELD_EXCLUSIVE_ANCESTORS, 'counts', None)
        if held is None:
            held = {}
            _HELD_EXCLUSIVE_ANCESTORS.counts = held
        held[resolved] = held.get(resolved, 0) + 1
        try:
            yield
        finally:
            if held.get(resolved, 0) <= 1:
                held.pop(resolved, None)
            else:
                held[resolved] -= 1
            for stream in reversed(streams):
                release_lease(stream)
        return
    owned = owned_worktree_paths(path, create=not readonly)
    with contextlib.ExitStack() as leases:
        for target in sorted(set(owned + [resolved])):
            leases.enter_context(hold_lease(target, exclusive=exclusive, nonblocking=nonblocking, readonly=readonly))
        if owned_worktree_paths(path, create=not readonly) != owned:
            raise BridgeError('worktree ownership changed while acquiring leases')
        _assert_owned_manifests_idle(owned, exclude=[resolved], create=not readonly)
        if exclusive:
            held = getattr(_HELD_EXCLUSIVE_ANCESTORS, 'counts', None)
            if held is None:
                held = {}
                _HELD_EXCLUSIVE_ANCESTORS.counts = held
            held[resolved] = held.get(resolved, 0) + 1
            try:
                yield
            finally:
                if held.get(resolved, 0) <= 1:
                    held.pop(resolved, None)
                else:
                    held[resolved] -= 1
        else:
            yield


def main_worktree_root(repo):
    """Parse the complete inventory, including the main checkout for a linked target."""
    version = re.fullmatch(r'git version (\d+)\.(\d+)\b[^\r\n]*', git(repo, 'version'))
    if not version:
        raise BridgeError('unknown Git version')
    nul = tuple(map(int, version.groups())) >= (2, 36)
    args = ['worktree', 'list', '--porcelain'] + (['-z'] if nul else [])
    text = _git_bytes(repo, args).decode('utf-8')
    sep = '\0' if nul else '\n'
    if not text.endswith(sep * 2) or (not nul and ('\r' in text or '\0' in text)):
        raise BridgeError('ambiguous worktree inventory')
    roots = {}
    for block in text[:-2].split(sep * 2):
        fields = block.split(sep)
        if (len(fields) < 3 or not fields[0].startswith('worktree ')
                or not re.fullmatch(r'HEAD (?:[0-9a-f]{40}|[0-9a-f]{64})', fields[1])
                or not re.fullmatch(r'detached|branch refs/heads/[^\s]+', fields[2])):
            raise BridgeError('malformed or bare worktree inventory')
        attrs = fields[3:]
        for key in ('locked', 'prunable'):
            if attrs and re.fullmatch(key + r'( .+)?', attrs[0], re.S):
                attrs.pop(0)
        path = Path(fields[0][len('worktree '):])
        key = pc.normalize_path_key(path)
        if attrs or not pc.is_abs_path(path) or '..' in path.parts or key in roots:
            raise BridgeError('ambiguous worktree inventory')
        roots[key] = path
    main = next(iter(roots.values()))
    if pc.normalize_path_key(repo) not in roots:
        raise BridgeError('target missing from worktree inventory')
    _reject_symlink_components(main)
    with pc.open_pinned_dir(main, allow_top_level_alias=False, state_base=not pc.IS_WINDOWS):
        repository(str(main))
        common = (main / git(main, 'rev-parse', '--git-common-dir')).resolve()
        if (not pc.paths_equal(common, (Path(repo) / git(repo, 'rev-parse', '--git-common-dir')).resolve())
                or not pc.paths_equal(common, Path(git(main, 'rev-parse', '--absolute-git-dir')).resolve())):
            raise BridgeError('main worktree identity mismatch')
    return main


def registered_worktrees(repo):
    """Index porcelain records by filesystem identity, keeping ref names case sensitive."""
    entries = {}
    for block in git(repo, 'worktree', 'list', '--porcelain').split('\n\n'):
        first = block.partition('\n')[0]
        path = first.removeprefix('worktree ')
        if not first.startswith('worktree ') or not pc.is_abs_path(path):
            raise BridgeError('invalid worktree inventory')
        key = pc.normalize_path_key(path)
        if key in entries:
            raise BridgeError('ambiguous worktree inventory')
        entries[key] = block
    return entries


def verify_registered_branch(repo, path, name):
    """Refuse unless git registers path as a worktree checked out on refs/heads/<name> (not detached)."""
    if pc.IS_WINDOWS:
        _reject_symlink_components(repo)
        _reject_symlink_components(path)
    entry = registered_worktrees(repo).get(pc.normalize_path_key(path))
    if not entry:
        raise BridgeError('candidate worktree is not registered in git')
    if 'branch refs/heads/' + name not in entry.splitlines():
        raise BridgeError('candidate worktree branch identity mismatch (detached HEAD or switched branch); re-review required')
    if not pc.paths_equal(git(path, 'rev-parse', '--show-toplevel'), path):
        raise BridgeError('candidate worktree identity mismatch')
    try:
        current = git(path, 'symbolic-ref', '-q', 'HEAD')
    except BridgeError:
        raise BridgeError('candidate worktree HEAD is detached; re-review required')
    if current != 'refs/heads/' + name:
        raise BridgeError('candidate worktree branch changed; re-review required')


def _temp_base():
    # tempfile.gettempdir() probes by creating a file on the first call.
    if tempfile.tempdir is not None:
        return Path(os.fsdecode(tempfile.tempdir))
    candidates = [os.environ.get(key) for key in ('TMPDIR', 'TEMP', 'TMP')]
    if not pc.IS_WINDOWS:
        candidates.extend(('/tmp', '/var/tmp', '/usr/tmp'))
    for value in candidates:
        if (value and pc.is_local_absolute_path(value) and os.path.isdir(value)
                and os.access(value, os.W_OK | os.X_OK)):
            return Path(value)
    raise BridgeError('no usable local temporary directory')


class UnsafeRootComponent(BridgeError):
    def __init__(self, path, message):
        super().__init__(message)
        self.path = path


def _resolve_worktree_root(raw):
    if not pc.is_local_absolute_path(raw):
        raise BridgeError('worktree root must be local and absolute without ..')
    try:
        _reject_symlink_components(raw, worktree_root=True)
    except BridgeError as exc:
        # Keep the original spelling for a no-follow inspection alongside STATE.
        raise UnsafeRootComponent(raw, str(exc)) from exc
    return Path(raw).resolve()


def uid_tmp_root():
    """Plan the UID-scoped root. Only create() may materialize it."""
    return pc.default_worktree_base(_resolve_worktree_root(_temp_base()))


def _is_same_or_under(child, parent):
    """Return True iff resolved child equals parent or lies strictly inside parent."""
    if pc.paths_equal(child, parent):
        return True
    try:
        child.relative_to(parent)
        return True
    except ValueError:
        if not pc.IS_WINDOWS:
            return False
        ckey = pc.normalize_path_key(child).rstrip('\\/')
        pkey = pc.normalize_path_key(parent).rstrip('\\/')
        return ckey == pkey or ckey.startswith(pkey + '\\') or ckey.startswith(pkey + '/')


def _has_git_dir_marker(directory):
    """Detect regular (.git) or bare (HEAD + objects/ + refs/) Git repository directories."""
    if os.path.lexists(str(directory / '.git')):
        return True
    try:
        return ((directory / 'HEAD').is_file()
                and (directory / 'objects').is_dir()
                and (directory / 'refs').is_dir())
    except OSError:
        return True


def _operator_worktree_root():
    """Return validated operator-configured AI_BRIDGE_WORKTREE_ROOT, or None if unset."""
    raw_env = os.environ.get('AI_BRIDGE_WORKTREE_ROOT', '')
    if not raw_env:
        return None
    if any(ord(c) < 32 for c in raw_env):
        raise BridgeError('AI_BRIDGE_WORKTREE_ROOT contains invalid control characters')
    env_root = raw_env.strip()
    if not env_root:
        return None
    if not pc.is_abs_path(env_root):
        raise BridgeError('AI_BRIDGE_WORKTREE_ROOT must be absolute')
    resolved = _resolve_worktree_root(env_root)
    if resolved == resolved.parent or len(resolved.parts) < 2:
        raise BridgeError('AI_BRIDGE_WORKTREE_ROOT cannot be a filesystem root')
    if any(part.lower() == '.git' for part in resolved.parts):
        raise BridgeError('AI_BRIDGE_WORKTREE_ROOT must not be inside a .git directory')
    exact_forbidden = []
    temp_candidates = [tempfile.tempdir]
    for key in ('TMPDIR', 'TEMP', 'TMP'):
        val = os.environ.get(key, '').strip()
        if val and pc.is_abs_path(val):
            temp_candidates.append(val)
    if not pc.IS_WINDOWS:
        temp_candidates.extend(
            ('/tmp', '/var/tmp', '/private/tmp', '/private/var/tmp', '/dev/shm',
             '/var', '/etc', '/usr', '/bin', '/sbin', '/lib', '/opt', '/dev',
             '/proc', '/sys', '/System', '/Library', '/Applications', '/Volumes')
        )
    for candidate in temp_candidates:
        if candidate:
            try:
                exact_forbidden.append(Path(candidate))
                exact_forbidden.append(Path(candidate).resolve())
            except OSError:
                pass
    try:
        home = Path.home().resolve()
        exact_forbidden.append(home)
        if len(home.parts) >= 2 and home.parent != home.parent.parent:
            exact_forbidden.append(home.parent)
    except (OSError, RuntimeError):
        pass
    if pc.IS_WINDOWS:
        for key in ('USERPROFILE', 'LOCALAPPDATA', 'APPDATA', 'PROGRAMDATA', 'PUBLIC', 'ALLUSERSPROFILE'):
            val = os.environ.get(key, '').strip()
            if val and pc.is_abs_path(val):
                try:
                    exact_forbidden.append(Path(val).resolve())
                except OSError:
                    pass
        for key in ('SYSTEMROOT', 'WINDIR', 'PROGRAMFILES', 'PROGRAMFILES(X86)'):
            val = os.environ.get(key, '').strip()
            if val and pc.is_abs_path(val):
                try:
                    sys_root = Path(val).resolve()
                except OSError:
                    continue
                if _is_same_or_under(resolved, sys_root):
                    raise BridgeError('AI_BRIDGE_WORKTREE_ROOT cannot point inside a Windows system directory')
    for forbidden in exact_forbidden:
        if pc.paths_equal(resolved, forbidden):
            raise BridgeError('AI_BRIDGE_WORKTREE_ROOT must be a dedicated subdirectory, not a system/profile/temp root')
    return resolved


def default_worktree_root(repo):
    op_root = _operator_worktree_root()
    if op_root is not None:
        return op_root
    candidate = Path(repo) / 'local/worktrees.noindex'
    if pc.IS_WINDOWS:
        _reject_symlink_components(candidate)
    if subprocess.run([_git_binary(), *SAFE_GIT_CONFIG, '-C', repo, 'check-ignore', '-q', '--', str(candidate)],
                      stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                      env=safe_git_env(), timeout=10).returncode == 0:
        return candidate
    return uid_tmp_root()


def _reject_symlink_components(raw_path, *, worktree_root=False):
    """Reject '..' and any user-level symlink along raw_path before resolving (allow only top-level OS links like /var, /tmp)."""
    raw_path = Path(raw_path)
    if pc.IS_WINDOWS and not pc.is_abs_path(raw_path):
        raise BridgeError('worktree path must be absolute')
    if '..' in raw_path.parts:
        raise BridgeError('worktree path must not contain ..')
    cur = Path(raw_path.anchor)
    if pc.IS_WINDOWS and raw_path.drive and not raw_path.drive.startswith('\\\\') and _is_link(cur):
        raise BridgeError('worktree root must not traverse symlinks or junctions')
    for part in raw_path.parts[1:]:
        cur = cur / part
        if _is_link(cur):
            if (pc.IS_WINDOWS or len(cur.parts) > 2
                    or (worktree_root and (sys.platform != 'darwin' or cur.name not in ('tmp', 'var')))):
                raise BridgeError('worktree root must not traverse symlinks or junctions')
            cur = Path(os.path.realpath(str(cur)))
    return cur


def _is_link(path):
    try:
        return pc.is_reparse_point(path)
    except FileNotFoundError:
        return False
    except OSError as exc:
        raise BridgeError('unable to verify worktree path component') from exc


def _reject_symlink_suffix(base, target):
    """Ensure no component from base down to target is a symlink or junction."""
    cur = base
    for part in target.relative_to(base).parts:
        cur = cur / part
        if _is_link(cur):
            raise BridgeError('worktree root must not traverse symlinks or junctions')


def normalize_allowed_paths(values):
    """Validate and normalize optional repo-relative allowed write path prefixes."""
    if values is None:
        return None
    limit = max_allowed_paths()
    if not isinstance(values, list) or not values:
        raise BridgeError(f'allowed_paths must be a non-empty list of 1..{limit} repo-relative paths')
    _check_limit('ALLOWED_PATHS', limit, len(values))
    normalized = set()
    for item in values:
        if not isinstance(item, str) or not item or len(item) > 256:
            raise BridgeError('each allowed_paths entry must be a non-empty string (<=256 chars)')
        if pc.IS_WINDOWS:
            item = item.replace('\\', '/')
        if '\x00' in item or '\\' in item or any(ord(c) < 32 for c in item):
            raise BridgeError('invalid characters in allowed_paths entry')
        if item.startswith('/'):
            raise BridgeError('allowed_paths entries must be repo-relative, not absolute')
        raw_parts = [p for p in item.split('/') if p]
        if any(p == '..' for p in raw_parts):
            raise BridgeError('allowed_paths entries must not contain ..')
        clean_parts = [p for p in raw_parts if p != '.']
        clean = '/'.join(clean_parts) if clean_parts else '.'
        if re.match(r'^[a-zA-Z]:(?:/|$)', clean) or (pc.IS_WINDOWS and ':' in clean):
            raise BridgeError('allowed_paths entries must be repo-relative, not absolute')
        normalized.add(clean)
    return sorted(normalized)


PATH_JSON_PREFIX = 'non-utf8:hex:'


def encode_path_json(raw):
    """Injectively encode filesystem path bytes into surrogate-free JSON strings."""
    try:
        decoded = raw.decode('utf-8')
    except UnicodeDecodeError:
        return PATH_JSON_PREFIX + raw.hex()
    return PATH_JSON_PREFIX + raw.hex() if decoded.startswith(PATH_JSON_PREFIX) else decoded


def path_in_allowed_bytes(raw_path, allowed_paths):
    try:
        return path_in_allowed(raw_path.decode('utf-8'), allowed_paths)
    except UnicodeDecodeError:
        return False


def _normalize_rel_path(rel_path):
    parts = [p for p in rel_path.split('/') if p and p != '.']
    return '/'.join(parts)


def path_in_allowed(rel_path, allowed_paths):
    """Return True if repo-relative rel_path falls within any allowed_paths file or directory prefix."""
    if pc.IS_WINDOWS:
        rel_path = rel_path.replace('\\', '/')
        if rel_path.startswith('/') or ':' in rel_path or '..' in rel_path.split('/'):
            return False
        rel_path = rel_path.lower()
        allowed_paths = [rule.replace('\\', '/').lower() for rule in allowed_paths or ()]
    if not allowed_paths or '.' in allowed_paths:
        return True
    norm = _normalize_rel_path(rel_path)
    return any(norm == rule or norm.startswith(rule + '/') for rule in allowed_paths)


def _git_bytes(repo, args, timeout=30, env=None, *, limit=None, text_cap=None, blob_oid=None):
    if limit is None:
        limit = _review_limit.get()
    if limit is not None:
        command = [_git_binary(), *_read_config_args(repo, args), '-C', str(repo), *args]
        code, raw = _bounded_git_output(command, limit, timeout, env, text_cap, blob_oid)
        if code:
            raise ReviewEvidenceError('Git could not read mandatory review evidence')
        return raw
    result = subprocess.run([_git_binary(), *_read_config_args(repo, args), '-C', str(repo)] + list(args),
                            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                            env=env if env is not None else safe_git_env(), timeout=timeout)
    if result.returncode:
        raise BridgeError('git ' + args[0] + ' failed (exit ' + str(result.returncode) + ')')
    return result.stdout


def _hash_record(hasher, tag, payload):
    hasher.update(tag)
    hasher.update(b'\x00')
    hasher.update(str(len(payload)).encode('ascii'))
    hasher.update(b'\x00')
    hasher.update(payload)
    hasher.update(b'\x00')


def _hash_file(fd, size, used, limit, name, *hashers):
    """Hash the entire opened file, charging both its expected and observed size."""
    _check_limit(name, limit, used + size)
    written = 0
    while True:
        _check_review_control()
        chunk = os.read(fd, 65536)
        if not chunk:
            break
        written += len(chunk)
        _check_limit(name, limit, used + written)
        if written > size:
            raise BridgeError('file grew during digest computation')
        for hasher in hashers:
            hasher.update(chunk)
    if written != size:
        raise BridgeError('file shrank during digest computation')
    return used + written


def _hash_content(fd, size, used, limit, hasher, *extra_hashers):
    hasher.update(b'content\x00')
    total = _hash_file(fd, size, used, limit, 'DIGEST_BYTES', hasher, *extra_hashers)
    hasher.update(b'\x00len=' + str(size).encode('ascii') + b'\x00')
    return total


def _stream_git_into_hash(repo, args, tag, hasher, budget, timeout=30):
    """Stream raw bytes from a local git command into hasher under bounded memory and timeout."""
    limit = max_digest_bytes()
    proc, job = pc.spawn_isolated_popen(
        [_git_binary(), *_read_config_args(repo, args), '-C', str(repo)] + list(args),
        cwd=None, env=safe_git_env(), stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, bufsize=0)
    deadline = time.monotonic() + timeout
    total = 0
    errors = []

    def drain():
        nonlocal total
        try:
            hasher.update(tag)
            hasher.update(b'\x00')
            while True:
                chunk = proc.stdout.read(65536)
                if not chunk:
                    return
                total += len(chunk)
                budget[0] += len(chunk)
                _check_limit('DIGEST_BYTES', limit, budget[0])
                hasher.update(chunk)
        except BaseException as exc:
            errors.append(exc)

    reader = threading.Thread(target=drain, name='git-digest', daemon=True)
    try:
        reader.start()
        reader.join(timeout)
        if reader.is_alive():
            raise subprocess.TimeoutExpired(args, timeout)
        if errors:
            raise errors[0]
        rc = proc.wait(timeout=max(0, deadline - time.monotonic()))
        if rc != 0:
            raise BridgeError('git ' + args[0] + ' failed (exit ' + str(rc) + ')')
    except subprocess.TimeoutExpired as exc:
        raise BridgeError('git ' + args[0] + ' timed out during digest computation') from exc
    finally:
        # Close the Windows kill-on-close job or kill the POSIX group, including
        # descendants still holding stdout after the direct child has exited.
        try:
            if job is not None:
                pc.close_handle(job)
            elif not pc.IS_WINDOWS and (proc.returncode is None or reader.is_alive()):
                with contextlib.suppress(ProcessLookupError, PermissionError):
                    os.killpg(proc.pid, 9)
            if proc.poll() is None:
                with contextlib.suppress(OSError):
                    proc.kill()
                proc.wait(timeout=3)
        finally:
            if reader.is_alive():
                reader.join(3)
            proc.stdout.close()
    hasher.update(b'\x00len=')
    hasher.update(str(total).encode('ascii'))
    hasher.update(b'\x00')


def _assert_clean_index_flags(root, timeout=15):
    """Return ls-files -v output after rejecting --assume-unchanged and --skip-worktree."""
    out = _git_bytes(root, ['ls-files', '-v', '-z'], timeout=timeout)
    for entry in out.split(b'\x00'):
        if not entry:
            continue
        tag = entry[:1]
        if tag in (b'S', b's') or tag.islower():
            raise BridgeError(
                'repository index contains assume-unchanged or skip-worktree flags; '
                'cannot verify scope or candidate digest'
            )
    return out


def _index_paths(index_raw):
    for entry in index_raw.split(b'\0'):
        if entry:
            if len(entry) < 3 or entry[1:2] != b' ':
                raise BridgeError('invalid ls-files entry')
            yield entry[2:]


def _protected_tracked_paths(root, *, index_raw=None, refs=('HEAD',), base_sha=None, extra_tree_raws=()):
    """Normalize only lookup keys. Digests and reports still use the original Git bytes."""
    protected = set()

    def add(raw):
        path = os.fsdecode(raw)
        if pc.IS_WINDOWS:
            path = path.replace('\\', '/')
        while path:
            key = pc.normalize_path_key(path)
            if key in protected:
                break
            protected.add(key)
            path = path.rpartition('/')[0]

    def add_tree(raw):
        for entry in raw.split(b'\0'):
            if entry:
                rel = entry.partition(b'\t')[2]
                if not rel:
                    raise BridgeError('invalid ls-tree entry')
                add(rel)

    if index_raw is None:
        index_raw = _git_bytes(root, ['ls-files', '-v', '-z'], timeout=15)
    for rel in _index_paths(index_raw):
        add(rel)
    trees = dict.fromkeys(refs)
    if base_sha is not None and base_sha not in trees:
        if 'HEAD' not in trees or base_sha != git(root, 'rev-parse', '--verify', 'HEAD^{commit}'):
            trees[base_sha] = None
    for ref in trees:
        add_tree(_git_bytes(root, ['ls-tree', '-r', '-z', ref], timeout=15))
    for raw in extra_tree_raws:
        add_tree(raw)
    return protected


class _TrackedState:
    """Share one set of Git listings across directory checks, gitlinks and content reads."""
    def __init__(self, root, base_sha, *, head_sha=None, timeout=15):
        self.index = _assert_clean_index_flags(root, timeout=timeout)
        self.staged = _git_bytes(root, ['ls-files', '--stage', '-z'], timeout=timeout)
        if pc.IS_WINDOWS and base_sha != 'HEAD' and head_sha is None:
            head_sha = git(root, 'rev-parse', '--verify', 'HEAD^{commit}')
        self.base = _git_bytes(root, ['ls-tree', '-r', '-z', base_sha], timeout=timeout)
        self.head = (self.base if base_sha in ('HEAD', head_sha)
                     else _git_bytes(root, ['ls-tree', '-r', '-z', head_sha or 'HEAD'], timeout=timeout))

    def protected_paths(self, root):
        if not pc.IS_WINDOWS:
            return None
        trees = (self.head,) if self.head is self.base else (self.head, self.base)
        return _protected_tracked_paths(root, index_raw=self.index, refs=(), extra_tree_raws=trees)


def _check_digest_paths(root, timeout=15, *, base_sha='HEAD', head_sha=None):
    """Check Windows paths before Git diff can descend through a junction."""
    state = _TrackedState(root, base_sha, head_sha=head_sha, timeout=timeout)
    if pc.IS_WINDOWS:
        _check_worktree_dirs(Path(root), protected_paths=state.protected_paths(root), prune_ignored_dirs=True)
    return state


def _parse_tree_gitlinks(out):
    links = {}
    for entry in out.split(b'\x00'):
        if not entry or not entry.startswith(b'160000 '):
            continue
        tab = entry.find(b'\t')
        if tab < 0 or tab + 1 >= len(entry):
            continue
        meta = entry[:tab].split(b' ')
        if len(meta) >= 3:
            links[entry[tab + 1:]] = meta[2]
    return links


def _index_gitlinks(out):
    """Return {rel_bytes: sha_bytes} for all mode 160000 gitlinks in the index."""
    links = {}
    for entry in out.split(b'\x00'):
        if not entry or not entry.startswith(b'160000 '):
            continue
        tab = entry.find(b'\t')
        if tab < 0 or tab + 1 >= len(entry):
            continue
        meta = entry[:tab].split(b' ')
        if len(meta) >= 3 and meta[2] != b'0':
            raise BridgeError('unmerged gitlink/submodule conflict unsupported for candidate digest')
        if len(meta) >= 2:
            links[entry[tab + 1:]] = meta[1]
    return links


def _windows_index_modes(root, staged=None):
    """Git owns the executable bit on Windows. New files default to 100644."""
    modes = {}
    if staged is None:
        staged = _git_bytes(root, ['ls-files', '--stage', '-z'])
    for entry in staged.split(b'\0'):
        if not entry:
            continue
        meta, rel = entry.split(b'\t', 1)
        mode, _, stage = meta.split()
        if stage != b'0':
            raise BridgeError('unmerged index entry during content digest')
        modes[rel] = mode
    return modes


def _open_pinned_fd(parent, leaf):
    """Open once under PinnedDir, retaining its no-follow and parent identity checks."""
    parent._ensure_open()
    leaf = pc._component(leaf)
    if parent.fd is not None:
        # POSIX-backed pins also exercise the Windows Git path in portability tests.
        return os.open(leaf, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC, dir_fd=parent.fd)
    handle, _, _ = parent._open_child(leaf, _WIN_READ, False)
    # Transfer the verified handle to a binary descriptor without reopening by path.
    return pc._to_fd(handle, os.O_RDONLY)


class _WindowsDirCache:
    """Keep just the pinned directory chain shared by consecutive Git paths."""

    def __init__(self, root_path):
        self.root_path = Path(root_path)
        self.prefix = []

    def __enter__(self):
        try:
            self.root = pc.open_pinned_dir(self.root_path)
        except (OSError, ValueError) as exc:
            raise BridgeError('unsafe or inaccessible path during digest computation') from exc
        return self

    def _trim(self, length):
        while len(self.prefix) > length:
            self.prefix.pop()[1].close()

    def __exit__(self, *args):
        try:
            self._trim(0)
        finally:
            self.root.close()

    def _parent(self, parts, gitlink):
        common = 0
        for part, (name, _) in zip(parts, self.prefix):
            if part != name:
                break
            common += 1
        self._trim(common)
        parent = self.prefix[-1][1] if common else self.root
        for part in parts[common:]:
            try:
                st = parent.lstat(part)
            except FileNotFoundError:
                if gitlink:
                    raise
                return None
            if pc.is_reparse_point(Path(parent.final_path) / part):
                raise BridgeError('untracked path traverses symlink or junction')
            if stat.S_ISREG(st.st_mode):
                if gitlink:
                    raise BridgeError('unsafe gitlink parent directory')
                return None
            parent = parent.open_subdir(part)
            try:
                parent.lstat('.git')
            except FileNotFoundError:
                self.prefix.append((part, parent))
            except BaseException:
                parent.close()
                raise
            else:
                parent.close()
                raise BridgeError('nested git repository unsupported')
        return parent

    @contextlib.contextmanager
    def entry(self, parts, *, gitlink=False):
        try:
            parent = self._parent(parts[:-1], gitlink)
            if parent is None:
                yield 'missing', None, 0
                return
            leaf = parts[-1]
            try:
                st = parent.lstat(leaf)
            except FileNotFoundError:
                yield 'missing', None, 0
                return
            if pc.is_reparse_point(Path(parent.final_path) / leaf):
                raise BridgeError('symlink or junction unsupported during digest computation')
            if stat.S_ISDIR(st.st_mode):
                with parent.open_subdir(leaf) as sub:
                    if gitlink and sub.listdir():
                        raise BridgeError('populated gitlink/submodule entries unsupported for candidate digest')
                    try:
                        sub.lstat('.git')
                    except FileNotFoundError:
                        yield 'dir', None, 0
                        return
                    raise BridgeError('nested git repository unsupported')
            if gitlink or not stat.S_ISREG(st.st_mode):
                raise BridgeError('unsupported file type during digest computation')
            fd = _open_pinned_fd(parent, leaf)
            try:
                fst = os.fstat(fd)
                if not stat.S_ISREG(fst.st_mode) or fst.st_size != st.st_size:
                    raise BridgeError('file changed during digest computation')
                yield 'file', fd, fst.st_size
            finally:
                os.close(fd)
        except BridgeError:
            raise
        except (OSError, ValueError) as exc:
            raise BridgeError('unsafe or inaccessible path during digest computation') from exc


def _windows_dirs(root):
    return _WindowsDirCache(root) if pc.IS_WINDOWS else contextlib.nullcontext()


@contextlib.contextmanager
def _windows_entry(root, parts, *, gitlink=False):
    with _WindowsDirCache(root) as dirs, dirs.entry(parts, gitlink=gitlink) as entry:
        yield entry


def _ignored_directory_paths(root, paths):
    """Bound both input bytes and path count for each NUL-framed ignore query."""
    ignored = set()

    def check(data):
        result = subprocess.run([_git_binary(), *SAFE_GIT_CONFIG, '-C', str(root),
                                 'check-ignore', '--stdin', '-z'],
                                input=bytes(data), stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                env=safe_git_env(), timeout=10)
        if result.returncode not in (0, 1) or (result.stdout and not result.stdout.endswith(b'\0')):
            raise BridgeError('unable to verify ignored worktree directory')
        for raw in result.stdout.split(b'\0'):
            if raw:
                # An ignore result applies only to the spelling Git returned.
                ignored.add(raw.decode('utf-8').replace('\\', '/'))

    data = bytearray()
    count = 0
    for rel in paths:
        item = rel.encode('utf-8') + b'\0'
        if len(item) > 65536:
            raise BridgeError('unable to verify ignored worktree directory')
        if count == 500 or len(data) + len(item) > 65536:
            check(data)
            data.clear()
            count = 0
        data.extend(item)
        count += 1
    if data:
        check(data)
    return ignored


def _check_worktree_dirs(root, *, protected_paths=None, prune_ignored_dirs=False, cleanup=False):
    """Skip verified ignored junctions on Windows. Only digests may skip ordinary ignored directories."""
    if not pc.IS_WINDOWS:
        for cur_root, dirs, files in os.walk(str(root), followlinks=False):
            if Path(cur_root) == root:
                dirs[:] = [d for d in dirs if d != '.git']
            elif '.git' in dirs or '.git' in files:
                raise BridgeError('nested .git directory/file is unsupported')
        return

    def ignored(rel):
        check = subprocess.run([_git_binary(), *SAFE_GIT_CONFIG, '-C', str(root),
                                'check-ignore', '-q', '--', rel],
                               stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                               stderr=subprocess.DEVNULL, env=safe_git_env(), timeout=10)
        if check.returncode not in (0, 1):
            raise BridgeError('unable to verify ignored worktree directory')
        return check.returncode == 0

    if cleanup:
        entries = remaining = max_cleanup_entries()
        depth_limit = max_cleanup_depth()
        junction_limit = max_cleanup_junctions()
    junctions = []

    def walk(pin, prefix='', depth=0):
        nonlocal remaining
        try:
            names = pin.listdir(max_entries=remaining) if cleanup else pin.listdir()
        except OSError as exc:
            # Native enumeration stops before materializing an oversized list.
            if cleanup and str(exc) == 'cleanup entry limit exceeded':
                _check_limit('CLEANUP_ENTRIES', entries, entries + 1)
            raise
        children = []
        queries = []
        for name in names:
            if cleanup:
                remaining -= 1
                _check_limit('CLEANUP_ENTRIES', entries, entries - remaining)
                _check_limit('CLEANUP_DEPTH', depth_limit, depth + 1)
            path = Path(pin.final_path) / name
            reparse = pc.is_reparse_point(path)
            if name.lower() == '.git':
                if prefix:
                    raise BridgeError('nested .git directory/file is unsupported')
                if reparse:
                    raise BridgeError('reparse .git directory/file is unsupported')
                if cleanup and not stat.S_ISREG(pin.lstat(name).st_mode):
                    raise BridgeError('expected linked worktree .git file')
                continue
            if not reparse:
                info = pin.lstat(name)
                attrs = getattr(info, 'st_file_attributes', 0) or 0
                if stat.S_ISLNK(info.st_mode) or attrs & stat.FILE_ATTRIBUTE_REPARSE_POINT:
                    raise BridgeError('worktree entry changed to a symlink or junction')
                if not stat.S_ISDIR(info.st_mode):
                    continue
            rel = prefix + name
            key = pc.normalize_path_key(rel)
            can_prune = protected_paths is not None and key not in protected_paths
            if reparse:
                options = {'for_removal': True} if cleanup else {}
                if not (can_prune and pc.inspect_directory_junction(pin, name, **options)):
                    raise BridgeError('worktree contains unsupported symlink or junction')
            if cleanup:
                if reparse:
                    if not ignored(rel):
                        raise BridgeError('worktree contains unsupported symlink or junction')
                    _check_limit('CLEANUP_JUNCTIONS', junction_limit, len(junctions) + 1)
                    junctions.append(tuple(rel.split('/')))
                else:
                    with pin.open_subdir(name) as sub:
                        walk(sub, rel + '/', depth + 1)
                continue
            query = can_prune and (reparse or prune_ignored_dirs)
            if query:
                queries.append(rel)
            children.append((name, rel, reparse, query))

        ignored_paths = _ignored_directory_paths(root, queries) if queries else set()
        for name, rel, reparse, query in children:
            if reparse:
                if rel not in ignored_paths:
                    raise BridgeError('worktree contains unsupported symlink or junction')
                continue
            if query and rel in ignored_paths:
                if pc.is_reparse_point(Path(pin.final_path) / name):
                    raise BridgeError('ignored directory changed to a symlink or junction')
                continue
            with pin.open_subdir(name) as sub:
                walk(sub, rel + '/', depth + 1)

    try:
        with pc.open_pinned_dir(root) as pin:
            walk(pin)
        return junctions
    except BridgeError:
        raise
    except (OSError, ValueError, RecursionError, subprocess.TimeoutExpired) as exc:
        raise BridgeError('unsafe or inaccessible worktree directory') from exc


def _assert_no_unsupported_gitlinks(root, base_sha, state, changed_names=None, timeout=15):
    """Fail closed on any added, removed, SHA-changed, dirty, or populated mode 160000 gitlink."""
    idx_links = _index_gitlinks(state.staged)
    base_links = _parse_tree_gitlinks(state.base)
    head_links = base_links if state.head is state.base else _parse_tree_gitlinks(state.head)
    if idx_links != base_links or head_links != base_links:
        raise BridgeError('added, removed, or modified gitlink/submodule entries (mode 160000) are unsupported for candidate digest')
    if not idx_links:
        return
    if changed_names is None:
        changed = set()
        for cmd in (
            ['diff', '--ignore-submodules=none', '--no-ext-diff', '--no-textconv', '--no-renames', '--name-only', '-z', base_sha, '--'],
            ['diff', '--cached', '--ignore-submodules=none', '--no-ext-diff', '--no-textconv', '--no-renames', '--name-only', '-z', base_sha, '--'],
        ):
            for entry in _git_bytes(root, cmd, timeout=timeout).split(b'\x00'):
                if entry:
                    changed.add(entry)
    else:
        changed = changed_names
    root_path = Path(root)
    for rel_bytes in sorted(idx_links):
        if rel_bytes in changed:
            raise BridgeError('modified or dirty gitlink/submodule entries (mode 160000) are unsupported for candidate digest')
        rel_str = os.fsdecode(rel_bytes)
        parts = [p for p in rel_str.split('/') if p]
        if not parts or rel_str.startswith('/') or any(p == '..' for p in parts):
            raise BridgeError('unsafe gitlink path in repository index')
        if pc.IS_WINDOWS:
            with _windows_entry(root_path, parts, gitlink=True):
                pass
            continue
        dir_flags = os.O_RDONLY | getattr(os, 'O_DIRECTORY', 0) | os.O_NOFOLLOW
        dfd = _open_untracked_parent_dir(root_path, parts[:-1])
        try:
            leaf = parts[-1]
            try:
                sub_fd = os.open(leaf, dir_flags, dir_fd=dfd)
            except FileNotFoundError:
                continue
            except OSError:
                raise BridgeError('gitlink/submodule path is symlinked or inaccessible')
            try:
                if os.listdir(sub_fd):
                    raise BridgeError('populated gitlink/submodule entries (mode 160000) are unsupported for candidate digest')
            finally:
                os.close(sub_fd)
        finally:
            os.close(dfd)


def _untracked_paths(root, timeout=15):
    raw = _git_bytes(root, ['ls-files', '--others', '--exclude-standard', '-z'], timeout=timeout)
    return sorted(p for p in raw.split(b'\0') if p)


class _WorktreeObservation:
    """Lazy, validated listings and raw fingerprints for one root and base."""
    def __init__(self, root, base_sha):
        self.root = root
        self.key = pc.normalize_path_key(root)
        self.base_sha = base_sha
        self._base_live_entries = {}

    @functools.cached_property
    def head_sha(self):
        return git(self.root, 'rev-parse', '--verify', 'HEAD^{commit}')

    @functools.cached_property
    def state(self):
        state = _check_digest_paths(self.root, base_sha=self.base_sha, head_sha=self.head_sha)
        _assert_no_unsupported_gitlinks(self.root, self.base_sha, state)
        return state

    @functools.cached_property
    def index_modes(self):
        return _windows_index_modes(self.root, self.state.staged) if pc.IS_WINDOWS else None

    @functools.cached_property
    def untracked(self):
        return _untracked_paths(self.root)

    @functools.cached_property
    def base_raw_drifts(self):
        entries = {}
        drifts = _base_tree_raw_drifts(self.root, self.base_sha, self.state.base,
                                       index_modes=self.index_modes, live_entries=entries)
        self._base_live_entries = entries
        return drifts

    @functools.cached_property
    def raw_manifest(self):
        # Windows already walked the protected paths when validating state.
        if not pc.IS_WINDOWS:
            _check_worktree_dirs(Path(self.root), prune_ignored_dirs=True)
        return _scan_raw_manifest(self.root, self.index_modes, set(_index_paths(self.state.index)),
                                  self.untracked, self._base_live_entries)


_observation = contextvars.ContextVar('worktree_observation', default=None)


def _matching_observation(root, base_sha=None):
    current = _observation.get()
    if current is not None and current.key == pc.normalize_path_key(root):
        # Base-independent readers (live delta and manifest) inherit the active base.
        if base_sha is None or current.base_sha == base_sha:
            return current
    return None


@contextlib.contextmanager
def observe_worktree(path, base_sha):
    # Git listings from a subdirectory omit siblings. Observations always
    # describe the whole worktree, including for a scoped review caller.
    if not os.path.lexists(Path(path) / '.git'):
        path = _git_root(path)
    with scoped_git_config(path):
        current = _WorktreeObservation(path, base_sha)
        token = _observation.set(current)
        try:
            yield current
        finally:
            _observation.reset(token)


def _changed_files_at_root(root, base_sha, timeout=15):
    """Return sorted repo-relative paths covering committed, staged, unstaged, deleted, and untracked changes."""
    with scoped_git_config(root):
        return _changed_paths(root, base_sha, timeout)


def _changed_paths(root, base_sha, timeout):
    obs = _matching_observation(root, base_sha)
    state = obs.state if obs else _check_digest_paths(root, base_sha=base_sha, timeout=timeout)
    names = set()
    diff_cmds = (
        ['-c', _FILE_MODE, '-c', 'core.autocrlf=false', '-c', 'core.safecrlf=false', 'diff', '--ignore-submodules=none', '--no-ext-diff', '--no-textconv', '--no-renames', '--name-only', '-z', base_sha, '--'],
        ['-c', _FILE_MODE, '-c', 'core.autocrlf=false', '-c', 'core.safecrlf=false', 'diff', '--cached', '--ignore-submodules=none', '--no-ext-diff', '--no-textconv', '--no-renames', '--name-only', '-z', base_sha, '--'],
        ['-c', _FILE_MODE, 'diff-tree', '-r', '--no-commit-id', '--ignore-submodules=none', '--no-renames', '--name-only', '-z', base_sha, 'HEAD', '--'],
    )
    for cmd in diff_cmds:
        out = _git_bytes(root, cmd, timeout=timeout)
        for entry in out.split(b'\x00'):
            if entry:
                names.add(entry)
    if obs:
        names.update(obs.base_raw_drifts)
        names.update(obs.untracked)
    else:
        _assert_no_unsupported_gitlinks(root, base_sha, state, changed_names=names, timeout=timeout)
        modes = _windows_index_modes(root, state.staged) if pc.IS_WINDOWS else None
        names.update(_base_tree_raw_drifts(root, base_sha, base_raw=state.base, index_modes=modes))
        names.update(_untracked_paths(root, timeout))
    return sorted(names)


def _git_root(cwd):
    if pc.IS_WINDOWS:
        _reject_symlink_components(cwd)
    return git(cwd, 'rev-parse', '--show-toplevel')


@contextlib.contextmanager
def _scoped_git_root(cwd):
    if pc.IS_WINDOWS:
        _reject_symlink_components(cwd)
    with scoped_git_config(cwd):
        root = git(cwd, 'rev-parse', '--show-toplevel')
        with scoped_git_config(root):
            yield root


def _changed_files_bytes(cwd, base_sha, timeout=15):
    with _scoped_git_root(cwd) as root:
        return _changed_files_at_root(root, base_sha, timeout=timeout)


def changed_files(cwd, base_sha, timeout=15):
    return [encode_path_json(p) for p in _changed_files_bytes(cwd, base_sha, timeout)]


def ignored_new_entries(cwd, timeout=15):
    """Return all ignored new entries, collapsing ignored directories."""
    raw = _git_bytes(cwd, ['ls-files', '--others', '--ignored', '--exclude-standard',
                           '--directory', '-z'], timeout=timeout)
    return [encode_path_json(entry) for entry in sorted({p for p in raw.split(b'\x00') if p})]


def _open_untracked_parent_dir(root_path, dir_parts, allow_missing=False):
    """Walk without following symlinks; optionally return None for missing/regular-file parents."""
    dir_flags = os.O_RDONLY | getattr(os, 'O_DIRECTORY', 0) | os.O_NOFOLLOW
    try:
        dfd = os.open(str(root_path), dir_flags)
    except OSError:
        raise BridgeError('repository root is symlinked or inaccessible during digest computation')
    try:
        for part in dir_parts:
            try:
                nxt = os.open(part, dir_flags, dir_fd=dfd)
            except OSError:
                if allow_missing:
                    try:
                        st = os.lstat(part, dir_fd=dfd)
                    except FileNotFoundError:
                        os.close(dfd)
                        return None
                    except OSError:
                        raise BridgeError('unsafe parent directory during digest computation')
                    if stat.S_ISREG(st.st_mode):
                        os.close(dfd)
                        return None
                raise BridgeError('untracked path traverses symlink or unsafe parent directory')
            os.close(dfd)
            dfd = nxt
            try:
                os.lstat(b'.git', dir_fd=dfd)
            except FileNotFoundError:
                pass
            else:
                raise BridgeError('nested git repository unsupported')
        return dfd
    except Exception:
        os.close(dfd)
        raise


def _hash_untracked_entry(root_path, rel_bytes, hasher, budget, limit=None, *, dirs=None):
    if limit is None:
        limit = max_digest_bytes()
    rel_str = os.fsdecode(rel_bytes)
    if rel_str.startswith('/') or '\x00' in rel_str:
        raise BridgeError('invalid untracked path returned by git')
    if rel_str.endswith('/'):
        raise BridgeError('untracked nested git repository or directory unsupported for candidate digest')
    parts = [p for p in rel_str.split('/') if p]
    if not parts or any(p == '..' for p in parts):
        raise BridgeError('unsafe untracked path traversal')
    if pc.IS_WINDOWS:
        entry = dirs.entry(parts) if dirs is not None else _windows_entry(root_path, parts)
        with entry as (kind, fd, size):
            if kind != 'file':
                raise BridgeError('untracked directory or missing file during digest computation')
            _hash_record(hasher, b'untracked-file', rel_bytes)
            _hash_record(hasher, b'mode', b'0o644')
            budget[0] = _hash_content(fd, size, budget[0], limit, hasher)
        return
    dfd = _open_untracked_parent_dir(root_path, parts[:-1])
    try:
        leaf = parts[-1]
        st = os.lstat(leaf, dir_fd=dfd)
        if stat.S_ISDIR(st.st_mode):
            raise BridgeError('untracked nested git repository or directory unsupported for candidate digest')
        if stat.S_ISLNK(st.st_mode):
            _hash_record(hasher, b'untracked-symlink', rel_bytes)
            _hash_record(hasher, b'target', os.fsencode(os.readlink(leaf, dir_fd=dfd)))
            return
        if stat.S_ISREG(st.st_mode):
            flags = os.O_RDONLY | os.O_NOFOLLOW | getattr(os, 'O_NONBLOCK', 0)
            try:
                fd = os.open(leaf, flags, dir_fd=dfd)
            except OSError:
                raise BridgeError('untracked file changed or became symlink during digest computation')
            try:
                fst = os.fstat(fd)
                if stat.S_ISDIR(fst.st_mode):
                    raise BridgeError('untracked nested git repository or directory unsupported for candidate digest')
                if not stat.S_ISREG(fst.st_mode):
                    _hash_record(hasher, b'untracked-special', rel_bytes + b':' + oct(fst.st_mode).encode('ascii'))
                    return
                _hash_record(hasher, b'untracked-file', rel_bytes)
                _hash_record(hasher, b'mode', oct(fst.st_mode & 0o777).encode('ascii'))
                budget[0] = _hash_content(fd, fst.st_size, budget[0], limit, hasher)
            finally:
                os.close(fd)
            return
        _hash_record(hasher, b'untracked-special', rel_bytes + b':' + oct(st.st_mode).encode('ascii'))
    finally:
        os.close(dfd)


@contextlib.contextmanager
def _untracked_regular(root, rel):
    parts = os.fsdecode(rel).split('/')
    if any(p in ('', '.', '..') for p in parts):
        raise BridgeError('unsafe untracked file')
    if pc.IS_WINDOWS:
        with _windows_entry(root, parts) as (kind, fd, size):
            if kind != 'file':
                raise BridgeError('expected regular file')
            yield fd, size
        return
    parent = _open_untracked_parent_dir(root, parts[:-1])
    try:
        if not stat.S_ISREG(os.lstat(parts[-1], dir_fd=parent).st_mode):
            raise BridgeError('expected regular file')
        fd = os.open(parts[-1], os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=parent)
        try:
            st = os.fstat(fd)
            if not stat.S_ISREG(st.st_mode):
                raise BridgeError('expected regular file')
            yield fd, st.st_size
        finally:
            os.close(fd)
    finally:
        os.close(parent)


def _numstat_count(row):
    added, deleted, _ = row.split(b'\t', 2)
    if not added.isdigit() or not deleted.isdigit():
        raise ValueError('binary or invalid numstat')
    return int(added) + int(deleted)


def delta_lines_changed(wt_path, base_or_snap_ref):
    """Count the live delta without staging files or writing Git objects."""
    try:
        root = _git_root(wt_path)
        base = git(root, 'rev-parse', '--verify', '--end-of-options', base_or_snap_ref + '^{commit}')
        state = _check_digest_paths(root, base_sha=base)
        options = ['--no-ext-diff', '--no-renames', '--no-textconv', '--numstat', '-z']
        raw = _git_bytes(root, ['diff', *options, base, '--'])
        changes = {row.split(b'\t', 2)[2]: _numstat_count(row) for row in raw.split(b'\0') if row}
        untracked = _git_bytes(root, ['ls-files', '--others', '--exclude-standard', '-z'])
        remaining = max_digest_bytes()
        prior_blobs = None
        for rel in untracked.split(b'\0'):
            if not rel:
                continue
            with _untracked_regular(root, rel) as (fd, size):
                remaining -= size
                if remaining < 0:
                    return None, True
                fingerprint = hashlib.sha1(b'blob %d\0' % size) if rel in changes else None
                lines = read = 0
                last = b''
                while True:
                    chunk = os.read(fd, 65536)
                    if not chunk:
                        break
                    read += len(chunk)
                    if read > size or b'\0' in chunk:
                        return None, True
                    if fingerprint is not None:
                        fingerprint.update(chunk)
                    lines += chunk.count(b'\n')
                    last = chunk[-1:]
                if read != size:
                    return None, True
                if rel not in changes:
                    changes[rel] = lines + int(last not in (b'', b'\n'))
                    continue
                # A snapshot can already contain this untracked file. Replace the
                # apparent deletion with its actual diff against the snapshot blob.
                if prior_blobs is None:
                    prior_blobs = {}
                    for entry in state.base.split(b'\0'):
                        if entry:
                            info, name = entry.split(b'\t', 1)
                            prior_blobs[name] = info.split()[2].decode('ascii')
                blob = prior_blobs[rel]
                if fingerprint.hexdigest() == blob:
                    changes[rel] = 0
                    continue
                remaining -= int(git(root, 'cat-file', '-s', blob))
                if remaining < 0:
                    return None, True
                previous = _git_bytes(root, ['cat-file', 'blob', blob])
                comparison = subprocess.run(
                    [_git_binary(), *git_config_args(root), '-C', root, 'diff', '--no-index',
                     *options, '--', '-', './' + os.fsdecode(rel)], input=previous, env=safe_git_env(),
                    stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=30)
                if comparison.returncode not in (0, 1):
                    return None, True
                changes[rel] = _numstat_count(comparison.stdout) if comparison.returncode else 0
        return sum(changes.values()), False
    except (BridgeError, OSError, ValueError, TypeError, LookupError, subprocess.SubprocessError):
        return None, True


def _checkout_sidecar_path(mp):
    return mp.with_suffix('.checkout')


def _unlink_checkout_sidecar(mp):
    sp = _checkout_sidecar_path(mp)
    try:
        if os.path.lexists(sp):
            sp.unlink()
    except OSError:
        pass


def _write_checkout_sidecar(mp, base_sha, digests):
    sp = _checkout_sidecar_path(mp)
    if not digests:
        _unlink_checkout_sidecar(mp)
        return
    encoded = json.dumps({'base_sha': base_sha, 'digests': digests}).encode('utf-8')
    _check_limit('CHECKOUT_SIDECAR_BYTES', max_checkout_sidecar_bytes(), len(encoded))
    pc.atomic_write_bytes(sp, encoded)


def _load_checkout_raw_digests(root, base_sha):
    """Read-only lookup of clean checkout raw fingerprints from an owned sidecar/manifest (zero writes)."""
    try:
        mp = manifest_path(_resolved(root), create=False)
        if mp is None or not mp.exists() or pc.is_reparse_point(mp):
            return {}
        sp = _checkout_sidecar_path(mp)
        if sp.exists() and not pc.is_reparse_point(sp):
            obj = _read_json(sp, max_checkout_sidecar_bytes(), owned=True, limit_name='CHECKOUT_SIDECAR_BYTES')
            if isinstance(obj, dict) and obj.get('base_sha') == base_sha and isinstance(obj.get('digests'), dict):
                return obj['digests']
        rec = _read_json(mp, MAX_STATE_BYTES, owned=True)
        if not isinstance(rec, dict) or rec.get('base_sha') != base_sha:
            return {}
        raw = rec.get('checkout_raw_digests')
        return raw if isinstance(raw, dict) else {}
    except BridgeError:
        raise
    except Exception:
        return {}


@contextlib.contextmanager
def _digest_entry(root, rel, dirs, modes, *, allow_missing, check_directory=True):
    """Yield kind, descriptor or symlink target, size and Git mode under no-follow pins."""
    parts = os.fsdecode(rel).split('/')
    if any(p in ('', '.', '..') for p in parts):
        raise BridgeError('unsafe path returned by git during content digest')
    if dirs is not None:
        with dirs.entry(parts) as (kind, fd, size):
            yield kind, fd, size, modes.get(rel, b'100644')
        return
    dfd = _open_untracked_parent_dir(root, parts[:-1], allow_missing=allow_missing)
    if dfd is None:
        yield 'missing', None, 0, None
        return
    try:
        leaf = parts[-1]
        try:
            st = os.lstat(leaf, dir_fd=dfd)
        except (FileNotFoundError, NotADirectoryError):
            yield 'missing', None, 0, None
            return
        if stat.S_ISDIR(st.st_mode):
            if check_directory:
                flags = os.O_RDONLY | getattr(os, 'O_DIRECTORY', 0) | os.O_NOFOLLOW
                sub_fd = os.open(leaf, flags, dir_fd=dfd)
                try:
                    try:
                        os.lstat(b'.git', dir_fd=sub_fd)
                    except FileNotFoundError:
                        pass
                    else:
                        raise BridgeError('nested git repository unsupported')
                finally:
                    os.close(sub_fd)
            yield 'dir', None, 0, None
        elif stat.S_ISLNK(st.st_mode):
            target = os.fsencode(os.readlink(leaf, dir_fd=dfd))
            yield 'symlink', target, len(target), b'120000'
        elif stat.S_ISREG(st.st_mode):
            fd = os.open(leaf, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=dfd)
            try:
                fst = os.fstat(fd)
                if stat.S_ISREG(fst.st_mode):
                    mode = b'100755' if fst.st_mode & 0o100 else b'100644'
                    yield 'file', fd, fst.st_size, mode
                else:
                    yield 'special:' + oct(fst.st_mode), None, 0, None
            finally:
                os.close(fd)
        else:
            yield 'special:' + oct(st.st_mode), None, 0, None
    except OSError as exc:
        raise BridgeError('path changed or inaccessible during content digest') from exc
    finally:
        os.close(dfd)


def _raw_file_fingerprint(mode, digest):
    return ('1:' if mode == b'100755' else '0:') + digest.hexdigest()


def _raw_nonfile_value(kind, data):
    return 'symlink:' + hashlib.sha256(data).hexdigest() if kind == 'symlink' else kind


def _base_tree_raw_drifts(root, base_sha, base_raw=None, *, baseline_digests=None, capture_digests=False,
                          index_modes=None, live_entries=None):
    """Compare base blobs to checkout bytes, optionally saving fingerprints for a later manifest."""
    if base_raw is None:
        base_raw = _git_bytes(root, ['ls-tree', '-r', '-z', base_sha], timeout=15)
    if capture_digests:
        baseline_digests = {}
    elif baseline_digests is None:
        baseline_digests = _load_checkout_raw_digests(root, base_sha)
    if pc.IS_WINDOWS and index_modes is None:
        index_modes = _windows_index_modes(root)
    byte_limit = max_raw_manifest_bytes()
    file_limit = max_raw_manifest_files()
    base_items = []
    for entry in base_raw.split(b'\0'):
        meta, sep, rel = entry.partition(b'\t')
        fields = meta.split()
        if not sep or len(fields) < 3 or fields[0] == b'160000' or fields[1] != b'blob':
            continue
        base_items.append((fields[0], fields[2], rel))
        _check_limit('RAW_MANIFEST_FILES', file_limit, len(base_items))
    base_bytes = 0
    drifts = set()
    captured = {}
    with _windows_dirs(root) as dirs:
        for base_mode, base_oid, rel in base_items:
            with _digest_entry(root, rel, dirs, index_modes, allow_missing=True) as (kind, data, size, mode):
                if kind == 'file':
                    key = encode_path_json(rel) if capture_digests or baseline_digests else None
                    blob = hashlib.sha1(b'blob %d\0' % size)
                    need_fp = live_entries is not None or capture_digests or key in baseline_digests
                    fp = hashlib.sha256() if need_fp else None
                    hashers = (blob, fp) if need_fp else (blob,)
                    base_bytes = _hash_file(data, size, base_bytes, byte_limit, 'RAW_MANIFEST_BYTES', *hashers)
                    if need_fp:
                        fingerprint = _raw_file_fingerprint(mode, fp)
                    if live_entries is not None:
                        live_entries[rel] = ('file:' + fingerprint, size)
                    # Prefer the recorded clean checkout for Git-filtered bytes.
                    if key in baseline_digests:
                        if baseline_digests[key] != fingerprint:
                            drifts.add(rel)
                    elif mode != base_mode or blob.hexdigest().encode('ascii') != base_oid:
                        if capture_digests:
                            captured[key] = fingerprint
                        else:
                            drifts.add(rel)
                    continue
                if live_entries is not None:
                    live_entries[rel] = (_raw_nonfile_value(kind, data), size)
                if kind == 'symlink' and base_mode == b'120000':
                    base_bytes += size
                    _check_limit('RAW_MANIFEST_BYTES', byte_limit, base_bytes)
                    if hashlib.sha1(b'blob %d\0' % size + data).hexdigest().encode('ascii') == base_oid:
                        continue
                drifts.add(rel)
    return captured if capture_digests else drifts


def _scan_raw_manifest(root, modes, tracked, untracked, base_entries):
    """Charge only live paths, including bytes already hashed during the base scan."""
    live = tracked.union(untracked)
    _check_limit('RAW_MANIFEST_FILES', max_raw_manifest_files(), len(live))
    byte_limit = max_raw_manifest_bytes()
    live_bytes = 0
    manifest = {}
    with _windows_dirs(root) as dirs:
        for rel in sorted(live):
            if rel in base_entries:
                value, size = base_entries[rel]
                # A staged deletion can reappear as untracked. A missing POSIX
                # parent was allowed for the base, but must fail for that path.
                if dirs is None and rel not in tracked and value == 'missing' and b'/' in rel:
                    os.close(_open_untracked_parent_dir(root, os.fsdecode(rel).split('/')[:-1]))
                live_bytes += size
                _check_limit('RAW_MANIFEST_BYTES', byte_limit, live_bytes)
                manifest[rel] = value
                continue
            with _digest_entry(root, rel, dirs, modes, allow_missing=rel in tracked) as (kind, data, size, mode):
                if kind == 'file':
                    fp = hashlib.sha256()
                    live_bytes = _hash_file(data, size, live_bytes, byte_limit, 'RAW_MANIFEST_BYTES', fp)
                    manifest[rel] = 'file:' + _raw_file_fingerprint(mode, fp)
                else:
                    live_bytes += size
                    _check_limit('RAW_MANIFEST_BYTES', byte_limit, live_bytes)
                    manifest[rel] = _raw_nonfile_value(kind, data)
    return manifest


def record_checkout_baseline(worktree_path, base_sha):
    """Persist clean-checkout raw fingerprints (e.g. eol=crlf files) into the owned .checkout sidecar right after reset."""
    path = _resolved(worktree_path)
    mp = manifest_path(path, create=False)
    if mp is None or not mp.exists() or pc.is_reparse_point(mp):
        return
    rec = _read_json(mp, MAX_STATE_BYTES, owned=True)
    if not isinstance(rec, dict) or rec.get('base_sha') != base_sha:
        return
    captured = _base_tree_raw_drifts(path, base_sha, capture_digests=True)
    _write_checkout_sidecar(mp, base_sha, captured)


def _compute_content_digest(root, base_sha, *, state=None, untracked=None):
    """Internal raw-byte content digest relative to base_sha, immune to Git text/stat normalization."""
    with scoped_git_config(root):
        return _content_at_root(root, base_sha, state, untracked)


def _content_at_root(root, base_sha, state, untracked):
    obs = _matching_observation(root, base_sha)
    if obs:
        state = obs.state
    elif state is None:
        state = _check_digest_paths(root, base_sha=base_sha)
        _assert_no_unsupported_gitlinks(root, base_sha, state)
    h = hashlib.sha256(b'ai-bridge-content-v1\x00')
    _hash_record(h, b'base', base_sha.encode('ascii'))
    raw = _git_bytes(root, ['-c', _FILE_MODE, '-c', 'core.autocrlf=false', '-c', 'core.safecrlf=false',
                            'diff', '--name-only', '-z',
                            '--ignore-submodules=none', '--no-ext-diff', '--no-textconv',
                            '--no-renames', base_sha, '--'], timeout=15)
    diff_paths = {entry for entry in raw.split(b'\x00') if entry}
    if obs:
        modes = obs.index_modes
        diff_paths.update(obs.base_raw_drifts)
        new_paths = set(obs.untracked)
    else:
        modes = _windows_index_modes(root, state.staged) if pc.IS_WINDOWS else None
        diff_paths.update(_base_tree_raw_drifts(root, base_sha, base_raw=state.base, index_modes=modes))
        new_paths = set(_untracked_paths(root) if untracked is None else untracked)
    limit = max_digest_bytes()
    budget = 0
    with _windows_dirs(root) as dirs:
        for rel in sorted(diff_paths | new_paths):
            _hash_record(h, b'path', rel)
            expected = obs._base_live_entries.get(rel) if obs else None
            with _digest_entry(root, rel, dirs, modes, allow_missing=rel in diff_paths) as (kind, data, size, mode):
                if kind in ('missing', 'dir'):
                    if rel not in diff_paths:
                        raise BridgeError('new directory or missing file during content digest')
                    observed = (kind, 0)
                    _hash_record(h, b'kind', b'deleted')
                elif kind == 'file':
                    _hash_record(h, b'kind', b'file')
                    _hash_record(h, b'executable', b'1' if mode == b'100755' else b'0')
                    if expected is not None:
                        fp = hashlib.sha256()
                        budget = _hash_content(data, size, budget, limit, h, fp)
                        observed = ('file:' + _raw_file_fingerprint(mode, fp), size)
                    else:
                        budget = _hash_content(data, size, budget, limit, h)
                        observed = None
                elif kind == 'symlink':
                    budget += size
                    _check_limit('DIGEST_BYTES', limit, budget)
                    observed = (_raw_nonfile_value(kind, data), size)
                    _hash_record(h, b'kind', b'symlink')
                    _hash_record(h, b'target', data)
                else:
                    raise BridgeError('special file unsupported for content digest')
            if expected is not None and observed != expected:
                raise BridgeError('worktree mutated during observation')
    return 'sha256:' + h.hexdigest()


def content_digest(cwd, base_sha):
    """Fingerprint final changed content relative to base, independent of HEAD/index state."""
    with _scoped_git_root(cwd) as root:
        return _compute_content_digest(root, base_sha)


_ORIG_CONTENT_DIGEST = content_digest


def candidate_digest(cwd, target='base', ref=None):
    """Compute a deterministic SHA-256 fingerprint covering the full candidate surface."""
    with _scoped_git_root(cwd) as root:
        return _candidate_at_root(root, target, ref)


def _candidate_at_root(root, target, ref):
    h = hashlib.sha256(b'ai-bridge-candidate-v1\x00')
    budget = [0]
    if target == 'commit':
        if not ref:
            raise BridgeError('commit target requires ref')
        commit_sha = git(root, 'rev-parse', '--verify', '--end-of-options', ref + '^{commit}')
        _hash_record(h, b'mode', b'commit')
        _hash_record(h, b'commit', commit_sha.encode('ascii'))
        _stream_git_into_hash(root, ['show', '--binary', '--no-ext-diff', '--no-textconv',
                                     '--format=raw', commit_sha, '--'], b'show', h, budget)
        return {
            'candidate_digest': 'sha256:' + h.hexdigest(),
            'candidate_scope': 'commit',
            'candidate_commit_sha': commit_sha,
        }
    if target not in ('base', 'uncommitted'):
        raise BridgeError('invalid candidate digest target')
    if target == 'uncommitted':
        base_sha = git(root, 'rev-parse', '--verify', 'HEAD^{commit}')
    else:
        base_sha = git(root, 'rev-parse', '--verify', '--end-of-options', ref + '^{commit}')
        current = _matching_observation(root, base_sha)
        if current:
            return _worktree_candidate(root, target, current, h, budget)
    with observe_worktree(root, base_sha) as obs:
        if target == 'uncommitted':
            obs.head_sha = base_sha
        return _worktree_candidate(root, target, obs, h, budget)


def _worktree_candidate(root, target, obs, h, budget):
    base_sha, head_sha, state = obs.base_sha, obs.head_sha, obs.state
    _hash_record(h, b'mode', b'worktree')
    _hash_record(h, b'base', base_sha.encode('ascii'))
    _hash_record(h, b'head', head_sha.encode('ascii'))
    _stream_git_into_hash(root, ['-c', _FILE_MODE, '-c', 'core.autocrlf=false', '-c', 'core.safecrlf=false',
                                 'diff', '--ignore-submodules=none', '--binary', '--no-ext-diff', '--no-textconv',
                                 '--no-renames', base_sha, '--'], b'diff-wt', h, budget)
    _stream_git_into_hash(root, ['-c', _FILE_MODE, '-c', 'core.autocrlf=false', '-c', 'core.safecrlf=false',
                                 'diff', '--cached', '--ignore-submodules=none', '--binary', '--no-ext-diff', '--no-textconv',
                                 '--no-renames', base_sha, '--'], b'diff-idx', h, budget)
    untracked = obs.untracked
    root_path = Path(root)
    limit = max_digest_bytes()
    with _windows_dirs(root) as dirs:
        for rel_bytes in untracked:
            _hash_untracked_entry(root_path, rel_bytes, h, budget, limit, dirs=dirs)
    raw_c = _compute_content_digest(root, base_sha, state=state, untracked=untracked)
    _hash_record(h, b'raw-content', raw_c.encode('ascii'))
    c_digest = raw_c if content_digest is _ORIG_CONTENT_DIGEST else content_digest(root, base_sha)
    return {
        'candidate_digest': 'sha256:' + h.hexdigest(),
        'candidate_scope': target,
        'candidate_base_sha': base_sha,
        'candidate_head_sha': head_sha,
        'content_digest': c_digest,
    }


def validate_snapshot_ref(value):
    if (not isinstance(value, str) or not SNAPSHOT_REF_RE.fullmatch(value)
            or '..' in value or value[len(SNAPSHOT_REF_PREFIX):].startswith('-')):
        raise BridgeError('invalid snapshot ref')
    return value


def _assert_not_symbolic_ref(repo_root, ref):
    # symbolic-ref also detects dangling symrefs omitted by for-each-ref.
    proc = subprocess.run([_git_binary(), *_read_config_args(repo_root, ('symbolic-ref', '--quiet', ref)),
                           '-C', str(repo_root), 'symbolic-ref', '--quiet', ref], env=safe_git_env(),
                          stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=30)
    if proc.returncode == 0:
        raise BridgeError('symbolic snapshot ref is forbidden')
    if proc.returncode != 1:
        raise BridgeError('unable to verify snapshot ref type')


def _expected_snapshot_key(record):
    wt = record.get('worktree_path')
    if not isinstance(wt, str) or not wt:
        raise BridgeError('invalid worktree_path for snapshot key')
    name = Path(wt).name
    run_id = record.get('run_id')
    if run_id is not None and not isinstance(run_id, str):
        raise BridgeError('invalid run_id for snapshot key')
    if name.startswith('ai-bridge-') and len(name) > len('ai-bridge-'):
        derived = name[len('ai-bridge-'):]
        if run_id and run_id != derived:
            raise BridgeError('manifest run_id does not match worktree identity')
        raw = derived
    else:
        raw = run_id or ''
    key = re.sub(r'[^A-Za-z0-9._-]', '_', raw).replace('..', '_').lstrip('-')
    return key or hashlib.sha256(wt.encode()).hexdigest()[:16]


def _snapshot_key(record):
    expected = _expected_snapshot_key(record)
    if 'snapshot_key' in record:
        stored = record['snapshot_key']
        if not isinstance(stored, str) or stored != expected:
            raise BridgeError('snapshot_key does not match candidate identity')
    return expected


def _scope_id(allowed):
    try:
        raw = json.dumps(allowed, ensure_ascii=False, separators=(',', ':')).encode('utf-8')
    except UnicodeEncodeError as exc:
        raise BridgeError('allowed_paths must contain valid UTF-8 strings') from exc
    return hashlib.sha256(raw).hexdigest()[:16]


def validate_snapshot_metadata(record):
    """Validate snapshot ownership, contiguous chronological refs, OIDs, HEADs, canonical scope IDs, and resume_count."""
    refs = record.get('snapshot_refs', [])
    oids = record.get('snapshot_oids', {})
    heads = record.get('snapshot_heads', {})
    pre_digests = record.get('snapshot_pre_digests', {})
    scopes_raw = record.get('snapshot_scopes', {})
    table_raw = record.get('scope_table', {})
    if (not isinstance(refs, list) or not isinstance(oids, dict)
            or not isinstance(heads, dict) or not isinstance(pre_digests, dict) or not isinstance(scopes_raw, dict)
            or not isinstance(table_raw, dict)):
        raise BridgeError('invalid snapshot metadata')
    if 'snapshot_key' in record:
        _snapshot_key(record)
    resume_count = record.get('resume_count', 0)
    if type(resume_count) is not int or resume_count < 0:
        raise BridgeError('invalid resume_count in ownership manifest')
    if resume_count != len(refs):
        raise BridgeError('resume_count does not match snapshot history length')
    latest = record.get('latest_snapshot_ref')
    if not refs:
        if oids or heads or pre_digests or scopes_raw or table_raw or latest is not None or 'resume_allowed_paths' in record:
            raise BridgeError('inconsistent snapshot scope metadata')
        if 'snapshot_key' in record:
            _snapshot_key(record)
        return dict(refs=[], oids={}, heads={}, pre_digests={}, scopes={}, scope_ids={})
    prefix = SNAPSHOT_REF_PREFIX + _snapshot_key(record) + '/'
    for idx, ref in enumerate(refs, start=1):
        if not validate_snapshot_ref(ref).startswith(prefix):
            raise BridgeError('snapshot not owned by this worktree')
        seq_str = ref[len(prefix):]
        if not seq_str.isascii() or not seq_str.isdecimal():
            raise BridgeError('invalid snapshot sequence number')
        seq_num = int(seq_str)
        if seq_num != idx:
            raise BridgeError('snapshot refs must form a contiguous chronological sequence starting at 1')
        oid = oids.get(ref)
        if not isinstance(oid, str) or not re.fullmatch('[0-9a-f]{40}', oid):
            raise BridgeError('missing or invalid snapshot OID in ownership manifest')
        head = heads.get(ref)
        if not isinstance(head, str) or not re.fullmatch('[0-9a-f]{40}', head):
            raise BridgeError('missing or invalid snapshot HEAD in ownership manifest')
        digest = pre_digests.get(ref)
        if not isinstance(digest, str) or not DIGEST_PATTERN.fullmatch(digest):
            raise BridgeError('missing or invalid snapshot pre-resume digest')
    if len(set(refs)) != len(refs) or any(set(m) != set(refs) for m in (oids, heads, pre_digests)):
        raise BridgeError('inconsistent snapshot metadata')
    prior_allowed = normalize_allowed_paths(record.get('allowed_paths'))
    table = {}
    for sid, entry in table_raw.items():
        if not isinstance(sid, str) or not sid or entry is None:
            raise BridgeError('invalid snapshot scope table')
        norm = normalize_allowed_paths(entry)
        if not norm:
            raise BridgeError('invalid snapshot scope table')
        if _scope_id(norm) != sid:
            raise BridgeError('tampered snapshot scope table entry')
        if prior_allowed and any(not path_in_allowed(p, prior_allowed) for p in norm):
            raise BridgeError('snapshot scope widens candidate allowed_paths')
        table[sid] = norm
    if latest != refs[-1]:
        raise BridgeError('inconsistent latest_snapshot_ref in ownership manifest')
    if set(scopes_raw) != set(refs):
        raise BridgeError('inconsistent snapshot_scopes in ownership manifest')
    resolved_scopes = {}
    resolved_ids = {}
    referenced_sids = set()
    for ref in refs:
        val = scopes_raw[ref]
        if val is None:
            resolved_scopes[ref] = None
            resolved_ids[ref] = None
        elif isinstance(val, str):
            if val not in table:
                raise BridgeError('missing scope_table entry in ownership manifest')
            resolved_scopes[ref] = list(table[val])
            resolved_ids[ref] = val
            referenced_sids.add(val)
        elif isinstance(val, list):
            norm = normalize_allowed_paths(val)
            if not norm:
                raise BridgeError('invalid snapshot scope entry')
            if prior_allowed and any(not path_in_allowed(p, prior_allowed) for p in norm):
                raise BridgeError('snapshot scope widens candidate allowed_paths')
            resolved_scopes[ref] = norm
            resolved_ids[ref] = _scope_id(norm)
        else:
            raise BridgeError('invalid snapshot scope entry')
    if set(table) != referenced_sids:
        raise BridgeError('unused or inconsistent scope_table entries in ownership manifest')
    latest_scope = resolved_scopes[refs[-1]]
    if latest_scope is None:
        if 'resume_allowed_paths' in record:
            raise BridgeError('inconsistent resume_allowed_paths for unrestricted latest resume')
    else:
        if 'resume_allowed_paths' not in record:
            raise BridgeError('missing resume_allowed_paths for narrowed latest resume')
        cur_resume = normalize_allowed_paths(record['resume_allowed_paths'])
        if cur_resume != latest_scope:
            raise BridgeError('resume_allowed_paths does not match authoritative snapshot scope')
    return dict(refs=list(refs), oids=dict(oids), heads=dict(heads), pre_digests=dict(pre_digests),
                scopes=resolved_scopes, scope_ids=resolved_ids)


def _snapshot_oids(record):
    return validate_snapshot_metadata(record)['oids']


def snapshot_oid(record, ref):
    validate_snapshot_ref(ref)
    oids = _snapshot_oids(record)
    if ref not in oids:
        raise BridgeError('snapshot not owned by this worktree')
    return oids[ref]


def _parse_snapshot_headers(body):
    bound = {}
    for line in body.splitlines():
        if ': ' in line:
            k, _, v = line.partition(': ')
            if k in ('key', 'seq', 'prev', 'head', 'base', 'candidate-scope', 'scope', 'raw-manifest', 'pre-digest'):
                if k in bound:
                    raise BridgeError('duplicate snapshot metadata header')
                bound[k] = v.strip()
    return bound


def verify_snapshot_ref_oid(repo_or_wt, ref, expected_oid, expected_head=None, expected_scope_id=None,
                            check_binding=False, *, expected_key=None, expected_seq=None, expected_prev=None,
                            expected_base=None, expected_candidate_scope_id=None, expected_pre_digest=None):
    """Verify exact direct (unpeeled, non-symbolic) snapshot ref OID, commit type, and immutable commit-message bindings."""
    validate_snapshot_ref(ref)
    _assert_not_symbolic_ref(repo_or_wt, ref)
    raw_oid = git(repo_or_wt, 'rev-parse', '--verify', '--end-of-options', ref)
    if raw_oid != expected_oid:
        raise BridgeError('snapshot ref changed')
    if git(repo_or_wt, 'cat-file', '-t', raw_oid) != 'commit':
        raise BridgeError('snapshot ref does not point directly to a commit')
    if check_binding:
        body = git(repo_or_wt, 'show', '-s', '--format=%B', raw_oid)
        bound = _parse_snapshot_headers(body)
        if expected_head is not None and bound.get('head') != expected_head:
            raise BridgeError('snapshot HEAD binding mismatch')
        want_scope = expected_scope_id if expected_scope_id is not None else 'none'
        if bound.get('scope') != want_scope:
            raise BridgeError('snapshot scope binding mismatch')
        if expected_key is not None and bound.get('key') != str(expected_key):
            raise BridgeError('snapshot key binding mismatch')
        if expected_seq is not None and bound.get('seq') != str(expected_seq):
            raise BridgeError('snapshot sequence binding mismatch')
        if expected_prev is not None:
            if bound.get('prev') != expected_prev:
                raise BridgeError('snapshot predecessor chain mismatch')
        if expected_base is not None and bound.get('base') != expected_base:
            raise BridgeError('snapshot base SHA binding mismatch')
        if expected_pre_digest is not None and bound.get('pre-digest') != expected_pre_digest:
            raise BridgeError('snapshot pre-resume digest binding mismatch')
        if expected_candidate_scope_id is not None:
            if bound.get('candidate-scope') != expected_candidate_scope_id:
                raise BridgeError('snapshot candidate scope binding mismatch')
        raw_blob = bound.get('raw-manifest')
        if not raw_blob or not re.fullmatch('[0-9a-f]{40}', raw_blob):
            raise BridgeError('snapshot missing raw-manifest binding')
        if git(repo_or_wt, 'cat-file', '-t', raw_blob) != 'blob':
            raise BridgeError('snapshot raw-manifest is not a blob')
        tree_blob = git(repo_or_wt, 'rev-parse', '--verify', '--end-of-options', raw_oid + '^2:raw-manifest')
        if tree_blob != raw_blob:
            raise BridgeError('snapshot raw-manifest parent binding mismatch')
    return raw_oid


def _owned_snapshot_refs_in_git(repo_or_wt, snap_key):
    prefix = SNAPSHOT_REF_PREFIX + str(snap_key)
    out = git(repo_or_wt, 'for-each-ref', '--format=%(refname)', prefix)
    return [line for line in out.splitlines() if line]


def verify_snapshot_history(repo_or_wt, record):
    """Verify full snapshot ref inventory, canonical base_sha, predecessor chain, scope bindings, and raw manifests."""
    meta = validate_snapshot_metadata(record)
    base_sha = record.get('base_sha')
    if not isinstance(base_sha, str) or not re.fullmatch('[0-9a-f]{40}', base_sha):
        raise BridgeError('missing or invalid base_sha in ownership manifest')
    if 'worktree_path' not in record and not meta['refs'] and 'snapshot_key' not in record:
        key = _snapshot_key(dict(record, worktree_path=str(Path(repo_or_wt).resolve())))
    else:
        key = _snapshot_key(record)
    actual_refs = _owned_snapshot_refs_in_git(repo_or_wt, key)
    for actual_ref in actual_refs:
        _assert_not_symbolic_ref(repo_or_wt, actual_ref)
    if set(actual_refs) != set(meta['refs']):
        raise BridgeError('snapshot ref inventory mismatch (omitted or unexpected snapshot ref)')
    refs = meta['refs']
    if not refs:
        return meta
    prior_allowed = normalize_allowed_paths(record.get('allowed_paths'))
    cand_sid = _scope_id(prior_allowed) if prior_allowed is not None else 'none'
    oids, heads, scope_ids = meta['oids'], meta['heads'], meta['scope_ids']
    prev_oid = 'none'
    for idx, ref in enumerate(refs, start=1):
        verify_snapshot_ref_oid(
            repo_or_wt, ref, oids[ref],
            expected_head=heads[ref],
            expected_scope_id=scope_ids[ref],
            expected_key=key,
            expected_seq=idx,
            expected_prev=prev_oid,
            expected_base=base_sha,
            expected_candidate_scope_id=cand_sid,
            expected_pre_digest=meta['pre_digests'][ref],
            check_binding=True,
        )
        prev_oid = oids[ref]
    return meta


def _validate_cleanup_snapshots(repo, record):
    """Preflight all refs before the first delete. An interrupted cleanup can leave refs absent."""
    oids = _snapshot_oids(record)
    refs = record.get('snapshot_refs', [])
    pending = []
    for ref in refs:
        _assert_not_symbolic_ref(repo, ref)
        proc = subprocess.run([_git_binary(), *_read_config_args(repo, ('rev-parse', '--verify')), '-C', repo,
                               'rev-parse', '--verify', '--quiet', '--end-of-options', ref], env=safe_git_env(),
                              stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=30)
        if proc.returncode == 1:
            continue
        if proc.returncode or proc.stdout.strip() != oids[ref].encode('ascii'):
            raise BridgeError('snapshot ref changed before cleanup')
        if git(repo, 'cat-file', '-t', oids[ref]) != 'commit':
            raise BridgeError('snapshot ref does not point directly to a commit')
        pending.append(ref)
    return refs, oids, pending


def _delete_cleanup_snapshots(repo, pending, oids):
    for ref in pending:
        remove_snapshot_ref(repo, ref, oids[ref])


def remove_snapshot_ref(repo_root, ref, expected_oid=None):
    validate_snapshot_ref(ref)
    _assert_not_symbolic_ref(repo_root, ref)
    # --no-deref also protects against a symbolic-ref swap after the check.
    git(repo_root, 'update-ref', '--no-deref', '-d', ref, *([expected_oid] if expected_oid else []))


def _snapshot_tracked_state(root, base_sha, obs=None):
    ref = base_sha if pc.IS_WINDOWS and base_sha else 'HEAD'
    state = obs.state if obs else _TrackedState(root, ref)
    # Staging must walk again even if hashing validated these paths earlier.
    _check_worktree_dirs(root, protected_paths=state.protected_paths(root), prune_ignored_dirs=True)
    if not obs:
        _assert_no_unsupported_gitlinks(root, ref, state)
    return state


def _raw_worktree_manifest(path, *, base_sha=None):
    """Compute exact raw working-file fingerprints independent of Git CRLF/text/filter normalization."""
    with _scoped_git_root(path) as root:
        root = Path(root)
        obs = _matching_observation(root, base_sha)
        if obs:
            return obs.raw_manifest
        state = _snapshot_tracked_state(root, base_sha)
        modes = _windows_index_modes(root, state.staged) if pc.IS_WINDOWS else None
        return _scan_raw_manifest(root, modes, set(_index_paths(state.index)),
                                  _untracked_paths(root, timeout=30), {})


def _serialize_raw_manifest(manifest):
    return ('\n'.join(f'{p.hex()} {fp}' for p, fp in sorted(manifest.items())) + ('\n' if manifest else '')).encode('ascii')


def _parse_raw_manifest(raw_bytes):
    manifest = {}
    for line in raw_bytes.decode('ascii').splitlines():
        if not line:
            continue
        hex_p, sep, fp = line.partition(' ')
        if not sep or not hex_p or not fp:
            raise BridgeError('corrupt raw snapshot manifest')
        try:
            rel = bytes.fromhex(hex_p)
        except ValueError as exc:
            raise BridgeError('corrupt raw snapshot manifest path') from exc
        manifest[rel] = fp
    return manifest


def _snapshot_raw_state(repo_or_wt, commit_sha):
    body = git(repo_or_wt, 'show', '-s', '--format=%B', commit_sha)
    bound = _parse_snapshot_headers(body)
    raw_blob = bound.get('raw-manifest')
    if not raw_blob or not re.fullmatch('[0-9a-f]{40}', raw_blob):
        raise BridgeError('snapshot missing raw-manifest binding')
    tree_blob = git(repo_or_wt, 'rev-parse', '--verify', '--end-of-options', commit_sha + '^2:raw-manifest')
    if tree_blob != raw_blob:
        raise BridgeError('snapshot raw-manifest parent binding mismatch')
    raw_bytes = _git_bytes(repo_or_wt, ['cat-file', 'blob', raw_blob])
    return _parse_raw_manifest(raw_bytes), bound.get('head')


def _diff_raw_manifests(a, b):
    return {p for p in a.keys() | b.keys() if a.get(p) != b.get(p)}


def _repo_objects_dir(path):
    common = Path(git(path, 'rev-parse', '--git-common-dir'))
    if not pc.is_abs_path(common):
        common = _resolved(Path(path) / common)
    obj = common / 'objects'
    if pc.IS_WINDOWS:
        _reject_symlink_components(obj)
    if obj.is_dir():
        return obj
    fallback = Path(git(path, 'rev-parse', '--git-path', 'objects'))
    if not pc.is_abs_path(fallback):
        fallback = _resolved(Path(path) / fallback)
    if pc.IS_WINDOWS:
        _reject_symlink_components(fallback)
    return fallback


@contextlib.contextmanager
def _snapshot_tree_env(path, *, read_only=False, base_sha=None):
    """Snapshot working tree with a disposable index (and disposable object DB when read_only=True)."""
    with _scoped_git_root(path) as root:
        path = Path(root)
        state = _snapshot_tracked_state(path, base_sha, _matching_observation(path, base_sha))
        with _snapshot_index_env(path, state, read_only) as result:
            yield result


@contextlib.contextmanager
def _snapshot_index_env(path, state, read_only):
    real_obj = _repo_objects_dir(path) if read_only else None
    with tempfile.TemporaryDirectory(prefix='ai-bridge-index-') as tmp:
        env = dict(safe_git_env(), GIT_INDEX_FILE=str(Path(tmp) / 'index'), GIT_LITERAL_PATHSPECS='1')
        if read_only:
            tmp_obj = Path(tmp) / 'objects'
            tmp_obj.mkdir(mode=0o700)
            env['GIT_OBJECT_DIRECTORY'] = str(tmp_obj)
            # Quote alternate path per Git's GIT_ALTERNATE_OBJECT_DIRECTORIES syntax so ':' in paths is preserved.
            escaped_alt = str(real_obj).replace('\\', '\\\\').replace('"', '\\"')
            env['GIT_ALTERNATE_OBJECT_DIRECTORIES'] = '"' + escaped_alt + '"'

        # Filters may have changed since the read-only observation began.
        config_args = git_config_args(path)

        # input=None would inherit the busy MCP stdin pipe on Windows.
        def index_git(*args, input_bytes=b'', fresh_config=False):
            cfg = git_config_args(path) if fresh_config else config_args
            proc = subprocess.run([_git_binary(), *cfg, '-C', str(path), *args],
                                  env=env, input=input_bytes, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=30)
            if proc.returncode:
                raise BridgeError('snapshot git operation failed')
            return proc.stdout.decode('ascii').strip()

        if pc.IS_WINDOWS:
            # Seed all tracked entries (including ignored additions) from Git's
            # modes without copying stat data or passing long path lists to CRT.
            index_git('read-tree', '--empty')
            index_git('update-index', '-z', '--index-info', input_bytes=state.staged)
            index_git('-c', _FILE_MODE, '-c', 'core.safecrlf=false', 'add', '-A', '--', '.', fresh_config=True)
            yield index_git('write-tree'), env
            return
        index_git('read-tree', 'HEAD')
        index_git('-c', _FILE_MODE, '-c', 'core.autocrlf=false', '-c', 'core.safecrlf=false',
                  'add', '-A', '--', '.', fresh_config=True)
        # Include staged additions that are ignored by the ordinary add -A above.
        # Bound argv size while preserving arbitrary filesystem path bytes.
        tracked = list(_index_paths(state.index))
        for offset in range(0, len(tracked), 100):
            paths = [os.fsdecode(p) for p in tracked[offset:offset + 100]
                     if p and os.path.lexists(os.path.join(str(path), os.fsdecode(p)))]
            if paths:
                index_git('-c', _FILE_MODE, '-c', 'core.autocrlf=false', '-c', 'core.safecrlf=false',
                          'add', '-f', '--', *paths, fresh_config=True)
        yield index_git('write-tree'), env


@contextlib.contextmanager
def _snapshot_tree(path, *, base_sha=None):
    """Snapshot working bytes with a disposable index; never modify HEAD or the real index."""
    with _snapshot_tree_env(path, read_only=False, base_sha=base_sha) as (tree, _):
        yield tree


def _index_tree(worktree_path):
    """Return the Git tree OID of the current index without mutating the real index file."""
    path = _resolved(worktree_path)
    real_idx = Path(git(path, 'rev-parse', '--git-path', 'index'))
    if not pc.is_abs_path(real_idx):
        real_idx = _resolved(path / real_idx)
    with tempfile.TemporaryDirectory(prefix='ai-bridge-idx-') as td:
        tmp_idx = Path(td) / 'index'
        env = dict(safe_git_env(), GIT_INDEX_FILE=str(tmp_idx))
        if real_idx.exists():
            # Both streams close before Git opens its disposable copy.
            if pc.IS_WINDOWS:
                _reject_symlink_components(real_idx)
            with real_idx.open('rb') as source, tmp_idx.open('wb') as dest:
                shutil.copyfileobj(source, dest, length=65536)
        else:
            proc = subprocess.run([_git_binary(), *_read_config_args(path, ('read-tree', '--empty')),
                                   '-C', str(path), 'read-tree', '--empty'],
                                  env=env, stdin=subprocess.DEVNULL,
                                  stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=30)
            if proc.returncode:
                raise BridgeError('snapshot index read-tree failed')
        proc = subprocess.run([_git_binary(), *_read_config_args(path, ('write-tree',)), '-C', str(path), 'write-tree'],
                              env=env, stdin=subprocess.DEVNULL,
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, timeout=30)
        if proc.returncode:
            raise BridgeError('snapshot index write-tree failed')
        return proc.stdout.strip()


def capture_snapshot(repo_root, worktree_path, snap_key, seq, scope_id=None, *,
                     pre_digest, prev_oid=None, base_sha=None, candidate_scope_id=None,
                     publish_ref=True):
    ref = validate_snapshot_ref(SNAPSHOT_REF_PREFIX + str(snap_key) + '/' + str(seq))
    _assert_not_symbolic_ref(repo_root, ref)
    obs = _matching_observation(worktree_path, base_sha)
    head_sha = obs.head_sha if obs else git(worktree_path, 'rev-parse', '--verify', 'HEAD')
    env = dict(safe_git_env(), GIT_AUTHOR_NAME='AI Bridge', GIT_AUTHOR_EMAIL='bridge@localhost',
               GIT_COMMITTER_NAME='AI Bridge', GIT_COMMITTER_EMAIL='bridge@localhost',
               GIT_AUTHOR_DATE='2000-01-01T00:00:00 +0000', GIT_COMMITTER_DATE='2000-01-01T00:00:00 +0000')
    idx_tree = _index_tree(worktree_path)
    idx_proc = subprocess.run([_git_binary(), *_read_config_args(worktree_path, ('commit-tree',)),
                               '-C', str(worktree_path), '-c', 'commit.gpgsign=false', 'commit-tree', idx_tree,
                               '-m', 'AI Bridge index snapshot'],
                              env=env, stdin=subprocess.DEVNULL,
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, timeout=30)
    if idx_proc.returncode:
        raise BridgeError('snapshot index commit failed')
    idx_oid = idx_proc.stdout.strip()
    raw_bytes = _serialize_raw_manifest(_raw_worktree_manifest(worktree_path, base_sha=base_sha))
    blob_proc = subprocess.run([_git_binary(), *_read_config_args(worktree_path, ('hash-object', '-w', '--stdin')),
                                '-C', str(worktree_path), 'hash-object', '-w', '--stdin'],
                               input=raw_bytes, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=30)
    if blob_proc.returncode:
        raise BridgeError('snapshot raw manifest blob failed')
    raw_blob_oid = blob_proc.stdout.decode('ascii').strip()
    mktree_proc = subprocess.run([_git_binary(), *_read_config_args(worktree_path, ('mktree',)),
                                  '-C', str(worktree_path), 'mktree'],
                                 input=f'100644 blob {raw_blob_oid}\traw-manifest\n'.encode('ascii'),
                                 env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=30)
    if mktree_proc.returncode:
        raise BridgeError('snapshot raw manifest tree failed')
    raw_tree_oid = mktree_proc.stdout.decode('ascii').strip()
    raw_commit_proc = subprocess.run([_git_binary(), *_read_config_args(worktree_path, ('commit-tree',)),
                                      '-C', str(worktree_path), '-c', 'commit.gpgsign=false', 'commit-tree', raw_tree_oid,
                                      '-m', 'AI Bridge raw manifest snapshot'],
                                     env=env, stdin=subprocess.DEVNULL,
                                     stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, timeout=30)
    if raw_commit_proc.returncode:
        raise BridgeError('snapshot raw manifest commit failed')
    raw_commit_oid = raw_commit_proc.stdout.strip()
    snap_msg = '\n'.join([
        'AI Bridge snapshot',
        f'key: {snap_key}',
        f'seq: {seq}',
        f'prev: {prev_oid if prev_oid is not None else "none"}',
        f'head: {head_sha}',
        f'pre-digest: {pre_digest}',
        f'base: {base_sha if base_sha is not None else "none"}',
        f'candidate-scope: {candidate_scope_id if candidate_scope_id is not None else "none"}',
        f'scope: {scope_id if scope_id is not None else "none"}',
        f'raw-manifest: {raw_blob_oid}',
        f'nonce: {uuid.uuid4().hex}',
    ])
    with _snapshot_tree(worktree_path, base_sha=base_sha) as tree:
        proc = subprocess.run([_git_binary(), *_read_config_args(worktree_path, ('commit-tree',)),
                               '-C', str(worktree_path), '-c', 'commit.gpgsign=false', 'commit-tree', tree,
                               '-p', idx_oid, '-p', raw_commit_oid, '-m', snap_msg],
                              env=env, stdin=subprocess.DEVNULL,
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, timeout=30)
        if proc.returncode:
            raise BridgeError('snapshot commit failed')
        oid = proc.stdout.strip()
    if publish_ref:
        _assert_not_symbolic_ref(repo_root, ref)
        git(repo_root, 'update-ref', '--no-deref', ref, oid, '0' * 40)
    return {'snapshot_ref': ref, 'snapshot_sha': oid, 'snapshot_head': head_sha}


def owned_manifest(repo, raw_path, *, create=True, allow_patching=False):
    if not isinstance(raw_path, str) or not pc.is_abs_path(raw_path):
        raise BridgeError('worktree_path must be absolute')
    _reject_symlink_components(raw_path)
    path = cwd_path(raw_path)
    mp = manifest_path(path, create=create)
    if mp is None:
        raise BridgeError('candidate is not an owned bridge worktree')
    try:
        record = _read_json(mp, MAX_STATE_BYTES, owned=True)
    except FileNotFoundError:
        raise BridgeError('candidate is not an owned bridge worktree')
    except OSError as exc:
        raise BridgeError('candidate is not an owned bridge worktree') from exc
    except (ValueError, RecursionError) as exc:
        raise BridgeError('invalid ownership manifest') from exc
    if (not isinstance(record, dict) or not _matches_repo(record, repo)
            or not _matches_path(record.get('worktree_path'), path)):
        raise BridgeError('candidate ownership manifest mismatch')
    if not isinstance(record.get('base_sha'), str) or not re.fullmatch('[0-9a-f]{40}', record['base_sha']):
        raise BridgeError('missing or invalid base_sha in ownership manifest')
    if record.get('allocation_unused_rollback_pending'):
        raise BridgeError('failed worktree allocation requires cleanup before reuse')
    statuses = ('idle', 'patching') if allow_patching else ('idle',)
    if record.get('state') != 'active' or record.get('status') not in statuses:
        raise BridgeError('candidate worktree is not idle')
    verify_registered_branch(repo, path, branch(record.get('branch_name')))
    return record


def rework_cap_warning(resume_count, *, override=False):
    return _rework_warning(resume_count, rework_cap_limit(), override)


def _rework_warning(resume_count, cap, override):
    if type(resume_count) is not int or resume_count < (cap if cap is not None else HARD_REWORK_CAP):
        return None
    if cap is None:
        return (f'rework advisory (resume_count={resume_count}): '
                'review unresolved issues before continuing the rework loop')
    if override and resume_count > cap:
        return (f'extra rework override active (resume_count={resume_count}, '
                f'hard cap={cap}): escalate or stop rework loop')
    status = 'exceeded' if resume_count > cap else 'reached'
    return (f'rework cap {status} (resume_count={resume_count}, hard cap={cap}): '
            'further rework requires allow_extra_rework=true with extra_rework_reason')


def normalize_extra_rework_reason(value, field='extra_rework_reason'):
    if not isinstance(value, str) or '\x00' in value:
        raise BridgeError(f'{field} must be a non-empty string')
    if len(value) > EXTRA_REWORK_REASON_LIMIT:
        raise BridgeError(f'{field} exceeds {EXTRA_REWORK_REASON_LIMIT} characters')
    if any(not c.isprintable() and c not in '\r\n\t' for c in value):
        raise BridgeError(f'{field} must contain printable text only')
    cleaned = value.strip()
    if not cleaned:
        raise BridgeError(f'{field} must contain printable non-whitespace text')
    return cleaned


def validate_resume_args(arguments):
    resume = 'resume_worktree' in arguments
    if resume != ('expected_digest' in arguments):
        raise BridgeError('resume_worktree and expected_digest must be supplied together')
    has_override = 'allow_extra_rework' in arguments
    has_reason = 'extra_rework_reason' in arguments
    if has_override and not isinstance(arguments['allow_extra_rework'], bool):
        raise BridgeError('allow_extra_rework must be a boolean')
    allow_extra = bool(arguments.get('allow_extra_rework', False))
    if not resume:
        if allow_extra or has_reason:
            raise BridgeError('allow_extra_rework and extra_rework_reason require resume_worktree')
        return
    if any(key in arguments for key in ('base_ref', 'branch_name', 'worktree_root')):
        raise BridgeError('resume_worktree forbids base_ref, branch_name and worktree_root')
    if arguments.get('keep_worktree', True) is not True:
        raise BridgeError('resumed worktrees must be kept')
    if allow_extra:
        if not has_reason:
            raise BridgeError('allow_extra_rework=true requires extra_rework_reason')
        normalize_extra_rework_reason(arguments['extra_rework_reason'])
    elif has_reason:
        raise BridgeError('extra_rework_reason requires allow_extra_rework=true')


def check_patch_cancelled(cancel):
    if cancel is not None and cancel.is_set():
        raise BridgeError('patch preparation cancelled')


def prepare_resume(repo_path, worktree_path, expected_digest, allowed_paths=None,
                   allow_extra_rework=False, extra_rework_reason=None, expected_resume_count=None,
                   expected_latest_snapshot_oid=None, inherit_narrowed_scope=False,
                   initial_status='idle', patch_meta=None, cancel=None):
    if not isinstance(allow_extra_rework, bool):
        raise BridgeError('allow_extra_rework must be a boolean')
    if allow_extra_rework:
        normalize_extra_rework_reason(extra_rework_reason)
    elif extra_rework_reason is not None:
        raise BridgeError('extra_rework_reason requires allow_extra_rework=true')
    repo = repository(repo_path)
    record = owned_manifest(repo, worktree_path)
    path = record['worktree_path']
    with observe_worktree(path, record['base_sha']), scoped_git_config(repo):
        before = candidate_digest(path, target='base', ref=record['base_sha'])
        if (not isinstance(expected_digest, str) or not DIGEST_PATTERN.fullmatch(expected_digest)
                or before['candidate_digest'] != expected_digest):
            raise BridgeError('candidate_digest mismatch before resume')
        allowed = normalize_allowed_paths(allowed_paths)
        prior_allowed = normalize_allowed_paths(record.get('allowed_paths'))
        previous = prior_allowed
        if inherit_narrowed_scope:
            narrowed = normalize_allowed_paths(record.get('resume_allowed_paths'))
            previous = narrowed or prior_allowed
            if allowed is None:
                allowed = narrowed
        if previous and allowed is not None and any(not path_in_allowed(p, previous) for p in allowed):
            raise BridgeError('allowed_paths cannot widen on resume')
        sid = _scope_id(allowed) if allowed is not None else None
        cand_sid = _scope_id(prior_allowed) if prior_allowed is not None else None
        meta = verify_snapshot_history(repo, record)
        if expected_resume_count is not None and (
                type(expected_resume_count) is not int or expected_resume_count != len(meta['refs'])):
            raise BridgeError('expected_resume_count mismatch before resume')
        prev_oid = meta['oids'][meta['refs'][-1]] if meta['refs'] else None
        if (expected_resume_count is not None or expected_latest_snapshot_oid is not None) and (
                expected_latest_snapshot_oid != prev_oid):
            raise BridgeError('expected_latest_snapshot_oid mismatch before resume')
        table = dict(record.get('scope_table', {}))
        scopes = dict(record.get('snapshot_scopes', {}))
        seq = len(meta['refs']) + 1
        cap = rework_cap_limit()
        override_active = cap is not None and seq > cap
        if override_active and not allow_extra_rework:
            raise BridgeError(
                f'rework cap exceeded (current resume_count={len(meta["refs"])}, hard cap={cap}); '
                'escalate or stop rework loop, or pass allow_extra_rework=true with extra_rework_reason'
            )
        key = _snapshot_key(record)
        snap = capture_snapshot(repo, path, key, seq, scope_id=sid,
                                prev_oid=prev_oid, base_sha=record['base_sha'],
                                candidate_scope_id=cand_sid, pre_digest=before['candidate_digest'],
                                publish_ref=False)
    ref = snap['snapshot_ref']
    if allowed is not None:
        table[sid] = allowed
        scopes[ref] = sid
    else:
        scopes[ref] = None
    record.update(repo_path=repo, git_common_dir=str(git_common_dir(repo)),
                  snapshot_key=key, snapshot_refs=meta['refs'] + [ref],
                  snapshot_oids={**meta['oids'], ref: snap['snapshot_sha']},
                  snapshot_heads={**meta['heads'], ref: snap['snapshot_head']},
                  snapshot_pre_digests={**meta['pre_digests'], ref: before['candidate_digest']},
                  scope_table=table, snapshot_scopes=scopes,
                  latest_snapshot_ref=ref, resume_count=seq, status=initial_status)
    if patch_meta is not None:
        record.update(patch_meta, patch_generation=seq, patch_pre_digest=before['candidate_digest'],
                      patch_pre_content_digest=before['content_digest'])
    if allowed is not None:
        record['resume_allowed_paths'] = allowed
    else:
        record.pop('resume_allowed_paths', None)
    validate_snapshot_metadata(record)
    if len(_encode_manifest(record)) > MAX_RESUME_MANIFEST_BYTES:
        raise BridgeError('ownership manifest exceeds resume headroom limit')
    after = _fresh_candidate_digest(path, record['base_sha'])
    if after != before:
        raise BridgeError('candidate mutated while preparing resume')
    check_patch_cancelled(cancel)
    _assert_not_symbolic_ref(repo, ref)
    git(repo, 'update-ref', '--no-deref', ref, snap['snapshot_sha'], '0' * 40)
    try:
        _write_manifest(manifest_path(path), record)
    except BaseException:
        remove_snapshot_ref(repo, ref, snap['snapshot_sha'])
        raise
    out = dict(record, resumed=True, prior_digest=before['candidate_digest'],
               prior_content_digest=before['content_digest'],
               snapshot_ref=ref, snapshot_sha=snap['snapshot_sha'], snapshot_head=snap['snapshot_head'])
    warning = _rework_warning(seq, cap, override_active)
    if warning:
        out['rework_cap_warning'] = warning
    if override_active:
        out['extra_rework_override'] = True
    return out


def rollback_resume_snapshot(repo_root, worktree_path, snapshot_ref):
    record = owned_manifest(repository(repo_root), worktree_path)
    meta = validate_snapshot_metadata(record)
    if snapshot_ref not in meta['oids']:
        raise BridgeError('snapshot not owned by this worktree')
    if not meta['refs'] or meta['refs'][-1] != snapshot_ref:
        raise BridgeError('only the latest unstarted snapshot may be rolled back')
    expected = meta['oids'][snapshot_ref]
    verify_snapshot_ref_oid(repo_root, snapshot_ref, expected)
    remove_snapshot_ref(repo_root, snapshot_ref, expected)
    new_refs = [r for r in meta['refs'] if r != snapshot_ref]
    new_oids = {r: meta['oids'][r] for r in new_refs}
    new_heads = {r: meta['heads'][r] for r in new_refs}
    raw_scopes = dict(record.get('snapshot_scopes', {}))
    raw_scopes.pop(snapshot_ref, None)
    new_scopes = {r: raw_scopes[r] for r in new_refs}
    used_sids = {v for v in new_scopes.values() if isinstance(v, str)}
    old_table = record.get('scope_table', {})
    new_table = {sid: old_table[sid] for sid in used_sids if sid in old_table}
    record['snapshot_refs'] = new_refs
    record['snapshot_oids'] = new_oids
    record['snapshot_heads'] = new_heads
    record['snapshot_pre_digests'] = {ref: meta['pre_digests'][ref] for ref in new_refs}
    record['snapshot_scopes'] = new_scopes
    record['scope_table'] = new_table
    record['latest_snapshot_ref'] = new_refs[-1] if new_refs else None
    record['resume_count'] = len(new_refs)
    record.pop('resume_allowed_paths', None)
    if new_refs:
        latest_scope = meta['scopes'][new_refs[-1]]
        if latest_scope is not None:
            record['resume_allowed_paths'] = list(latest_scope)
    validate_snapshot_metadata(record)
    _write_manifest(manifest_path(record['worktree_path']), record)


def _snapshot_index_parent(repo_or_wt, commit_sha):
    parents = git(repo_or_wt, 'rev-list', '--parents', '-n', '1', commit_sha).split()[1:]
    if not parents:
        raise BridgeError('snapshot missing index parent')
    idx_parent = git(repo_or_wt, 'rev-parse', '--verify', '--end-of-options', parents[0])
    if git(repo_or_wt, 'cat-file', '-t', idx_parent) != 'commit':
        raise BridgeError('snapshot index parent is not a commit')
    return idx_parent


def _committed_delta_bytes(repo_or_wt, pre_head, cur_head):
    if not pre_head or pre_head == cur_head:
        return b''
    return _git_bytes(repo_or_wt, ['diff-tree', '-r', '--name-only', '--no-commit-id', '--no-renames', '-z',
                                   pre_head, cur_head, '--'])


def _scope_entries(repo, tree, paths):
    """Read mode and object identity for selected raw paths. None selects the live index."""
    args = ['ls-files', '--stage', '-z'] if tree is None else ['ls-tree', '-r', '-z', tree]
    entries = {}
    for entry in _git_bytes(repo, args).split(b'\0'):
        if not entry:
            continue
        meta, _, path = entry.partition(b'\t')
        fields = meta.split()
        if not path or len(fields) != 3:
            raise BridgeError('invalid tree or index entry during resume scope check')
        if tree is None and fields[2] != b'0':
            raise BridgeError('unmerged index during resume scope check')
        if path in paths:
            entries[path] = (fields[0], fields[1] if tree is None else fields[2])
    return entries


def _check_promotion_history(repo, head_a, head_b):
    """Collect distinct results per path, including reversions and differences against each merge parent."""
    try:
        _git_bytes(repo, ['merge-base', '--is-ancestor', head_a, head_b])
        ancestor = True
    except BridgeError:
        ancestor = False
    # A..B also enumerates B --not A for rewritten history.
    raw = _git_bytes(repo, ['log', '-m', '--raw', '--root', '--no-renames', '--no-abbrev', '-z',
                            '--no-ext-diff', '--no-textconv', '--no-color', '--no-show-signature',
                            '--format=', head_a + '..' + head_b, '--'])
    history = {}
    records = iter(raw.split(b'\0'))
    for header in records:
        if not header:
            continue
        path = next(records, None)
        fields = header.split()
        if not path or len(fields) != 5 or not header.startswith(b':'):
            raise BridgeError('invalid raw commit history during resume scope check')
        mode, oid = fields[1], fields[3]
        value = None if mode == b'000000' or not oid.strip(b'0') else (mode, oid)
        history.setdefault(path, set()).add(value)
    return ancestor, history


def _scope_delta(repo, changed, working_changed, sha_a, idx_a, head_a, idx_b, head_b, raw_a, raw_b):
    """Only unchanged working files can be promoted from snapshot A into the index or HEAD."""
    if not head_a or not head_b:
        return changed
    history = {}
    if head_a != head_b:
        ancestor, history = _check_promotion_history(repo, head_a, head_b)
        if not ancestor:
            return changed | history.keys()

    # Tracked deletions drop out of raw_b once they leave the index. Non-ignored
    # or force-staged recreations appear in raw_b and stay in working_changed,
    # so they are never exempted. Ignored untracked recreations stay outside
    # scope and are reported in ignored_new_entries. Live checks and snapshot
    # replay treat them the same whether the deletion was staged or unstaged.
    deletions = {p for p in working_changed if raw_a.get(p) == 'missing' and raw_b.get(p) is None}
    paths = (changed - working_changed) | deletions
    lookup = paths | history.keys()
    if not lookup:
        return changed
    working = _scope_entries(repo, sha_a, lookup)
    original = _scope_entries(repo, head_a, lookup)
    # Endpoint diffs can be empty after a commit and revert. Keep those violations
    # even when replay compares the current state with an earlier violation origin.
    violations = {p for p, values in history.items() if not values.issubset((original.get(p), working.get(p)))}
    paths -= violations
    changed = changed | violations
    if not paths:
        return changed
    old_index = _scope_entries(repo, idx_a, paths)
    new_index = _scope_entries(repo, idx_b, paths)
    current = original if head_a == head_b else _scope_entries(repo, head_b, paths)
    promotions = set()
    for p in paths:
        work, old, new = working.get(p), original.get(p), current.get(p)
        if p in deletions and work is not None:
            continue
        if new_index.get(p) not in (old_index.get(p), work) or new not in (old, work):
            continue
        # Rebuilding a missing index from an unchanged HEAD is not a promotion.
        if work != old or (head_b != head_a and new == work):
            promotions.add(p)
    return changed - promotions


def _snapshot_state(repo, oid, cache):
    if cache is not None and oid in cache:
        return cache[oid]
    state = (_snapshot_index_parent(repo, oid), *_snapshot_raw_state(repo, oid))
    if cache is not None:
        cache[oid] = state
    return state


def delta_between_snapshots_bytes(repo_or_wt, sha_a, head_a, sha_b, head_b, *, scope_only=False,
                                  snapshot_cache=None):
    """Exact changed path bytes between two snapshots across Git trees, index, HEAD, and raw working bytes."""
    idx_a, raw_a, _ = _snapshot_state(repo_or_wt, sha_a, snapshot_cache)
    idx_b, raw_b, _ = _snapshot_state(repo_or_wt, sha_b, snapshot_cache)
    work_raw = _committed_delta_bytes(repo_or_wt, sha_a, sha_b)
    idx_raw = _committed_delta_bytes(repo_or_wt, idx_a, idx_b)
    head_raw = _committed_delta_bytes(repo_or_wt, head_a, head_b)
    working_changed = _diff_raw_manifests(raw_a, raw_b)
    working_changed.update(p for p in work_raw.split(b'\0') if p)
    changed = working_changed | {p for p in (idx_raw + head_raw).split(b'\0') if p}
    if scope_only:
        changed = _scope_delta(repo_or_wt, changed, working_changed, sha_a, idx_a, head_a, idx_b, head_b,
                               raw_a, raw_b)
    return sorted(changed)


def _live_delta_bytes(worktree_path, snapshot_ref, expected_oid=None, pre_head=None, *, check_scope=False,
                      snapshot_cache=None):
    """Compute reporting and scope deltas from the same live scan."""
    validate_snapshot_ref(snapshot_ref)
    with scoped_git_config(worktree_path):
        return _live_delta_at_root(worktree_path, snapshot_ref, expected_oid, pre_head, check_scope, snapshot_cache)


def _live_delta_at_root(worktree_path, snapshot_ref, expected_oid, pre_head, check_scope, snapshot_cache):
    _assert_not_symbolic_ref(worktree_path, snapshot_ref)
    obs = _matching_observation(worktree_path)
    if obs is None:
        _assert_clean_index_flags(worktree_path)
    else:
        # Force validation before diff-index, even when this is the first observation reader.
        _ = obs.state
    sha = git(worktree_path, 'rev-parse', '--verify', '--end-of-options', snapshot_ref)
    if expected_oid is not None and sha != expected_oid:
        raise BridgeError('snapshot ref changed')
    if git(worktree_path, 'cat-file', '-t', sha) != 'commit':
        raise BridgeError('snapshot ref does not point directly to a commit')
    idx_parent, raw_a, bound_head = _snapshot_state(worktree_path, sha, snapshot_cache)
    idx_raw = _git_bytes(worktree_path, ['diff-index', '--cached', '--no-renames', '--name-only', '-z', idx_parent, '--'])
    if check_scope:
        if not re.fullmatch('[0-9a-f]{40}', bound_head or '') or pre_head not in (None, bound_head):
            raise BridgeError('snapshot HEAD binding mismatch')
        pre_head = bound_head
    cur_head = None
    if pre_head:
        cur_head = obs.head_sha if obs else git(worktree_path, 'rev-parse', '--verify', 'HEAD')
    head_raw = _committed_delta_bytes(worktree_path, pre_head, cur_head)
    raw_b = _raw_worktree_manifest(worktree_path)
    raw_changed = _diff_raw_manifests(raw_a, raw_b)
    names = raw_changed | {p for p in (idx_raw + head_raw).split(b'\0') if p}
    scope_names = (_scope_delta(worktree_path, names, raw_changed, sha, idx_parent, pre_head, None, cur_head,
                                raw_a, raw_b)
                   if check_scope else names)
    return sha, sorted(names), scope_names


def rework_convergence(worktree_path, record, *, meta=None, latest_raw_delta=None,
                       max_segments=MAX_CONVERGENCE_SEGMENTS, max_hotspots=MAX_HOTSPOT_FILES):
    """Intersect consecutive reporting deltas, newest first, independently of scope or display limits."""
    if len(meta['refs'] if meta is not None else record.get('snapshot_refs', [])) < 2:
        return {}
    with scoped_git_config(worktree_path):
        if meta is None:
            meta = verify_snapshot_history(worktree_path, record)
        refs, oids, heads = meta['refs'], meta['oids'], meta['heads']
        cache = {}
        if latest_raw_delta is None:
            last = refs[-1]
            _, latest_raw_delta, _ = _live_delta_bytes(
                worktree_path, last, oids[last], heads[last], snapshot_cache=cache)
        overlap = set(latest_raw_delta)
        streak = int(bool(overlap))
        window = min(len(refs), MAX_CONVERGENCE_SEGMENTS, max(2, max_segments))
        for distance in range(1, window):
            older, newer = refs[-distance - 1], refs[-distance]
            segment = delta_between_snapshots_bytes(
                worktree_path, oids[older], heads[older], oids[newer], heads[newer], snapshot_cache=cache)
            if distance == 1:
                previous_count = len(segment)
            common = overlap.intersection(segment)
            if not common:
                break
            overlap = common
            streak += 1

    capped = streak == window and window < len(refs)
    hotspots = sorted(overlap) if streak >= 2 else []
    limit = min(MAX_HOTSPOT_FILES, max(0, max_hotspots))
    result = dict(consecutive_same_file_resumes=streak, consecutive_same_file_resumes_capped=capped,
                  previous_delta_files_count=previous_count,
                  rework_hotspot_files=[encode_path_json(p) for p in hotspots[:limit]])
    if len(hotspots) > limit:
        result['rework_hotspot_files_truncated'] = True
    if streak >= 3:
        count = len(hotspots)
        result['rework_pingpong_warning'] = (
            f'{count} hotspot file(s) changed in {streak}{"+" if capped else ""} consecutive resumes.')
    return result


def delta_files(worktree_path, snapshot_ref, limit=200, allowed_paths=None, expected_oid=None, pre_head=None, offset=0):
    sha, names, scope_names = _live_delta_bytes(worktree_path, snapshot_ref, expected_oid, pre_head,
                                               check_scope=allowed_paths is not None)
    return _delta_report(sha, names, scope_names, allowed_paths, offset, limit)


def delta_untracked_report(names, untracked, offset=0, limit=MAX_REPORTED_FILES):
    """Select currently untracked paths on the reporting page, counting across the full delta."""
    untracked_set = set(untracked)
    page = names[offset:offset + limit]
    return dict(delta_untracked_files=[encode_path_json(p) for p in page if p in untracked_set],
                delta_untracked_count=sum(1 for p in names if p in untracked_set))


def _delta_report(sha, names, scope_names, allowed_paths, offset=0, limit=MAX_REPORTED_FILES):
    files = [encode_path_json(p) for p in names]
    file_page = files[offset:offset + limit]
    result = dict(delta_files=file_page, delta_files_count=len(files), snapshot_sha=sha)
    if len(file_page) < len(files):
        result['delta_files_truncated'] = True
    if allowed_paths is not None:
        outside = [encode_path_json(p) for p in sorted(scope_names) if not path_in_allowed_bytes(p, allowed_paths)]
        out_page = outside[offset:offset + limit]
        result.update(delta_out_of_scope_files=out_page, delta_out_of_scope_count=len(outside))
        if len(out_page) < len(outside):
            result['delta_out_of_scope_files_truncated'] = True
    return result


@functools.lru_cache(maxsize=1)
def _ensure_min_git_version():
    """Read-only prerequisite probe; cache_clear() resets it for tests or a Git upgrade."""
    try:
        proc = subprocess.run([_git_binary(), '--version'], text=True, stdin=subprocess.DEVNULL,
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=safe_git_env(), timeout=10)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise BridgeError('git >= 2.20 is required; unable to run git --version') from exc
    found = proc.stdout.strip()
    match = re.match(r'^git version (\d+)\.(\d+)(?:[.\s]|$)', found)
    if proc.returncode or not match or tuple(map(int, match.groups())) < (2, 20):
        raise BridgeError('git >= 2.20 is required; found ' + (found or 'unknown version') + '; upgrade Git')


class WorktreePlan(NamedTuple):
    root: Path
    private_dirs: list
    tmp_root: Optional[Path]


def plan_worktree_roots(repo_path, worktree_root=None):
    """Validate placement and enumerate private directories without creating any."""
    repo = str(Path(repo_path).resolve())
    if worktree_root is None:
        raw_root = default_worktree_root(repo)
    else:
        if not isinstance(worktree_root, str) or not pc.is_abs_path(worktree_root):
            raise BridgeError('worktree_root must be absolute')
        raw_root = Path(worktree_root)
    root = _resolve_worktree_root(raw_root)
    path = root / ('ai-bridge-' + '0' * 16)
    # Roots inside a repository must be ignored and symlink-free.
    # External roots must stay under the UID-owned tmp root or a validated operator AI_BRIDGE_WORKTREE_ROOT.
    private_dirs = []
    tmp_root = None
    if _is_same_or_under(path, Path(repo)):
        _reject_symlink_suffix(Path(repo), root)
        ignored = subprocess.run([_git_binary(), *SAFE_GIT_CONFIG, '-C', repo, 'check-ignore', '-q', '--', str(path)],
                                 stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                 env=safe_git_env(), timeout=10).returncode == 0
        if not ignored:
            raise BridgeError('worktree target inside repo must be ignored')
    else:
        op_root = _operator_worktree_root()
        under_op = op_root is not None and _is_same_or_under(root, op_root)
        if not under_op:
            tmp_root = _resolve_worktree_root(uid_tmp_root())
            if not _is_same_or_under(root, tmp_root):
                suffix = ' or AI_BRIDGE_WORKTREE_ROOT' if op_root is not None else ''
                raise BridgeError('external worktrees must be under ' + str(tmp_root) + suffix)
            base = tmp_root
        else:
            if _is_same_or_under(Path(repo), op_root):
                raise BridgeError('AI_BRIDGE_WORKTREE_ROOT must not contain the target repository')
            if any(part.lower() == '.git' for part in root.parts):
                raise BridgeError('external worktree root must not be inside a .git directory')
            for anc in (root, *root.parents):
                if _has_git_dir_marker(anc):
                    raise BridgeError('external worktree root must not be inside a git repository')
            base = op_root
        _reject_symlink_suffix(base, root)
        private_dirs.append(base)
        for part in root.relative_to(base).parts:
            private_dirs.append(private_dirs[-1] / part)
    if root not in private_dirs:
        private_dirs.append(root)
    return WorktreePlan(root, private_dirs, tmp_root)


def create(repo_path, base_ref='HEAD', branch_name=None, worktree_root=None, checkout=True, allowed_paths=None,
           active_host_present=None, initial_status='idle', patch_meta=None, cancel=None):
    depth()
    _ensure_min_git_version()
    repo = repository(repo_path)
    allowed = normalize_allowed_paths(allowed_paths)
    run_id = uuid.uuid4().hex[:16]
    name = branch(branch_name or 'ai-bridge/' + run_id)
    if not isinstance(base_ref, str) or not base_ref or base_ref.startswith('-') or '\x00' in base_ref:
        raise BridgeError('invalid base_ref')
    base_sha = git(repo, 'rev-parse', '--verify', '--end-of-options', base_ref + '^{commit}')
    plan = plan_worktree_roots(repo, worktree_root)
    root = plan.root
    path = root / ('ai-bridge-' + run_id)
    if _is_same_or_under(path, Path(repo)):
        # A negated ignore rule can apply only to the actual generated name.
        git(repo, 'check-ignore', '-q', '--', str(path))
    if os.path.lexists(str(path)):
        raise BridgeError('worktree already exists')
    for anc in (path, root, *root.parents):
        amp = manifest_path(anc)
        try:
            arec = _read_manifest_file(amp)
        except BridgeError as exc:
            raise BridgeError('corrupt ancestor ownership manifest; nested worktree refused') from exc
        if arec is not None:
            if not isinstance(arec, dict):
                raise BridgeError('corrupt ancestor ownership manifest; nested worktree refused')
            if arec.get('state') not in ('removed', 'cleaned', 'create_failed'):
                raise BridgeError('nested owned worktree layout is forbidden')
    if _nested_owned_worktree(path):
        raise BridgeError('nested owned worktree layout is forbidden')
    for d in plan.private_dirs:
        _private_dir(d)
    record = {'repo_path': repo, 'git_common_dir': str(git_common_dir(repo)),
              'worktree_path': str(path), 'branch_name': name, 'base_sha': base_sha,
              'run_id': run_id, 'checkout': checkout, 'state': 'creating', 'status': 'creating'}
    if allowed is not None:
        record['allowed_paths'] = allowed
    mp = manifest_path(path)
    # Reserve the name exclusively before publishing the first complete record.
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, 'O_NOFOLLOW', 0)
    os.close(os.open(mp, flags, 0o600))
    creating = record
    add_started = worktree_added = False
    raw_scan_failed = False
    try:
        _atomic_replace_manifest(mp, creating)
        # Pre-create the lease alongside the manifest before adding the checkout.
        with _open_lease(mp.with_suffix('.lease.lock')):
            pass
        # Always add with --no-checkout first so includeIf.onbranch / includeIf.gitdir rules
        # cannot execute filters before we inspect the new worktree's own config context.
        add_started = True
        git(repo, 'worktree', 'add', '--no-checkout', '-b', name, str(path), base_sha)
        worktree_added = True
        if checkout:
            git(str(path), 'reset', '--hard', 'HEAD')
            raw_scan_failed = True
            captured = _base_tree_raw_drifts(path, base_sha, capture_digests=True)
            raw_scan_failed = False
            if captured:
                _write_checkout_sidecar(mp, base_sha, captured)
        else:
            # --no-checkout leaves the index absent, which Git interprets as staged
            # deletions. Seed just the index so rollback can prove it still matches HEAD.
            git(path, 'read-tree', base_sha)
        record = dict(creating)
        if patch_meta is not None:
            baseline = candidate_digest(path, target='base', ref=base_sha)
            if baseline['candidate_head_sha'] != base_sha:
                raise BridgeError('worktree HEAD changed during patch creation')
            record.update(patch_meta, resume_count=0, patch_generation=0,
                          patch_pre_digest=baseline['candidate_digest'],
                          patch_pre_content_digest=baseline['content_digest'])
        check_patch_cancelled(cancel)
        record.update(state='active', status=initial_status)
        _atomic_replace_manifest(mp, record)
    except Exception:
        try:
            if add_started and not worktree_added:
                # Git may fail after creating the checkout. Without a successful add
                # we cannot claim it or its branch for destructive rollback.
                if not _worktree_missing(path) or pc.normalize_path_key(path) in registered_worktrees(repo):
                    raise BridgeError('incomplete worktree add')
            if worktree_added:
                import jobs
                # Dispatch callers already hold the lock and supply their Host observation.
                with jobs.dispatch_locked() if active_host_present is None else contextlib.nullcontext():
                    if active_host_present is None:
                        active_host_present = jobs.active_host_job_for_repo(repo)[0] is not None
                    _rollback_unused_allocation_locked(repo, creating, expected_state='creating',
                                                       active_host_present=active_host_present,
                                                       raw_scan_failed=raw_scan_failed)
            else:
                _atomic_replace_manifest(mp, dict(_without_patch_lease(record), state='create_failed', status='idle'))
        except Exception as rollback:
            raise BridgeError('worktree creation failed and rollback incomplete; '
                              'reconcile ownership manifest before reuse') from rollback
        raise
    return record


def _verify_unused_checkout(repo, path, record, *, allow_baseline=False, skip_raw=False):
    verify_registered_branch(repo, path, record['branch_name'])
    base = record['base_sha']
    if git(path, 'rev-parse', '--verify', 'HEAD') != base:
        raise BridgeError('allocation HEAD changed; rollback refused')
    git(path, 'diff', '--no-ext-diff', '--cached', '--quiet')
    with pc.open_pinned_dir(path) as pin:
        marker = pin.lstat('.git')
        if not stat.S_ISREG(marker.st_mode) or getattr(marker, 'st_file_attributes', 0) & pc._REPARSE:
            raise BridgeError('invalid allocation Git marker')
        if not record['checkout']:
            if pin.listdir(max_entries=2) != ['.git']:
                raise BridgeError('unused allocation contains unexpected files')
            return
    _assert_clean_index_flags(path)
    git(path, 'diff', '--no-ext-diff', '--quiet', 'HEAD')
    if (git(path, 'status', '--porcelain', '--untracked-files=all', '--ignored', '--ignore-submodules=none')
            or (not skip_raw and _base_tree_raw_drifts(path, base, baseline_digests=None if allow_baseline else {}))):
        raise BridgeError('checkout changed; rollback refused')


def _rollback_unused_allocation_locked(repo, record, *, expected_state='active',
                                       active_host_present=False, already_leased=False,
                                       raw_scan_failed=False, explicit_cleanup=False, before_remove=None):
    """Caller holds dispatch. Take leases before inspecting job receipts or removing anything."""
    import jobs
    path = Path(record['worktree_path'])
    name = branch(record['branch_name'])
    base = record['base_sha']
    _reject_symlink_components(path)
    if (expected_state not in ('creating', 'active', 'removing') or record.get('state') != expected_state
            or not pc.is_abs_path(path) or str(path.resolve()) != record['worktree_path']
            or not _matches_repo(record, repo) or pc.paths_equal(path, repo)
            or not re.fullmatch('[a-f0-9]{16}', record.get('run_id', ''))
            or path.name != 'ai-bridge-' + record['run_id'] or not re.fullmatch('[a-f0-9]{40}', base)
            or record.get('status') != ('creating' if expected_state == 'creating' else 'idle')
            or type(record.get('checkout')) is not bool
            or type(record.get('resume_count', 0)) is not int or record.get('resume_count', 0) != 0
            or record.get('snapshot_refs', []) != [] or record.get('snapshot_oids')
            or (expected_state == 'removing' and record.get('allocation_unused_rollback_pending') is not True)):
        raise BridgeError('not an unused worktree allocation')
    mp = manifest_path(path, create=False)
    unpublished = record['checkout'] and (expected_state == 'creating' or (
        record.get('allocation_unused_rollback_pending') is True and record.get('checkout_never_published') is True))
    unverified = record.get('checkout_raw_limit_exceeded') is True
    if unverified and not explicit_cleanup:
        raise BridgeError('failed allocation requires explicit cleanup')

    def validate():
        if mp is None or _read_manifest_file(mp) != record:
            raise BridgeError('allocation ownership changed')
        if unpublished:
            return
        try:
            _checkout_sidecar_path(mp).lstat()
        except FileNotFoundError:
            return
        else:
            raise BridgeError('allocation has a checkout baseline')

    with contextlib.ExitStack() as leases:
        if not already_leased:
            if expected_state == 'creating':
                validate()
                leases.enter_context(hold_ancestor_leases(path.parent))
                leases.enter_context(hold_lease(path, exclusive=True, nonblocking=True))
            else:
                leases.enter_context(hold_ancestor_leases(path))
        validate()
        if _nested_owned_worktree(path) or jobs._readonly_active_job_for_worktree(str(path)):
            raise BridgeError('allocation contains nested worktrees or has active jobs')
        if _owned_snapshot_refs_in_git(repo, _snapshot_key(record)):
            raise BridgeError('allocation has snapshot refs; rollback refused')
        present = not _worktree_missing(path)
        if present:
            identity = path.lstat()
            # Only synchronous creation rollback can assume no intervening edits.
            _verify_unused_checkout(repo, path, record, allow_baseline=unpublished,
                                    skip_raw=expected_state == 'creating' or unverified)
            if pc.IS_WINDOWS and _cleanup_inventory(path, record, False)[1]:
                raise BridgeError('unused allocation contains junctions')
            _verify_cleanup_root(path, identity)
        elif expected_state != 'removing' or pc.normalize_path_key(path) in registered_worktrees(repo):
            raise BridgeError('unexpected missing or still registered worktree')
        validate()
        record = _without_patch_lease(record)
        if unpublished:
            record['checkout_never_published'] = True
            if raw_scan_failed:
                record['checkout_raw_limit_exceeded'] = True
        if active_host_present:
            if expected_state != 'removing':
                _write_manifest(mp, dict(record, state='active', allocation_unused_rollback_pending=True))
            return
        if before_remove is not None:
            before_remove()
        if present:
            _write_manifest(mp, dict(record, state='removing', allocation_unused_rollback_pending=True))
            _verify_cleanup_root(path, identity)
            _remove_worktree(repo, path, name, False, identity)
        _delete_cleanup_branch(repo, name, False, base)
        removed = dict(record, state='removed', status='removed')
        removed.pop('allocation_unused_rollback_pending', None)
        _write_manifest(mp, removed)
        if unpublished:
            _unlink_checkout_sidecar(mp)


def _fresh_candidate_digest(path, base):
    """End-of-call verification must also be independent of any caller's outer scope."""
    observation = _observation.set(None)
    configs = _git_configs.set({})
    try:
        return candidate_digest(path, target='base', ref=base)
    finally:
        _git_configs.reset(configs)
        _observation.reset(observation)


def stats(record, list_offset=None, list_limit=None, *, verify_after=True):
    path = record['worktree_path']
    base = record['base_sha']
    active = _matching_observation(path, base)
    with (contextlib.nullcontext(active) if active else observe_worktree(path, base)) as obs:
        before = candidate_digest(path, target='base', ref=base)
        head = obs.head_sha
        commits = git(path, 'log', '--format=%H %s', base + '..' + head).splitlines()
        raw_files = _changed_files_bytes(path, base)
        files = [encode_path_json(p) for p in raw_files]
        ignored = ignored_new_entries(path)
        diff_stat = git(path, '-c', _FILE_MODE, 'diff', '--ignore-submodules=none', '--no-ext-diff', '--no-textconv', '--stat', base, '--')
        status_short = git(path, 'status', '--short')
    after = _fresh_candidate_digest(path, base) if verify_after else before
    if any(after[key] != before[key] for key in ('candidate_digest', 'content_digest')):
        raise BridgeError('worktree mutated while computing stats and digests; '
                          'content_digest_before=' + before['content_digest'] + '; '
                          'content_digest_after=' + after['content_digest'])
    offset = 0 if list_offset is None else list_offset
    paginated = (list_offset is not None) or (list_limit is not None)
    file_lim = MAX_REPORTED_FILES if list_limit is None else list_limit
    ign_lim = (MAX_REPORTED_FILES if paginated else MAX_IGNORED_REPORTED) if list_limit is None else list_limit
    files_page = files[offset:offset + file_lim]
    ign_page = ignored[offset:offset + ign_lim]
    result = {
        'head_sha': head, 'commits': commits, 'commits_since_base': commits,
        'diff_stat': diff_stat, 'status_short': status_short,
        'changed_files': files_page,
        'changed_files_count': len(files),
        'candidate_digest': after['candidate_digest'],
        'content_digest': after['content_digest'],
        'ignored_new_entries': ign_page,
        'ignored_new_count': len(ignored),
    }
    if len(files_page) < len(files):
        result['changed_files_truncated'] = True
    if len(ign_page) < len(ignored):
        result['ignored_new_entries_truncated'] = True
    allowed = record.get('allowed_paths')
    if allowed:
        oos = [encode_path_json(f) for f in raw_files if not path_in_allowed_bytes(f, allowed)]
        oos_page = oos[offset:offset + file_lim]
        result.update(
            allowed_paths=list(allowed),
            out_of_scope_files=oos_page,
            out_of_scope_count=len(oos),
            scope_ok=(len(oos) == 0),
        )
        if len(oos_page) < len(oos):
            result['out_of_scope_files_truncated'] = True
    return result


def _encode_manifest(record):
    if 'patch_token' in record:
        raise BridgeError('refusing to persist a patch token')
    encoded = json.dumps(record).encode('utf-8')
    if len(encoded) > MAX_STATE_BYTES:
        raise BridgeError('ownership manifest exceeds maximum size limit')
    return encoded


def _atomic_replace_manifest(mp, record):
    pc.atomic_write_bytes(mp, _encode_manifest(record))


def _write_manifest(mp, record):
    _atomic_replace_manifest(mp, record)
    # Ensure the companion 0-byte lease file exists so read-only candidate_inspect can hold LOCK_SH
    # via O_RDONLY with zero writes/creates.
    lp = mp.with_suffix('.lease.lock')
    if not lp.exists():
        try:
            with _open_lease(lp):
                pass
        except OSError:
            pass


def _reset_run_group(record):
    for key in ('unsettled_pgid', 'unsettled_job_name', 'unsettled_identity'):
        record.pop(key, None)


def _record_run_group(record, pgid, job_name, identity):
    if isinstance(pgid, int) and pgid > 1:
        if record.get('unsettled_pgid') not in (None, pgid):
            record.pop('unsettled_identity', None)
        record['unsettled_pgid'] = pgid
    if job_name is not None:
        record['unsettled_job_name'] = job_name
    if identity is not None:
        record['unsettled_identity'] = identity


def _restore_idle(record):
    record.update(state='active', status='idle')
    _reset_run_group(record)


def begin_run(worktree_path, job_name=None, identity=None):
    """Persist conservative 'in_use' state BEFORE spawning any subprocess; fails closed on write error."""
    path = _resolved(worktree_path)
    mp = manifest_path(path)
    if not mp.exists() or pc.is_reparse_point(mp):
        raise BridgeError('no ownership manifest; refusing to start subprocess')
    record = _read_json(mp, MAX_STATE_BYTES, owned=True)
    if record.get('status') == 'patching':
        raise BridgeError('worktree has an active patch lease')
    record['state'] = 'in_use'
    record['status'] = 'running'
    _reset_run_group(record)
    _record_run_group(record, None, job_name, identity)
    _write_manifest(mp, record)


def clear_run_pgid(worktree_path, job_name=None, identity=None):
    """Invalidate any prior process-group ID before spawning a new child while keeping manifest 'in_use'."""
    path = _resolved(worktree_path)
    mp = manifest_path(path)
    if not mp.exists() or pc.is_reparse_point(mp):
        raise BridgeError('no ownership manifest; refusing to spawn subprocess')
    record = _read_json(mp, MAX_STATE_BYTES, owned=True)
    if record.get('state') in ('in_use', 'unsettled'):
        _reset_run_group(record)
        _record_run_group(record, None, job_name, identity)
        _write_manifest(mp, record)


def record_run_pgid(worktree_path, pgid, job_name=None, identity=None):
    """Best-effort record of spawned process-group ID while manifest already holds conservative 'in_use'."""
    if not isinstance(pgid, int) or pgid <= 1:
        return
    try:
        path = _resolved(worktree_path)
        mp = manifest_path(path)
        if not mp.exists() or pc.is_reparse_point(mp):
            return
        record = _read_json(mp, MAX_STATE_BYTES, owned=True)
        if record.get('state') in ('in_use', 'unsettled'):
            _record_run_group(record, pgid, job_name, identity)
            _write_manifest(mp, record)
    except (OSError, BridgeError, ValueError):
        pass


def end_run(worktree_path, unsettled=False, pgid=None, job_name=None, identity=None):
    """Transition manifest out of 'in_use': restore 'active' ONLY when settled, else persist 'unsettled'."""
    path = _resolved(worktree_path)
    mp = manifest_path(path)
    if not mp.exists() or pc.is_reparse_point(mp):
        raise BridgeError('no ownership manifest')
    record = _read_json(mp, MAX_STATE_BYTES, owned=True)
    if record.get('status') == 'patching':
        raise BridgeError('worktree has an active patch lease')
    if unsettled:
        record['state'] = 'unsettled'
        record['status'] = 'unsettled'
        _record_run_group(record, pgid, job_name, identity)
    else:
        _restore_idle(record)
    _write_manifest(mp, record)


def mark_unsettled(worktree_path, pgid=None, job_name=None, identity=None):
    """Persist unsettled subprocess-group state on an owned worktree manifest to block cleanup."""
    end_run(worktree_path, unsettled=True, pgid=pgid, job_name=job_name, identity=identity)


def _assert_run_exited(record):
    pgid = record.get('unsettled_pgid')
    if not pc.IS_WINDOWS:
        if not isinstance(pgid, int) or pgid <= 1:
            raise BridgeError('worktree has unsettled or in_use state without verified pgid; manual reconciliation required')
        if _pgroup_live_members(pgid) != []:
            raise BridgeError('worktree has unsettled subprocess group (pgid ' + str(pgid) + '); confirm exit before cleanup')
        return

    name = record.get('unsettled_job_name')
    if not isinstance(name, str) or not re.fullmatch(r'Local\\ai-bridge-mcp-job-[0-9a-fA-F]{32}', name):
        raise BridgeError('worktree has unsettled subprocess group without a valid Windows Job name')
    group_state, _ = pc.query_job_object_pids(name)
    if group_state != 'dead':
        raise BridgeError('worktree has unsettled subprocess group; confirm Windows Job exit before cleanup')
    # An interrupted launch may have persisted the Job name alone.
    if pgid is not None:
        if type(pgid) is not int or pgid <= 1:
            raise BridgeError('worktree has unsettled subprocess group with invalid leader PID')
        state, current = pc.process_identity(pgid)
        saved = record.get('unsettled_identity')
        reused = state == 'alive' and isinstance(saved, dict) and isinstance(current, dict) and current != saved
        if state != 'dead' and not reused:
            raise BridgeError('worktree has unsettled subprocess group; confirm leader exit before cleanup')


def _worktree_missing(path):
    try:
        os.lstat(path)
    except FileNotFoundError:
        return True
    except OSError as exc:
        raise BridgeError('unable to inspect worktree path') from exc
    return False


def _branch_and_snapshots_absent(repo, name, record):
    """Check Git resources only after proving the worktree is missing and unregistered."""
    if git(repo, 'branch', '--list', '--', name):
        return False
    if _owned_snapshot_refs_in_git(repo, _snapshot_key(record)):
        return False
    refs = record.get('snapshot_refs', [])
    if not isinstance(refs, list):
        raise BridgeError('invalid snapshot refs')
    for ref in refs:
        validate_snapshot_ref(ref)
        for args in (('symbolic-ref', '--quiet'), ('rev-parse', '--verify', '--quiet', '--end-of-options')):
            probe = subprocess.run([_git_binary(), *_read_config_args(repo, args), '-C', str(repo), *args, ref],
                                   env=safe_git_env(), stdin=subprocess.DEVNULL,
                                   stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=30)
            if probe.returncode == 0:
                return False
            if probe.returncode != 1:
                raise BridgeError('unable to verify snapshot absence')
    # Legacy snapshots predate the OID map. Never relax metadata checks for surviving resources.
    if not refs or 'snapshot_oids' in record:
        validate_snapshot_metadata(record)
    return True


def _cleanup_inventory(path, record, merged_only):
    if not pc.IS_WINDOWS:
        return None, []
    base_sha = record.get('base_sha')
    if not isinstance(base_sha, str) or not re.fullmatch('[0-9a-f]{40}', base_sha):
        raise BridgeError('missing or invalid base_sha in ownership manifest')
    identity = path.lstat()
    index = _assert_clean_index_flags(path) if merged_only else None
    protected = _protected_tracked_paths(path, index_raw=index, base_sha=base_sha)
    junctions = _check_worktree_dirs(path, protected_paths=protected, cleanup=True)
    _verify_cleanup_root(path, identity)
    return identity, junctions


def _verify_cleanup_root(path, identity):
    _reject_symlink_components(path)
    if not os.path.samestat(path.lstat(), identity):
        raise BridgeError('worktree directory replaced during cleanup')


def _unbind_junctions(path, identity, junctions):
    if not junctions:
        return
    try:
        _verify_cleanup_root(path, identity)
        with pc.open_pinned_dir(path) as root:
            _verify_cleanup_root(path, identity)
            for parts in sorted(junctions, key=len, reverse=True):
                with contextlib.ExitStack() as stack:
                    parent = root
                    for component in parts[:-1]:
                        parent = stack.enter_context(parent.open_subdir(component))
                    parent.unbind_directory_junction(parts[-1])
    except OSError as exc:
        raise BridgeError('unable to safely unbind worktree junction') from exc


def _remove_worktree(repo, path, name, merged_only, identity):
    args = ('worktree', 'remove', *([] if merged_only else ['--force']), str(path))
    for delay in (0.05, 0.1, 0.2, 0.4, 0.75, None):
        if pc.IS_WINDOWS:
            _verify_cleanup_root(path, identity)
            verify_registered_branch(repo, path, name)
            # No reparse points are eligible at Git handoff, including on retries.
            _check_worktree_dirs(path, cleanup=True)
            _verify_cleanup_root(path, identity)
        try:
            git(repo, *args)
        except (_RemovalLockError, OSError) as exc:
            if (not pc.IS_WINDOWS or delay is None or
                    (not isinstance(exc, _RemovalLockError) and getattr(exc, 'winerror', None) not in (5, 32, 145))
                    or _worktree_missing(path)):
                raise
            time.sleep(delay)
            continue
        if not _worktree_missing(path) or pc.normalize_path_key(path) in registered_worktrees(repo):
            raise BridgeError('worktree removal incomplete; branch retained')
        return


def _delete_cleanup_branch(repo, name, merged_only, expected_head):
    # After a failed final manifest write the name may already have been reused.
    if git(repo, 'branch', '--list', '--', name):
        if git(repo, 'rev-parse', '--verify', 'refs/heads/' + name) != expected_head:
            raise BridgeError('cleanup branch changed; manual reconciliation required')
        git(repo, 'branch', '-d' if merged_only else '-D', '--', name)


def _without_patch_lease(record):
    idle = dict(record, status='idle')
    for key in ('patch_id', 'patch_token_hash', 'patch_started_epoch', 'patch_mode',
                'patch_pre_digest', 'patch_pre_content_digest'):
        idle.pop(key, None)
    return idle


def _verify_abandon_create(repo, record):
    """Check the original lease baseline, including on retry after interrupted removal."""
    path = Path(record['worktree_path'])
    base = record['base_sha']
    name = branch(record['branch_name'])
    if (record.get('patch_mode') != 'create' or record.get('resume_count') != 0
            or record.get('checkout') is not True or not _matches_repo(record, repo)
            or not thread_holds_exclusive_ancestor_lease(path) or pc.paths_equal(repo, path)
            or not re.fullmatch('ai-bridge-[a-f0-9]{16}', path.name) or _nested_owned_worktree(path)):
        raise BridgeError('invalid unused patch allocation')
    mp = manifest_path(path, create=False)
    if mp is None or _read_manifest_file(mp) != record:
        raise BridgeError('patch ownership changed')
    verify_snapshot_history(repo, record)
    entry = registered_worktrees(repo).get(pc.normalize_path_key(path))
    if not entry and record['state'] == 'removing' and _worktree_missing(path):
        return None
    if not entry or any(line == 'locked' or line.startswith('locked ') for line in entry.splitlines()):
        raise BridgeError('patch checkout missing or locked')
    identity = path.lstat()
    if pc.IS_WINDOWS and _cleanup_inventory(path, record, True)[1]:
        raise BridgeError('patch checkout contains junctions')
    _verify_unused_checkout(repo, path, record, allow_baseline=True)
    current = candidate_digest(path, target='base', ref=base)
    if (current['candidate_head_sha'] != base or current['candidate_digest'] != record.get('patch_pre_digest')
            or current['content_digest'] != record.get('patch_pre_content_digest')
            or ignored_new_entries(path) or _read_manifest_file(mp) != record):
        raise BridgeError('patch checkout or ownership changed')
    _verify_cleanup_root(path, identity)
    return identity


def _finish_abandon_create(repo, record, identity):
    path = Path(record['worktree_path'])
    name = record['branch_name']
    mp = manifest_path(path)
    if identity is not None:
        _verify_cleanup_root(path, identity)
        _remove_worktree(repo, path, name, True, identity)
    # The requested base need not be merged into repo HEAD. Delete only the
    # unused allocation ref, atomically checking its original OID.
    ref = 'refs/heads/' + name
    if git(repo, 'branch', '--list', '--', name):
        if any('branch ' + ref in entry.splitlines() for entry in registered_worktrees(repo).values()):
            raise BridgeError('patch branch is still in use')
        _assert_not_symbolic_ref(repo, ref)
        git(repo, 'update-ref', '--no-deref', '-d', ref, record['base_sha'])
    _write_manifest(mp, dict(_without_patch_lease(record), state='removed', status='removed'))
    _unlink_checkout_sidecar(mp)


def _abandon_unmodified_create_locked(repo, record):
    """Caller holds dispatch and the exclusive ancestor leases. Never discard uncertain edits."""
    import jobs
    if record.get('state') != 'active' or record.get('status') != 'patching':
        return False
    if jobs.active_host_job_for_repo(repo, include_pending=True)[0] is not None:
        return False
    try:
        identity = _verify_abandon_create(repo, record)
    except (BridgeError, OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError):
        return False
    # Retain the baseline for recovery until both checkout and branch are gone.
    removing = dict(record, state='removing', status='removing')
    _write_manifest(manifest_path(record['worktree_path']), removing)
    _finish_abandon_create(repo, removing, identity)
    return True


def cleanup(repo_path, worktree_path, branch_name, allow_active_job=False, exclude_job_id=None, merged_only=False,
            *, before_remove=None):
    depth()
    if type(merged_only) is not bool:
        raise BridgeError('merged_only must be a boolean')
    repo = repository(repo_path)
    name = branch(branch_name)
    if not isinstance(worktree_path, str) or not pc.is_abs_path(worktree_path):
        raise BridgeError('worktree_path must be absolute')
    raw = Path(worktree_path)
    _reject_symlink_components(raw)
    path = raw.resolve()
    if not pc.normalize_path_key(path.name).startswith('ai-bridge-') or pc.paths_equal(path, repo):
        raise BridgeError('cleanup only accepts owned ai-bridge- worktrees')
    mp = manifest_path(path)

    def read_owned():
        record = _read_manifest_file(mp)
        if record is None:
            raise BridgeError('no ownership manifest; cleanup refused')
        if (not _matches_repo(record, repo)
                or not _matches_path(record.get('worktree_path'), path) or record.get('branch_name') != name):
            raise BridgeError('ownership manifest mismatch')
        if record.get('state') == 'active' and record.get('status') == 'patching':
            if merged_only or not _worktree_missing(path):
                raise BridgeError('worktree has an active patch lease; seal or abandon patch before cleanup')
        return record

    record = read_owned()
    if record.get('state') in ('cleaned', 'removed'):
        return {'ok': True, 'cleaned': True, 'already_clean': True}
    if record.get('state') not in ('active', 'unsettled', 'in_use', 'removing'):
        raise BridgeError('worktree not active; manual reconciliation required')
    import jobs as jobs_mod
    missing = record['state'] == 'active' and _worktree_missing(path)
    with contextlib.ExitStack() as stack:
        # Keep host publication serialized with removal, even for disjoint siblings.
        stack.enter_context(jobs_mod.dispatch_locked())
        stack.enter_context(hold_ancestor_leases(path, missing_target=missing))
        host_id, host = jobs_mod.active_host_job_for_repo(repo, exclude_job_id=None if missing else exclude_job_id)
        if host_id:
            if host['status'] in jobs_mod.TERMINAL:
                raise BridgeError('pending host recovery for job ' + host_id + ' blocks cleanup')
            raise BridgeError('repository has active or unsettled host job ' + host_id +
                              '; wait for landing/verify to settle before cleanup')
        _reject_symlink_components(raw)
        record = read_owned()
        if record.get('allocation_unused_rollback_pending'):
            if merged_only:
                raise BridgeError('failed allocation requires cleanup with merged_only=false')
            _rollback_unused_allocation_locked(repo, record, expected_state=record['state'],
                                               already_leased=True, explicit_cleanup=True, before_remove=before_remove)
            return dict(ok=True, cleaned=True, worktree_path=str(path), branch_name=name)
        recovering = record.get('state') in ('unsettled', 'in_use')
        if recovering:
            _assert_run_exited(record)
        elif record.get('state') not in ('active', 'removing'):
            raise BridgeError('worktree not active; manual reconciliation required')
        if missing and jobs_mod._readonly_active_job_for_worktree(str(path), candidate_only=True, repo_path=repo):
            raise BridgeError('missing worktree has an active or unsettled job')
        # Preserve the manifest until status drains any deferred release or rollback.
        active = jobs_mod.active_job_for_worktree(
            str(path), exclude_job_id=None if missing else exclude_job_id, reject_pending_recovery=True)
        if active:
            raise BridgeError('worktree has active or unsettled job ' + active + '; cancel and settle first')
        if recovering:
            _restore_idle(record)
        if record['state'] == 'removing':
            if record.get('patch_mode') == 'create':
                identity = _verify_abandon_create(repo, record)
                if before_remove is not None:
                    before_remove()
                _finish_abandon_create(repo, record, identity)
                return dict(ok=True, cleaned=True, worktree_path=str(path), branch_name=name)
            previous = record.get('cleanup_merged_only', merged_only)
            if type(previous) is not bool:
                raise BridgeError('invalid cleanup mode in ownership manifest')
            merged_only = previous or merged_only
        nested_owned = _nested_owned_worktree(path)
        if nested_owned:
            raise BridgeError('worktree contains nested owned worktree ' + nested_owned + '; clean inner worktree first')
        entry = registered_worktrees(repo).get(pc.normalize_path_key(path))
        if missing:
            if (record['state'] != 'active' or merged_only or entry or not _worktree_missing(path)
                    or not _branch_and_snapshots_absent(repo, name, record)):
                raise BridgeError('worktree missing or not registered in git; unable to confirm complete removal')
            if before_remove is not None:
                before_remove()
            cleaned = _without_patch_lease(record)
            cleaned.update(state='removed', status='removed')
            _write_manifest(mp, cleaned)
            _unlink_checkout_sidecar(mp)
            return {'ok': True, 'cleaned': True, 'worktree_path': str(path), 'branch_name': name}
        if not entry and record['state'] != 'removing':
            raise BridgeError('worktree not registered in git (may have already been removed by host; '
                              'use git worktree prune / git branch -d to finish cleanup)')
        if entry and 'branch refs/heads/' + name not in entry.splitlines():
            raise BridgeError('worktree branch identity mismatch (detached HEAD or switched branch; '
                              'verify branch before manual removal)')
        present = not _worktree_missing(path)
        if not entry and present:
            raise BridgeError('unregistered worktree directory remains; manual reconciliation required')
        if entry and not present:
            raise BridgeError('registered worktree directory missing; manual reconciliation required')
        if entry and any(line == 'locked' or line.startswith('locked ') for line in entry.splitlines()):
            raise BridgeError('registered worktree is locked')
        identity, junctions = None, []
        cleanup_head = None
        if present or git(repo, 'branch', '--list', '--', name):
            cleanup_head = git(repo, 'rev-parse', '--verify', 'refs/heads/' + name)
            if record['state'] == 'removing' and record.get('cleanup_head', cleanup_head) != cleanup_head:
                raise BridgeError('cleanup branch changed; manual reconciliation required')
        if present:
            verify_registered_branch(repo, path, name)
            identity, junctions = _cleanup_inventory(path, record, merged_only)
        if merged_only:
            if record.get('state') == 'active' and not recovering:
                owned_manifest(repo, str(path))
            if present:
                if not pc.IS_WINDOWS:
                    _assert_clean_index_flags(path)
                if git(path, 'status', '--porcelain', '--untracked-files=all', '--ignore-submodules=none'):
                    raise BridgeError('merged_only cleanup requires a clean working tree')
            if cleanup_head is not None:
                try:
                    current = git(repo, 'symbolic-ref', '-q', 'HEAD')
                except BridgeError:
                    current = None  # A detached repository HEAD can still contain the branch.
                if current == 'refs/heads/' + name:
                    raise BridgeError('cannot clean the branch currently used by repo HEAD')
                try:
                    git(repo, 'merge-base', '--is-ancestor', 'refs/heads/' + name, 'HEAD')
                except BridgeError as exc:
                    raise BridgeError('candidate branch is not merged into repo HEAD') from exc
        removed_refs, oids, pending = _validate_cleanup_snapshots(repo, record)
        removing = dict(record, state='removing', status='removing',
                        cleanup_merged_only=merged_only, cleanup_head=cleanup_head)
        _encode_manifest(removing)

        # Phase 2. Every destructive step is recoverable from this durable intent.
        if before_remove is not None:
            before_remove()
        _write_manifest(mp, removing)
        _unbind_junctions(path, identity, junctions)
        _delete_cleanup_snapshots(repo, pending, oids)
        if entry:
            _remove_worktree(repo, path, name, merged_only, identity)
        _delete_cleanup_branch(repo, name, merged_only, cleanup_head)
        record.pop('cleanup_head', None)
        record.pop('cleanup_merged_only', None)
        record.update(state='removed', status='removed')
        _write_manifest(mp, record)
        _unlink_checkout_sidecar(mp)
        result = {'ok': True, 'cleaned': True, 'worktree_path': str(path), 'branch_name': name}
        if merged_only:
            result.update(merged_only=True, removed_snapshot_refs=removed_refs)
        return result


_ABSENT = (b'000000', b'')
_REVIEW_DIFF = ('--no-ext-diff', '--no-textconv', '--no-color', '--no-renames',
                '--ignore-submodules=none', '--no-abbrev', '--raw', '-z')
_EMPTY_TREE = '4b825dc642cb6eb9a060e54bf8d69288fbee4904'
_RECOVERY_ERROR = ('snapshot working-tree raw bytes cannot be losslessly reconstructed; '
                   'run a primary review')
_SENSITIVE_PATH_ERROR = 'mandatory review evidence refuses sensitive credential path'
_SENSITIVE_DIRS = frozenset({'.ssh', '.aws', '.gnupg', '.kube', '.docker', '.secrets', 'secrets'})
_SENSITIVE_NAMES = frozenset({
    '.env', '.envrc', '.netrc', '.npmrc', '.pypirc', '.pgpass', '.htpasswd', '.dockercfg',
    '.git-credentials', 'id_rsa', 'id_dsa', 'id_ecdsa', 'id_ed25519', 'credentials', 'kubeconfig',
    'auth.json', 'secrets.json', 'secrets.yaml', 'secrets.yml', 'secrets.toml',
})
_SENSITIVE_SUFFIXES = ('.pem', '.key', '.p8', '.p12', '.pfx', '.ppk', '.jks', '.keystore', '.kdbx',
                       '.secret', '.secrets', '.env', '.credentials', '.token', '.kubeconfig')
_SENSITIVE_PREFIXES = ('.env.', '.env-', '.env_', 'id_rsa.', 'id_dsa.', 'id_ecdsa.', 'id_ed25519.')
_SENSITIVE_JSON_SUBSTRINGS = (
    'credential', 'service-account', 'service_account', 'serviceaccount',
    'client_secret', 'client-secret', 'kubeconfig',
)
_NON_CREDENTIAL_SOURCE_EXTS = (
    '.py', '.pyi', '.java', '.kt', '.kts', '.scala', '.groovy',
    '.js', '.jsx', '.mjs', '.cjs', '.ts', '.tsx', '.mts', '.cts',
    '.go', '.rs', '.c', '.h', '.cc', '.cpp', '.cxx', '.hpp', '.hh',
    '.cs', '.fs', '.rb', '.php', '.swift', '.m', '.mm', '.dart', '.lua',
    '.pl', '.pm', '.r', '.jl', '.ex', '.exs', '.erl', '.clj', '.cljs',
    '.hs', '.ml', '.mli', '.zig', '.nim', '.v', '.sv', '.vhd',
    '.sql', '.graphql', '.gql', '.proto', '.thrift', '.avsc',
    '.sh', '.bash', '.zsh', '.fish', '.ps1', '.psm1', '.psd1', '.bat', '.cmd',
    '.md', '.markdown', '.rst', '.adoc', '.html', '.htm', '.css', '.scss', '.sass', '.less',
    '.vue', '.svelte', '.astro',
)


def is_sensitive_path(path):
    """Return True for credential-bearing paths excluded from automated prompt inclusion."""
    if isinstance(path, (bytes, bytearray)):
        name = path.decode('utf-8', 'replace')
    else:
        name = str(path)
        if name.startswith('non-utf8:hex:'):
            try:
                name = bytes.fromhex(name[13:]).decode('utf-8', 'replace')
            except ValueError:
                return True
    parts = [part.lower() for part in name.replace('\\', '/').split('/') if part]
    if not parts:
        return True
    if any(part in _SENSITIVE_DIRS for part in parts[:-1]):
        return True
    base = parts[-1]
    return (base in _SENSITIVE_NAMES
            or base.startswith(_SENSITIVE_PREFIXES)
            or base.endswith(_SENSITIVE_SUFFIXES)
            or (base.endswith('.json') and any(token in base for token in _SENSITIVE_JSON_SUBSTRINGS))
            or (not base.endswith(_NON_CREDENTIAL_SOURCE_EXTS)
                and ('credential' in base
                     or 'kubeconfig' in base
                     or base == 'secrets'
                     or base.startswith(('secrets.', 'secrets-', 'secrets_'))
                     or any(sep in base for sep in ('.secrets.', '-secrets.', '_secrets.')))))


def _review_changes(root, old, new=None):
    args = (('diff-tree', '-r', '--no-commit-id', *_REVIEW_DIFF, old, new, '--')
            if new else ('diff-index', '--cached', *_REVIEW_DIFF, old, '--'))
    rows = iter(_git_bytes(root, args).split(b'\0'))
    changes = {}
    for meta in rows:
        if not meta:
            break
        before, after, a, b, status = meta[1:].split()
        path = next(rows)
        if not meta.startswith(b':') or status not in (b'A', b'D', b'M', b'T') or not path:
            raise ReviewEvidenceError('unsupported Git change')
        changes[path] = ((before, a), (after, b))
    return changes


def _review_entries(raw, *, index=False):
    entries = {}
    for row in raw.split(b'\0'):
        if row:
            meta, path = row.split(b'\t', 1)
            mode, a, b = meta.split()
            if index and b != b'0':
                raise ReviewEvidenceError('unmerged index')
            entries[path] = (mode, a if index else b)
    return entries


def _review_blob(root, entry, text_cap=None):
    mode, oid = entry
    if mode == b'000000':
        return mode, b''
    if mode not in (b'100644', b'100755', b'120000'):
        raise ReviewEvidenceError('unsupported Git mode or gitlink')
    if not re.fullmatch(rb'[0-9a-f]{40}', oid):
        raise ReviewEvidenceError('invalid review blob ID')
    return mode, _git_bytes(root, ['cat-file', '--batch'], blob_oid=oid,
                            text_cap=text_cap if mode != b'120000' else None)


def _snapshot_review_blob(root, entry, fingerprint, text_cap):
    if fingerprint in (None, 'missing', 'dir'):
        return b'000000', b''
    try:
        if entry:
            mode, blob = _review_blob(root, entry, text_cap)
            if mode == b'120000':
                if _raw_nonfile_value('symlink', blob) == fingerprint:
                    return mode, blob
            elif fingerprint.startswith('file:'):
                _, executable, digest = fingerprint.split(':')
                mode = {'0': b'100644', '1': b'100755'}[executable]
                if _binary_summary(blob).sha256 == digest:
                    return mode, blob
                if isinstance(blob, _BinarySummary):
                    raise ReviewEvidenceError(_RECOVERY_ERROR)
                for mixed in (False, True):
                    if mixed and b'\r\n' not in blob:
                        break
                    recovered = (re.sub(rb'(?<!\r)\n', b'\r\n', blob) if mixed
                                 else blob.replace(b'\n', b'\r\n'))
                    if hashlib.sha256(recovered).hexdigest() == digest:
                        return mode, recovered
    except ReviewEvidenceError:
        raise
    except (BridgeError, ValueError, KeyError):
        pass
    raise ReviewEvidenceError(_RECOVERY_ERROR)


def _live_review_blob(root, path, dirs, obs, expected, text_cap):
    with _digest_entry(root, path, dirs, obs.index_modes, allow_missing=True) as (kind, data, size, mode):
        if kind == 'file':
            if size > _review_limit.get() or mode not in (b'100644', b'100755'):
                raise ReviewEvidenceError('unsupported or oversized working-tree file')
            with os.fdopen(data, 'rb', closefd=False) as stream:
                raw = _read_review_bytes(stream, size, text_cap)
            summary = _binary_summary(raw)
            actual = ('file:1:' if mode == b'100755' else 'file:0:') + summary.sha256
            if summary.size != size:
                raise ReviewEvidenceError('working-tree size changed during review')
        elif kind == 'symlink':
            raw = data
            actual = _raw_nonfile_value(kind, raw)
        elif kind in ('missing', 'dir'):
            actual, mode, raw = kind, b'000000', b''
        else:
            raise ReviewEvidenceError('unsupported special file')
        if expected is None and kind == 'dir':
            return _ABSENT
        if actual != (expected or 'missing'):
            raise ReviewEvidenceError('working tree changed during review')
        return mode, raw


def _binary_summary(raw):
    if isinstance(raw, _BinarySummary):
        return raw
    return _BinarySummary(len(raw), hashlib.sha256(raw).hexdigest())


def _review_text(raw):
    if isinstance(raw, _BinarySummary):
        return 'binary', None
    if len(raw) % 2 == 0 and not raw.startswith(b'\xff\xfe\x00\x00'):
        for bom, encoding in ((b'\xff\xfe', 'utf-16-le'), (b'\xfe\xff', 'utf-16-be')):
            if raw.startswith(bom):
                with contextlib.suppress(UnicodeError):
                    text = raw[2:].decode(encoding)
                    if '\0' not in text and bom + text.encode(encoding) == raw:
                        return encoding + '-bom', text
    if b'\0' not in raw:
        with contextlib.suppress(UnicodeError):
            return 'utf-8', raw.decode('utf-8')
    return 'binary', None


def _review_window(left, right, remaining):
    # Only LF separates lines. Keep CR and the final LF in the comparison.
    start = prefix = 0
    while True:
        if (prefix & 255) == 0:
            _check_review_control()
        end = left.find('\n', start) + 1
        if not end or not right.startswith(left[start:end], start):
            break
        start = end
        prefix += 1
    a, b = len(left), len(right)
    suffix = 0
    while a > start and b > start:
        if (suffix & 255) == 0:
            _check_review_control()
        i = left.rfind('\n', start, a - 1) + 1 or start
        j = right.rfind('\n', start, b - 1) + 1 or start
        if left[i:a] != right[j:b]:
            break
        a, b = i, j
        suffix += 1
    for _ in range(min(prefix, 3)):
        start = left.rfind('\n', 0, start - 1) + 1
        prefix -= 1
    for _ in range(min(suffix, 3)):
        a = left.find('\n', a) + 1 or len(left)
        b = right.find('\n', b) + 1 or len(right)

    # Bound permutations too, before allocating one object per line.
    limit = min(100000, max(1024, remaining))
    if left and right and left.count('\n', start, a) + right.count('\n', start, b) > limit:
        raise ReviewEvidenceError('mandatory review evidence exceeds max_bytes')
    _check_review_control()
    old, new = (re.findall(r'[^\n]*\n|[^\n]+\Z', text[start:end])
                for text, end in ((left, a), (right, b)))
    counts = Counter(old)
    counts.subtract(new)
    unmatched = 0
    for idx, (line, count) in enumerate(counts.items()):
        if (idx & 255) == 0:
            _check_review_control()
        unmatched += abs(count) * (len(line.encode('utf-8')) + 1)
        if unmatched > remaining:
            raise ReviewEvidenceError('mandatory review evidence exceeds max_bytes')
    return old, new, prefix


def _review_range(start, stop, offset):
    count = stop - start
    first = offset + start + (count != 0)
    return str(first) if count == 1 else f'{first},{count}'


class _ControlledMatcher(difflib.SequenceMatcher):
    def find_longest_match(self, alo=0, ahi=None, blo=0, bhi=None):
        _check_review_control()
        a, b, b2j, isbjunk = self.a, self.b, self.b2j, self.bjunk.__contains__
        if ahi is None:
            ahi = len(a)
        if bhi is None:
            bhi = len(b)
        besti, bestj, bestsize = alo, blo, 0
        j2len = {}
        nothing = []
        for idx, i in enumerate(range(alo, ahi)):
            if (idx & 255) == 0:
                _check_review_control()
            j2lenget = j2len.get
            newj2len = {}
            for j in b2j.get(a[i], nothing):
                if j < blo:
                    continue
                if j >= bhi:
                    break
                k = newj2len[j] = j2lenget(j - 1, 0) + 1
                if k > bestsize:
                    besti, bestj, bestsize = i - k + 1, j - k + 1, k
            j2len = newj2len
        while besti > alo and bestj > blo and not isbjunk(b[bestj - 1]) and a[besti - 1] == b[bestj - 1]:
            besti, bestj, bestsize = besti - 1, bestj - 1, bestsize + 1
        while besti + bestsize < ahi and bestj + bestsize < bhi and not isbjunk(b[bestj + bestsize]) and a[besti + bestsize] == b[bestj + bestsize]:
            bestsize += 1
        while besti > alo and bestj > blo and isbjunk(b[bestj - 1]) and a[besti - 1] == b[bestj - 1]:
            besti, bestj, bestsize = besti - 1, bestj - 1, bestsize + 1
        while besti + bestsize < ahi and bestj + bestsize < bhi and isbjunk(b[bestj + bestsize]) and a[besti + bestsize] == b[bestj + bestsize]:
            bestsize += 1
        return difflib.Match(besti, bestj, bestsize)


def _review_matcher(old, new):
    if _review_control.get() is None:
        return difflib.SequenceMatcher(None, old, new)
    return _ControlledMatcher(None, old, new)


def _review_diff(left, right, quoted, remaining):
    old, new, offset = _review_window(left, right, remaining)
    yield '--- ' + quoted
    yield '+++ ' + quoted
    for group in _review_matcher(old, new).get_grouped_opcodes(3):
        _check_review_control()
        before = _review_range(group[0][1], group[-1][2], offset)
        after = _review_range(group[0][3], group[-1][4], offset)
        yield f'@@ -{before} +{after} @@'
        for tag, i, j, k, l in group:
            if tag == 'equal':
                yield from (' ' + line for line in old[i:j])
            if tag in ('replace', 'delete'):
                yield from ('-' + line for line in old[i:j])
            if tag in ('replace', 'insert'):
                yield from ('+' + line for line in new[k:l])


class _ReviewPacket:
    def __init__(self, limit):
        self.remaining = limit
        self.parts = []
        self.paths = set()
        self.layers = []
        self.binary = 0
        self.nonce = uuid.uuid4().hex
        self.emit('BEGIN UNTRUSTED REVIEW DATA ' + self.nonce)

    def emit(self, line):
        self.remaining -= len(line.encode('utf-8')) + 1
        if self.remaining < 0:
            raise ReviewEvidenceError('mandatory review evidence exceeds max_bytes')
        self.parts.append(line + '\n')

    def layer(self, name):
        self.layers.append(name)
        self.emit('LAYER ' + name + ' ' + self.nonce)

    def text_cap(self, whole):
        # Allow small changes in moderately large files. Full additions and
        # deletions must fit even after decoding a UTF-16 BOM and ASCII text.
        return 2 * self.remaining + 2 if whole else max(4 * 1024 * 1024, 4 * self.remaining + 2)

    def change(self, path, before, after):
        if is_sensitive_path(path):
            raise ReviewEvidenceError(_SENSITIVE_PATH_ERROR)
        self.paths.add(path)
        quoted = json.dumps(encode_path_json(path), ensure_ascii=True)
        old, a = before
        new, b = after
        status = 'A' if old == b'000000' else 'D' if new == b'000000' else 'M'
        self.emit(f'path={quoted} status={status} mode={old.decode()} -> {new.decode()}')
        for side, mode, raw in (('old', old, a), ('new', new, b)):
            if mode == b'120000':
                self.emit(f'{side}_symlink=' + json.dumps(encode_path_json(raw), ensure_ascii=True))
        enc_a, left = ('symlink', '') if old == b'120000' else _review_text(a)
        enc_b, right = ('symlink', '') if new == b'120000' else _review_text(b)
        if left is None or right is None:
            self.binary += 1
            sa, sb = _binary_summary(a), _binary_summary(b)
            self.emit(f'binary=true old_size={sa.size} new_size={sb.size} '
                      f'old_sha256={sa.sha256} new_sha256={sb.sha256}')
            if left is None and right is not None and new not in (b'000000', b'120000'):
                self.emit(f'transition=binary-to-text new_encoding={enc_b}')
                left = ''
            elif right is None and left is not None and old not in (b'000000', b'120000'):
                self.emit(f'transition=text-to-binary old_encoding={enc_a}')
                right = ''
            else:
                return
        else:
            self.emit(f'encoding={enc_a} -> {enc_b}')
        if left == right:
            return
        if abs(len(left) - len(right)) > self.remaining:
            raise ReviewEvidenceError('mandatory review evidence exceeds max_bytes')
        diff = _review_diff(left, right, quoted, self.remaining)
        for i, line in enumerate(diff):
            if i < 2 or line.startswith('@@'):
                self.emit(line)
            elif line.endswith('\n'):
                self.emit(line[:-1].replace('\r', r'\r'))
            else:
                self.emit(line.replace('\r', r'\r'))
                self.emit(r'\ No newline at end of file')

    def result(self, root, prefix):
        self.emit('END UNTRUSTED REVIEW DATA ' + self.nonce)
        text = ''.join(self.parts)
        return dict(evidence_text=text, evidence_bytes=len(text.encode('utf-8')),
                    git_root=str(root), cwd_rel=prefix, changed_paths=sorted(map(encode_path_json, self.paths)),
                    file_count=len(self.paths), binary_count=self.binary, layers=self.layers)


def _review_scope(prefix, paths):
    if not prefix:
        return
    folder = os.fsencode(prefix)
    if pc.IS_WINDOWS:
        folder = prefix.lower().encode()
    for path in paths:
        name = path.decode().lower().encode() if pc.IS_WINDOWS else path
        if name != folder and not name.startswith(folder + b'/'):
            raise ReviewEvidenceError('mandatory changes exist outside cwd; '
                                      'pass the repository/worktree root as cwd')


def _review_pairs(packet, root, changes):
    for path, (old, new) in sorted(changes.items()):
        _check_review_control()
        if is_sensitive_path(path):
            raise ReviewEvidenceError(_SENSITIVE_PATH_ERROR)
        text_cap = packet.text_cap(_ABSENT[0] in (old[0], new[0]))
        packet.change(path, _review_blob(root, old, text_cap), _review_blob(root, new, text_cap))


def _review_commit(packet, root, prefix, sha):
    raw = _git_bytes(root, ['cat-file', 'commit', sha], limit=min(packet.remaining, _review_limit.get()))
    headers, message = raw.split(b'\n\n', 1)
    parents = [row[7:].decode('ascii') for row in headers.split(b'\n') if row.startswith(b'parent ')]
    if any(not re.fullmatch('[0-9a-f]{40}', parent) for parent in parents):
        raise ReviewEvidenceError('invalid commit parent')
    author = next(row for row in headers.split(b'\n') if row.startswith(b'author '))
    changes = _review_changes(root, parents[0] if parents else _EMPTY_TREE, sha)
    _review_scope(prefix, changes)
    packet.layer('committed')
    packet.emit(f'commit {sha} parents={" ".join(parents)}')
    packet.emit('author/date=' + json.dumps(encode_path_json(author[7:])))
    packet.emit('BEGIN UNTRUSTED COMMIT MESSAGE ' + packet.nonce)
    packet.emit(json.dumps(encode_path_json(message)))
    packet.emit('END UNTRUSTED COMMIT MESSAGE ' + packet.nonce)
    _review_pairs(packet, root, changes)


def _review_history(packet, root, start, head):
    packet.layer('committed')
    packet.emit(f'commits {start}..{head}')
    if start == head:
        return
    behind = _git_bytes(root, ['rev-list', '-1', start, '--not', head, '--'])
    if behind:
        packet.emit('non-ancestor base / rewritten history')
    summary = _git_bytes(root, ['log', '--no-patch', '--no-show-signature', '--no-color', '--format=%H %s',
                                start + '..' + head, '--'], limit=min(packet.remaining, _review_limit.get()))
    packet.emit('BEGIN UNTRUSTED COMMIT SUMMARIES ' + packet.nonce)
    for line in summary.splitlines():
        packet.emit(json.dumps(encode_path_json(line)))
    packet.emit('END UNTRUSTED COMMIT SUMMARIES ' + packet.nonce)


def _advanced_checkout(root, head, base, index):
    """Carry clean bytes across commits only for unchanged tree and index entries."""
    mp = manifest_path(root, create=False)
    record = _read_manifest_file(mp) if mp else None
    original = (record or {}).get('base_sha')
    if original == head or not re.fullmatch('[0-9a-f]{40}', original or ''):
        return {}
    digests = _load_checkout_raw_digests(root, original)
    if not digests:
        return {}
    initial = _review_entries(_git_bytes(root, ['ls-tree', '-r', '-z', original]))
    return {path: digests[encode_path_json(path)] for path, entry in initial.items()
            if entry == base.get(path) == index.get(path) and encode_path_json(path) in digests}


def _review_live(packet, root, prefix, obs, target, snapshot, oid, pre_head):
    head = obs.head_sha
    delta = snapshot is not None
    if delta:
        cache = {}
        _, names, _ = _live_delta_bytes(root, snapshot, expected_oid=oid, pre_head=pre_head,
                                        snapshot_cache=cache)
        idx_parent, raw_a, bound = cache[oid]
        if pre_head != bound:
            raise ReviewEvidenceError('snapshot HEAD binding mismatch')
        live = obs.raw_manifest
        changed = _diff_raw_manifests(raw_a, live)
        absent = (None, 'missing', 'dir')
        both_absent = {p for p in changed if raw_a.get(p) in absent and live.get(p) in absent}
        working = changed - both_absent
        start = pre_head
    else:
        idx_parent = head
        start = obs.base_sha if target == 'base' else head
        drifts = obs.base_raw_drifts.copy()
        live = obs.raw_manifest
        if any(live[p] != fp for p, (fp, _) in obs._base_live_entries.items() if p in live):
            raise ReviewEvidenceError('working tree changed during review')
        index = _review_entries(obs.state.staged, index=True)
        base = _review_entries(obs.state.base)
        base_checkout = _load_checkout_raw_digests(root, obs.base_sha)
        checkout = {}
        if target == 'uncommitted' and obs.base_sha == head:
            checkout = _advanced_checkout(root, head, base, index)
            for path, fp in checkout.items():
                if live.get(path) == 'file:' + fp:
                    drifts.discard(path)
                else:
                    drifts.add(path)
        # Clean checkout fingerprints apply only while the index still names
        # the same blob and mode. Compare every other entry against the index.
        working = {p for p in live if p in drifts or index.get(p) != base.get(p) or p not in index}
        _review_scope(prefix, (p for p in working if p not in index or index[p] == base.get(p)))

    committed = _review_changes(root, start, head) if start != head else {}
    staged = _review_changes(root, idx_parent)
    _review_scope(prefix, committed)
    _review_scope(prefix, staged)
    if delta:
        if set(names) != working | both_absent | staged.keys() | committed.keys():
            raise ReviewEvidenceError('delta changed during review')
        _review_scope(prefix, working)
        tree = _review_entries(_git_bytes(root, ['ls-tree', '-r', '-z', oid]))
    if delta or start != head:
        _review_history(packet, root, start, head)
        _review_pairs(packet, root, committed)
    packet.layer('staged')
    _review_pairs(packet, root, staged)
    packet.layer('working-tree')
    with _windows_dirs(root) as dirs:
        for path in sorted(working):
            _check_review_control()
            if is_sensitive_path(path):
                raise ReviewEvidenceError(_SENSITIVE_PATH_ERROR)
            added = raw_a.get(path) in (None, 'missing', 'dir') if delta else path not in index
            after = _live_review_blob(root, path, dirs, obs, live.get(path),
                                      packet.text_cap(added))
            if delta:
                before = _snapshot_review_blob(root, tree.get(path), raw_a.get(path),
                                               packet.text_cap(after == _ABSENT))
            else:
                entry = index.get(path, _ABSENT)
                cap = packet.text_cap(after == _ABSENT)
                fp = None
                if entry == base.get(path) and entry[0] in (b'100644', b'100755'):
                    fp = checkout.get(path) or base_checkout.get(encode_path_json(path))
                before = (_snapshot_review_blob(root, entry, 'file:' + fp, cap) if fp
                          else _review_blob(root, entry, cap))
                if before == after:
                    if entry != base.get(path) or path not in drifts:
                        continue
                    if not fp:
                        raise ReviewEvidenceError('cannot reconstruct clean checkout')
                    raise ReviewEvidenceError('clean checkout changed during review')
                _review_scope(prefix, (path,))
            packet.change(path, before, after)
    if (_git_bytes(root, ['ls-files', '--stage', '-z']) != obs.state.staged or
            git(root, 'rev-parse', '--verify', 'HEAD') != head or
            (delta and git(root, 'rev-parse', '--verify', snapshot) != oid)):
        raise ReviewEvidenceError('repository changed during review')


def build_review_evidence(cwd, target, *, value=None, since_snapshot=None, snapshot_sha=None,
                          snapshot_head=None, max_bytes=None, cancel=None, deadline=None):
    """Build complete, nonce-framed mandatory evidence without refreshing the index."""
    if max_bytes is not None and (type(max_bytes) is not int or max_bytes <= 0):
        raise ReviewEvidenceError('max_bytes must be a positive integer')
    cancel_fn = None
    if cancel is not None:
        if callable(cancel):
            cancel_fn = cancel
        elif callable(getattr(cancel, 'is_set', None)):
            cancel_fn = cancel.is_set
        else:
            raise ReviewEvidenceError('invalid review cancel hook')
    if deadline is not None and (isinstance(deadline, bool) or not isinstance(deadline, (int, float))
                                 or not math.isfinite(deadline)):
        raise ReviewEvidenceError('invalid review deadline')
    if target not in ('base', 'uncommitted', 'commit'):
        raise ReviewEvidenceError('invalid review target')
    delta = since_snapshot is not None
    required = (snapshot_sha, snapshot_head) if delta else (() if target == 'uncommitted' else (value,))
    if any(not isinstance(v, str) or not re.fullmatch('[0-9a-f]{40}', v) for v in required):
        raise ReviewEvidenceError('review requires resolved commit OIDs')
    token = _review_limit.set(max_digest_bytes())
    ctrl_token = (_review_control.set((cancel_fn, deadline))
                  if cancel_fn is not None or deadline is not None else None)
    try:
        _check_review_control()
        packet = _ReviewPacket(max_bytes or _review_limit.get())
        if not Path(cwd).is_absolute():
            raise ReviewEvidenceError('cwd must be absolute')
        directory = _reject_symlink_components(cwd).resolve(strict=True)
        with _scoped_git_root(directory) as root:
            root = Path(root).resolve(strict=True)
            prefix = '/'.join(directory.relative_to(root).parts)
            if target == 'commit' and not delta:
                _review_commit(packet, root, prefix, value)
            else:
                base = value if target == 'base' and not delta else None
                current = _matching_observation(root, base)
                if not current:
                    base = base or git(root, 'rev-parse', '--verify', 'HEAD^{commit}')
                context = contextlib.nullcontext(current) if current else observe_worktree(root, base)
                with context as obs:
                    _review_live(packet, root, prefix, obs, target, since_snapshot, snapshot_sha, snapshot_head)
            return packet.result(root, prefix)
    except ReviewEvidenceError:
        raise
    except (BridgeError, OSError, ValueError, TypeError, KeyError, StopIteration, subprocess.SubprocessError):
        _check_review_control()
        raise ReviewEvidenceError('cannot safely materialize mandatory review evidence') from None
    finally:
        if ctrl_token is not None:
            _review_control.reset(ctrl_token)
        _review_limit.reset(token)
