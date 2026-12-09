"""Owned Git worktrees: private manifests, UID-owned roots, no push or main-tree writes."""
import contextlib
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import tempfile
import uuid
from runner import BridgeError, STATE, _sanitize_path, cwd_path, depth, private_dir

SAFE_BRANCH = re.compile(r'ai-bridge(?:/|-)[A-Za-z0-9][A-Za-z0-9._/-]{0,150}\Z')
SAFE_GIT_CONFIG = (
    '-c', 'core.hooksPath=/dev/null',
    '-c', 'core.fsmonitor=false',
    '-c', 'core.sshCommand=/usr/bin/false',
    '-c', 'core.askPass=/usr/bin/false',
    '-c', 'core.attributesFile=/dev/null',
    '-c', 'core.pager=cat',
    '-c', 'diff.external=',
    '-c', 'credential.helper=',
    '-c', 'protocol.allow=never',
)
UNSAFE_GIT_EXEC_KEYS = r'^(filter\..+\.(smudge|clean|process|required)|diff\..+\.(command|textconv)|merge\..+\.driver)$'


def safe_git_env():
    """Minimal environment for local git operations, isolating system/global config and untrusted GIT_* overrides."""
    git_path = _sanitize_path(os.environ.get('PATH', '')) or '/usr/local/bin:/opt/homebrew/bin:/usr/bin:/bin:/usr/sbin:/sbin'
    env = {
        'PATH': git_path,
        'HOME': str(Path.home()),
        'LANG': os.environ.get('LANG', 'en_US.UTF-8'),
        'LC_ALL': 'C',
        'GIT_TERMINAL_PROMPT': '0',
        'GIT_OPTIONAL_LOCKS': '0',
        'GIT_CONFIG_NOSYSTEM': '1',
        'GIT_CONFIG_GLOBAL': '/dev/null',
        'GIT_ATTR_NOSYSTEM': '1',
        'GIT_ALLOW_PROTOCOL': '',
    }
    if 'TMPDIR' in os.environ:
        env['TMPDIR'] = os.environ['TMPDIR']
    return env


def git_config_args(repo=None):
    """Return SAFE_GIT_CONFIG plus explicit CLI overrides neutralizing any repo/included filter/diff/merge executors."""
    args = list(SAFE_GIT_CONFIG)
    if repo is None:
        return args
    try:
        probe = subprocess.run(
            ['git', *SAFE_GIT_CONFIG, '-C', str(repo), 'config', '--includes', '--name-only',
             '--get-regexp', UNSAFE_GIT_EXEC_KEYS],
            text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            env=safe_git_env(), timeout=10)
    except (OSError, subprocess.TimeoutExpired):
        raise BridgeError('unable to inspect repository git config safely')
    if probe.returncode not in (0, 1):
        raise BridgeError('unable to inspect repository git config safely')
    if probe.returncode == 0:
        for key in sorted({line.strip() for line in probe.stdout.splitlines() if line.strip()}):
            args += ['-c', key + ('=false' if key.lower().endswith('.required') else '=')]
    return args


def git(repo, *args):
    result = subprocess.run(['git', *git_config_args(repo), '-C', str(repo)] + list(args),
                            text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                            env=safe_git_env(), timeout=30)
    if result.returncode:
        raise BridgeError('git ' + args[0] + ' failed (exit ' + str(result.returncode) + ')')
    return result.stdout.rstrip('\n')


def repository(value):
    repo = cwd_path(value)
    if git(repo, 'rev-parse', '--show-toplevel') != repo:
        raise BridgeError('repo_path must be the repository root')
    return repo


def branch(value):
    if not isinstance(value, str) or not SAFE_BRANCH.fullmatch(value) or '..' in value or '@{' in value:
        raise BridgeError('branch must use owned ai-bridge/ or ai-bridge- prefix and safe characters')
    if subprocess.run(['git', *SAFE_GIT_CONFIG, 'check-ref-format', '--branch', value],
                      stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                      env=safe_git_env(), timeout=10).returncode:
        raise BridgeError('invalid branch_name')
    return value


def manifest_path(path):
    root = private_dir(STATE / 'worktrees')
    return root / (hashlib.sha256(str(path).encode()).hexdigest() + '.json')


def lease_path(path):
    return manifest_path(path).with_suffix('.lease.lock')


@contextlib.contextmanager
def hold_lease(worktree_path):
    """Hold an advisory flock lease while a synchronous or async task owns this worktree."""
    path = Path(worktree_path).resolve()
    lp = lease_path(path)
    fd = os.open(str(lp), os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    stream = os.fdopen(fd, 'a')
    try:
        fcntl.flock(stream, fcntl.LOCK_SH)
        yield
    finally:
        try:
            fcntl.flock(stream, fcntl.LOCK_UN)
        finally:
            stream.close()


def _try_exclusive_lease(worktree_path):
    lp = lease_path(worktree_path)
    fd = os.open(str(lp), os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    stream = os.fdopen(fd, 'a')
    try:
        fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        stream.close()
        raise BridgeError('worktree is currently leased by an active task; wait or cancel first')
    return stream


def uid_tmp_root():
    """UID-scoped external root verified against symlink redirection and foreign ownership."""
    base = Path(os.path.realpath(tempfile.gettempdir()))
    root = base / ('ai-bridge-worktrees-' + str(os.getuid()))
    return private_dir(root)


def default_worktree_root(repo):
    env_root = os.environ.get('AI_BRIDGE_WORKTREE_ROOT', '').strip()
    if env_root:
        if not Path(env_root).is_absolute():
            raise BridgeError('AI_BRIDGE_WORKTREE_ROOT must be absolute')
        return Path(env_root)
    candidate = Path(repo) / 'local/worktrees.noindex'
    if subprocess.run(['git', *SAFE_GIT_CONFIG, '-C', repo, 'check-ignore', '-q', '--', str(candidate)],
                      env=safe_git_env(), timeout=10).returncode == 0:
        return candidate
    return uid_tmp_root()


def _reject_symlink_components(raw_path):
    """Reject '..' and any user-level symlink along raw_path before resolving (allow only top-level OS links like /var, /tmp)."""
    raw_path = Path(raw_path)
    if '..' in raw_path.parts:
        raise BridgeError('worktree path must not contain ..')
    cur = Path(raw_path.anchor)
    for part in raw_path.parts[1:]:
        cur = cur / part
        if os.path.lexists(str(cur)):
            if stat.S_ISLNK(os.lstat(str(cur)).st_mode):
                if len(cur.parts) > 2:
                    raise BridgeError('worktree root must not traverse symlinks')
                cur = Path(os.path.realpath(str(cur)))
    return cur


def _reject_symlink_suffix(base, target):
    """Ensure no component from base down to target is a symlink."""
    rel = target.relative_to(base)
    cur = base
    for part in rel.parts:
        cur = cur / part
        if os.path.lexists(str(cur)):
            if stat.S_ISLNK(os.lstat(str(cur)).st_mode):
                raise BridgeError('worktree root must not traverse symlinks')


def create(repo_path, base_ref='HEAD', branch_name=None, worktree_root=None, checkout=True):
    depth()
    repo = repository(repo_path)
    run_id = uuid.uuid4().hex[:16]
    name = branch(branch_name or 'ai-bridge/' + run_id)
    if not isinstance(base_ref, str) or not base_ref or base_ref.startswith('-') or '\x00' in base_ref:
        raise BridgeError('invalid base_ref')
    base_sha = git(repo, 'rev-parse', '--verify', '--end-of-options', base_ref + '^{commit}')
    if worktree_root is None:
        raw_root = default_worktree_root(repo)
    else:
        if not isinstance(worktree_root, str) or not Path(worktree_root).is_absolute():
            raise BridgeError('worktree_root must be absolute')
        raw_root = Path(worktree_root)
    _reject_symlink_components(raw_root)
    root = raw_root.resolve()
    tmp_root = uid_tmp_root()
    path = root / ('ai-bridge-' + run_id)
    # Roots inside a repository must be ignored and symlink-free.
    # External roots must stay under the UID-owned tmp root with no symlink traversal.
    try:
        path.relative_to(Path(repo))
        _reject_symlink_suffix(Path(repo), root)
        ignored = subprocess.run(['git', *SAFE_GIT_CONFIG, '-C', repo, 'check-ignore', '-q', '--', str(path)],
                                 env=safe_git_env(), timeout=10).returncode == 0
        if not ignored:
            raise BridgeError('worktree target inside repo must be ignored')
    except ValueError:
        if root != tmp_root and tmp_root not in root.parents:
            raise BridgeError('external worktrees must be under ' + str(tmp_root))
        _reject_symlink_suffix(tmp_root, root)
    if os.path.lexists(str(path)):
        raise BridgeError('worktree already exists')
    private_dir(root)
    record = {'repo_path': repo, 'worktree_path': str(path), 'branch_name': name,
              'base_sha': base_sha, 'run_id': run_id, 'state': 'creating'}
    mp = manifest_path(path)
    fd = os.open(str(mp), os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, 'w') as f:
        json.dump(record, f)
    try:
        # Always add with --no-checkout first so includeIf.onbranch / includeIf.gitdir rules
        # cannot execute filters before we inspect the new worktree's own config context.
        git(repo, 'worktree', 'add', '--no-checkout', '-b', name, str(path), base_sha)
        if checkout:
            git(str(path), 'reset', '--hard', 'HEAD')
    except Exception:
        record['state'] = 'create_failed'
        mp.write_text(json.dumps(record))
        raise
    record['state'] = 'active'
    mp.write_text(json.dumps(record))
    return record


def stats(record):
    path = record['worktree_path']
    base = record['base_sha']
    head = git(path, 'rev-parse', 'HEAD')
    commits = git(path, 'log', '--format=%H %s', base + '..' + head).splitlines()
    return {'head_sha': head, 'commits': commits, 'commits_since_base': commits,
            'diff_stat': git(path, 'diff', '--no-ext-diff', '--no-textconv', '--stat', base, '--'),
            'status_short': git(path, 'status', '--short')}


def cleanup(repo_path, worktree_path, branch_name, allow_active_job=False):
    depth()
    repo = repository(repo_path)
    name = branch(branch_name)
    if not isinstance(worktree_path, str) or not Path(worktree_path).is_absolute():
        raise BridgeError('worktree_path must be absolute')
    raw = Path(worktree_path)
    _reject_symlink_components(raw)
    path = raw.resolve()
    if not path.name.startswith('ai-bridge-') or path == Path(repo):
        raise BridgeError('cleanup only accepts owned ai-bridge- worktrees')
    mp = manifest_path(path)
    if not mp.exists() or mp.is_symlink():
        raise BridgeError('no ownership manifest; cleanup refused')
    record = json.loads(mp.read_text())
    if any(record.get(k) != v for k, v in {'repo_path': repo, 'worktree_path': str(path), 'branch_name': name}.items()):
        raise BridgeError('ownership manifest mismatch')
    if record.get('state') == 'cleaned':
        return {'ok': True, 'cleaned': True, 'already_clean': True}
    if record.get('state') != 'active':
        raise BridgeError('worktree not active; manual reconciliation required')
    lease_stream = None
    if not allow_active_job:
        lease_stream = _try_exclusive_lease(path)
    try:
        if not allow_active_job:
            import jobs as jobs_mod
            active = jobs_mod.active_job_for_worktree(str(path))
            if active:
                raise BridgeError('worktree has active or unsettled job ' + active + '; cancel and settle first')
        inventory = git(repo, 'worktree', 'list', '--porcelain').split('\n\n')
        entry = next((x for x in inventory if x.splitlines()[0] == 'worktree ' + str(path)), None)
        if not entry:
            raise BridgeError('worktree not registered in git (may have already been removed by host; '
                              'use git worktree prune / git branch -d to finish cleanup)')
        if 'branch refs/heads/' + name not in entry.splitlines():
            raise BridgeError('worktree branch identity mismatch (detached HEAD or switched branch; '
                              'verify branch before manual removal)')
        if git(path, 'rev-parse', '--show-toplevel') != str(path):
            raise BridgeError('worktree identity mismatch')
        git(repo, 'worktree', 'remove', '--force', str(path))
        record['state'] = 'removed'
        mp.write_text(json.dumps(record))
        git(repo, 'branch', '-D', '--', name)
        record['state'] = 'cleaned'
        mp.write_text(json.dumps(record))
        return {'ok': True, 'cleaned': True, 'worktree_path': str(path), 'branch_name': name}
    finally:
        if lease_stream is not None:
            try:
                fcntl.flock(lease_stream, fcntl.LOCK_UN)
            finally:
                lease_stream.close()
