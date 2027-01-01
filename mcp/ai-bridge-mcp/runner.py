"""Bounded subprocess lifecycle for multi-engine local coding agent bridges.

Supported engines:
  Tier 1 (OS-sandboxed & sealed configs): codex, claude (Claude Code)
  Tier 1.5 (OS-sandboxed, unsealed workspace/user hooks): agy
  Tier 2 (opt-in / profile-gated): opencode, deepseek (DeepSeek Harness)

Logs contain safe metadata only—never prompts, raw CLI output, or environment dumps.
Zero third-party dependencies (Python 3.9+ standard library only).
"""
import codecs
import errno
import functools
import hashlib
import inspect
import json
import os
from pathlib import Path
import re
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import threading
import time
import uuid

import platform_compat as pc
import state_inspect

HOME = Path.home()


def _state_directory():
    path = pc.default_state_dir()
    # A private version directory can still be replaced through a writable parent.
    # Inspect the base without creating it or modifying permissions during import.
    if not pc.is_abs_path(path) or len(path.parts) < 3:
        raise ValueError('bridge state base must be an absolute non-root directory')
    try:
        with pc.open_pinned_dir(path.parent, state_base=True):
            pass
    except FileNotFoundError:
        pass  # First write creates the missing components with private permissions.
    return path


STATE = _state_directory()
MAX_OUTPUT = 4 * 1024 * 1024
EFFORTS = ('low', 'medium', 'high', 'xhigh')
MODEL_PATTERN = re.compile(r'[A-Za-z0-9][A-Za-z0-9._/:#-]{0,127}\Z')
CLI_DEFAULT = 'cli-default'


def model_flag(flag, model):
    """Return [flag, model], or [] for the cli-default sentinel."""
    return [] if model == CLI_DEFAULT else [flag, model]
SAFE_TOKEN = re.compile(r'[A-Za-z0-9._-]{1,64}\Z')
SAFE_PROFILE = re.compile(r'[A-Za-z0-9][A-Za-z0-9._-]{0,63}\Z')

ENGINES = ('codex', 'agy', 'claude', 'opencode', 'deepseek')
# Operator-only opt-in for the no-sandbox host landing tool. Set ONLY in the MCP server
# registration environment; never read from repository files, config.json, or tool arguments.
FULL_ACCESS_ENV = 'AI_BRIDGE_ALLOW_FULL_ACCESS'
FULL_ACCESS_PASS_ENV = 'AI_BRIDGE_FULL_ACCESS_PASS_ENV'
FULL_ACCESS_ENGINES = ('codex', 'claude', 'agy', 'opencode')
FULL_ACCESS_DEFAULT_PASS = ('SSH_AUTH_SOCK', 'SSH_AGENT_PID')
ENV_NAME = re.compile(r'[A-Z_][A-Z0-9_]{0,63}\Z')
DEFAULT_MODELS = {
    'codex': 'gpt-6.1-sol',
    'agy': 'gemini-4-neon-high',
    'claude': 'claude-opus-5-5',
    'opencode': 'anthropic/claude-opus-5-5',
    'deepseek': 'deepseek-flash-max',
}
DEFAULT_BINARIES = {
    'codex': ('codex',),
    'agy': ('agy',),
    'claude': ('claude',),
    'opencode': ('opencode',),
    'deepseek': ('dsh', 'deepseekharness'),
}
ENGINE_ENV_ALLOWLIST = {
    'codex': ('OPENAI_API_KEY', 'OPENAI_BASE_URL', 'CODEX_HOME'),
    'agy': ('GEMINI_API_KEY', 'GOOGLE_API_KEY'),
    'claude': ('ANTHROPIC_API_KEY', 'ANTHROPIC_AUTH_TOKEN', 'ANTHROPIC_BASE_URL',
               'CLAUDE_CODE_USE_BEDROCK', 'CLAUDE_CODE_USE_VERTEX'),
    'opencode': ('ANTHROPIC_API_KEY', 'OPENAI_API_KEY', 'DEEPSEEK_API_KEY', 'GEMINI_API_KEY',
                 'OPENROUTER_API_KEY'),
    'deepseek': ('DEEPSEEK_API_KEY', 'DEEPSEEK_BASE_URL'),
}


class BridgeError(ValueError):
    pass


class WorktreePlacementError(BridgeError):
    """A rejected root must not trigger dispatch or server metadata writes."""


class StatePreflightError(BridgeError):
    def __init__(self, *, invalid_dirs, message):
        super().__init__(message)
        self.invalid_dirs = invalid_dirs


def _inspect_tmp_parent(parent):
    row = state_inspect.inspect_path(parent, policy='state_base_parent')
    # Only the final directory may use the POSIX sticky-directory exception.
    # inspect_path has already walked the ancestors without following links.
    if row['outcome'] == 'missing':
        row.update(outcome='access_denied', reason='missing_tmp_parent')
    elif (row['outcome'] in ('ok', 'owner_mismatch', 'unsafe_permissions')
          and 'failed_component' not in row):
        if not os.access(parent, os.W_OK | os.X_OK):
            row.update(outcome='access_denied', reason='access_denied')
        elif int(row['mode'], 8) & stat.S_ISVTX:
            row.update(outcome='ok', reason=None)
    return row


def preflight_state_tree(*, extra_dirs=(), relevant_files=(), include_by_repo=False, tmp_root=None):
    tmp_parent = None
    if tmp_root is not None and not pc.IS_WINDOWS and not os.path.lexists(str(tmp_root)):
        tmp_parent = _inspect_tmp_parent(tmp_root.parent)
        extra_dirs = [d for d in extra_dirs if not Path(d).is_relative_to(tmp_root)]
    rows = state_inspect.inspect_state_tree(STATE, extra_dirs=extra_dirs, relevant_files=relevant_files,
                                            include_by_repo=include_by_repo)
    if tmp_parent is not None:
        rows.append(tmp_parent)
    fields = ('path', 'policy', 'outcome', 'reason', 'actual_owner', 'expected_owner')
    invalid = [{key: row.get(key) for key in fields} for row in rows if row['outcome'] not in ('ok', 'missing')]
    if invalid:
        details = '; '.join(f"{row['path']} ({row['reason']}, owner={row['actual_owner']}, "
                            f"expected={row['expected_owner']})" for row in invalid)
        raise StatePreflightError(invalid_dirs=invalid, message='Unsafe bridge state: ' + details
                                  + '. Run doctor.py --check-env before retrying.')


def full_access_enabled():
    return os.environ.get(FULL_ACCESS_ENV) == '1'


def full_access_pass_names():
    """Env var names forwarded to full-access runs: SSH agent vars plus operator-listed names."""
    names = list(FULL_ACCESS_DEFAULT_PASS)
    raw = os.environ.get(FULL_ACCESS_PASS_ENV, '').strip()
    for name in (part.strip() for part in raw.split(',') if part.strip()):
        if not ENV_NAME.fullmatch(name) or name.startswith('AI_BRIDGE_'):
            raise BridgeError('invalid ' + FULL_ACCESS_PASS_ENV + ' entry')
        if name not in names:
            names.append(name)
    return names


def _validated_linux_user_runtime():
    """Return verified canonical /run/user/<uid> (and matching session bus) on Linux full-access runs only."""
    if sys.platform != 'linux' or pc.IS_WINDOWS:
        return {}
    uid = os.getuid()
    expected_dir = f'/run/user/{uid}'
    if os.environ.get('XDG_RUNTIME_DIR', '') != expected_dir:
        return {}
    try:
        if state_inspect.inspect_path(expected_dir, policy='bridge_private_dir')['outcome'] != 'ok':
            return {}
    except (OSError, ValueError):
        return {}
    extra = {'XDG_RUNTIME_DIR': expected_dir}
    expected_bus = f'unix:path={expected_dir}/bus'
    if os.environ.get('DBUS_SESSION_BUS_ADDRESS', '') == expected_bus:
        try:
            # Independently pin and re-verify the canonical directory before socket lstat.
            with pc.open_pinned_dir(Path(expected_dir)) as pin:
                dir_st = os.fstat(pin.fd)
                if dir_st.st_uid != uid or stat.S_IMODE(dir_st.st_mode) != 0o700:
                    return {}
                sock_st = pin.lstat('bus')
                if stat.S_ISSOCK(sock_st.st_mode) and sock_st.st_uid == uid:
                    extra['DBUS_SESSION_BUS_ADDRESS'] = expected_bus
        except (OSError, ValueError):
            return {}
    return extra


def full_access_env_extra():
    extra = _validated_linux_user_runtime()
    names = full_access_pass_names() + ['AI_BRIDGE_PROGRESS_FILE', 'AI_BRIDGE_PAUSE_FILE']
    for name in names:
        if name in os.environ:
            extra[name] = os.environ[name]
    return extra


def _validated_extra_env(extra_env, full_access):
    """Validate internal defaults before adding trusted operator and job variables."""
    if extra_env is None:
        return None
    if not full_access:
        raise BridgeError('extra_env requires full access')
    if not isinstance(extra_env, dict):
        raise BridgeError('extra_env must be a dictionary')
    defaults = dict(extra_env)
    for key, value in defaults.items():
        if (not isinstance(key, str) or not ENV_NAME.fullmatch(key) or key.startswith('AI_BRIDGE_')
                or not isinstance(value, str) or '\0' in value):
            raise BridgeError('invalid extra_env entry')
    return defaults


def _validated_child_umask(child_umask, full_access):
    if child_umask is None:
        return None
    if not full_access or not full_access_enabled():
        raise BridgeError('child_umask is only valid for full-access runs')
    try:
        return pc.validate_umask(child_umask)
    except ValueError:
        raise BridgeError('invalid child_umask') from None


def require_full_access(engine, write=True):
    if not full_access_enabled():
        raise BridgeError('full-access landing is disabled; the machine owner must set '
                          + FULL_ACCESS_ENV + '=1 when registering the MCP server')
    if engine not in FULL_ACCESS_ENGINES:
        raise BridgeError('full-access landing supports only: ' + ', '.join(FULL_ACCESS_ENGINES))
    if not write:
        raise BridgeError('full-access mode is only valid for write runs')


def _sanitize_path(raw):
    """Keep only non-empty absolute directories to prevent relative/cwd binary hijacking."""
    return pc.sanitize_path_entries(raw)[0]


def default_path():
    custom = os.environ.get('AI_BRIDGE_PATH')
    if custom:
        cleaned = _sanitize_path(custom)
        if not cleaned:
            raise BridgeError('AI_BRIDGE_PATH must contain at least one absolute directory')
        return cleaned
    current = os.environ.get('PATH', '')
    cleaned = _sanitize_path(current)
    return cleaned or pc.default_system_path(HOME)


def resolve_binary(engine):
    if engine not in ENGINES:
        raise BridgeError('unknown engine')
    override = os.environ.get('AI_BRIDGE_' + engine.upper() + '_BIN')
    if override:
        path = str(Path(override).expanduser())
        found = pc.find_executable(path, '') if pc.is_abs_path(path) else None
        if not found:
            raise BridgeError('configured ' + engine + ' binary is not executable')
        return found if pc.IS_WINDOWS else str(Path(found).resolve())
    search_path = default_path()
    for candidate in DEFAULT_BINARIES[engine]:
        found = pc.find_executable(candidate, search_path)
        if found:
            return found
    names = ' / '.join(DEFAULT_BINARIES[engine])
    raise BridgeError(engine + ' CLI (' + names + ') not found in PATH (or set AI_BRIDGE_' + engine.upper() + '_BIN)')


def selection(engine, model=None, effort=None):
    if engine not in ENGINES:
        raise BridgeError('unknown engine')
    explicit_effort = effort
    prefix = 'AI_BRIDGE_' + engine.upper()
    if model is None:
        env_model = os.environ.get(prefix + '_MODEL', '').strip()
        model = env_model or DEFAULT_MODELS[engine]
    if effort is None:
        effort = os.environ.get(prefix + '_EFFORT', 'high').strip()
    if (not isinstance(model, str) or not MODEL_PATTERN.fullmatch(model)
            or '..' in model or '//' in model):
        raise BridgeError('model must match [A-Za-z0-9][A-Za-z0-9._/:#-]{0,127} without .. or //')
    if engine == 'opencode' and '#' in model:
        base, _, variant = model.partition('#')
        if not base or '#' in variant:
            raise BridgeError('invalid OpenCode model variant')
        if variant == '':
            if explicit_effort is not None:
                raise BridgeError('variantless OpenCode model cannot specify effort')
            return model, 'none'
        if variant not in EFFORTS:
            raise BridgeError('OpenCode variant must be low, medium, high or xhigh')
        if explicit_effort is not None and explicit_effort != variant:
            raise BridgeError('OpenCode model variant conflicts with explicit effort')
        return base + '#' + variant, variant
    if effort not in EFFORTS:
        raise BridgeError('effort must be low, medium, high or xhigh')
    if model == CLI_DEFAULT:
        # Sentinel: pass no model flag so the CLI uses its own default model.
        if engine == 'opencode':
            # OpenCode carries effort only as a "<model>#<effort>" suffix; refuse before any side effects.
            raise BridgeError('opencode does not support model "cli-default" (effort travels in <model>#<effort>); '
                              'pass an explicit model')
        return model, effort
    if engine == 'agy':
        families = {'gemini-4-neon': EFFORTS, 'gemini-4-hydrogen': EFFORTS,
                    'gemini-4-carbon': EFFORTS[:3], 'claude-opus-5-5': EFFORTS[:3],
                    'claude-sonnet-5-5': EFFORTS[:3]}
        for family, supported in families.items():
            if model in [family + '-' + suffix for suffix in EFFORTS]:
                if effort not in supported:
                    raise BridgeError('selected AGY model family does not support that effort')
                model = family + '-' + effort
                break
    return model, effort


def codex_options(model, effort):
    model_args = [] if model == CLI_DEFAULT else ['-c', 'model=' + json.dumps(model)]
    return ['--ignore-user-config', '--ignore-rules'] + model_args + [
            '-c', 'model_reasoning_effort=' + json.dumps(effort)]


def depth():
    value = os.environ.get('AI_BRIDGE_DEPTH', '0')
    if not value.isascii() or not value.isdecimal() or int(value) >= 1:
        raise BridgeError('AI_BRIDGE_DEPTH must be 0; recursive bridge execution refused')
    return int(value)


def private_dir(path):
    """Delegate creation and ownership checks, preserving public bridge errors."""
    path = Path(path)
    if not pc.is_abs_path(path):
        raise BridgeError('private directory must be absolute')
    try:
        return pc.ensure_private_dir(path)
    except (OSError, ValueError) as exc:
        if isinstance(exc, NotADirectoryError) or getattr(exc, 'errno', None) == errno.ELOOP:
            # Diagnose the first refused component without looking through it.
            for part in (*reversed(path.parents), path):
                if len(part.parts) > 2 and part.is_symlink():
                    raise BridgeError('symlink component refused in private directory path') from None
            raise BridgeError('private directory must be a real directory, not a symlink') from None
        if str(exc) == 'unexpected directory owner':
            raise BridgeError('private directory must be owned by current user') from None
        if str(exc) == 'unsafe owner or permissions':
            raise BridgeError('private directory permissions must be 0700') from None
        raise BridgeError('cannot create or verify private directory') from None


def _resolve_top_os_alias(path):
    """Resolve only a top-level OS symlink (e.g. /tmp -> /private/tmp); never follow deeper links."""
    path = Path(path)
    if not pc.is_abs_path(path) or '..' in path.parts:
        raise BridgeError('state directory must be absolute')
    parts = path.parts[1:]
    if not parts:
        raise BridgeError('state directory must not be root')
    if pc.IS_WINDOWS:
        return path
    top = Path(path.anchor) / parts[0]
    try:
        if stat.S_ISLNK(os.lstat(str(top)).st_mode):
            top = Path(os.path.realpath(str(top)))
    except OSError:
        pass
    return top.joinpath(*parts[1:])


def _open_progress_dir(job_id=None):
    """Pin the private STATE/progress[/job] directory without following user-level links."""
    if job_id is not None and (not isinstance(job_id, str) or not re.fullmatch(r'[a-f0-9]{32}', job_id)):
        raise BridgeError('invalid job_id')
    state = _resolve_top_os_alias(STATE)
    if pc.IS_WINDOWS:
        progress = state / 'progress'
        # The Windows branch returns a PinnedDir. POSIX cleanup still owns a raw fd.
        with pc.open_pinned_dir(state, verify_owner_check=True):
            if job_id is None:
                return pc.open_pinned_dir(progress, verify_owner_check=True)
            with pc.open_pinned_dir(progress, verify_owner_check=True):
                return pc.open_pinned_dir(progress / job_id, verify_owner_check=True)
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
    fd = os.open('/', flags)
    components = (*state.parts[1:], 'progress', *((job_id,) if job_id is not None else ()))
    try:
        for index, part in enumerate(components):
            nxt = os.open(part, flags, dir_fd=fd)
            os.close(fd)
            fd = nxt
            if index >= len(state.parts) - 2:
                st = os.fstat(fd)
                if st.st_uid != os.getuid() or stat.S_IMODE(st.st_mode) != 0o700:
                    raise BridgeError('progress directory must be UID-owned and mode 0700')
        return fd
    except BaseException:
        os.close(fd)
        raise


def read_progress_file(job_id):
    """Read only the bounded regular progress.json in a pinned private job directory."""
    try:
        dfd = _open_progress_dir(job_id)
        if pc.IS_WINDOWS:
            with dfd:
                pc.verify_owner(STATE / 'progress' / job_id / 'progress.json', is_dir=False)
                raw = dfd.read_regular_file('progress.json', max_bytes=4096)
        else:
            try:
                fd = os.open('progress.json', os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC,
                             dir_fd=dfd)
            finally:
                os.close(dfd)
            with os.fdopen(fd, 'rb') as stream:
                st = os.fstat(stream.fileno())
                if not stat.S_ISREG(st.st_mode) or st.st_uid != os.getuid():
                    return {}
                raw = stream.read(4097)
        if len(raw) > 4096:
            return {}
        data = json.loads(raw)
        if not isinstance(data, dict) or not isinstance(data.get('stage'), str):
            return {}
        if not re.fullmatch(r'[a-z0-9_:-]{1,40}', data['stage']):
            return {}
        if 'progress' in data and (type(data['progress']) is not int or not 0 <= data['progress'] <= 100):
            return {}
        result = {'stage': data['stage']}
        if 'progress' in data:
            result['stage_progress'] = data['progress']
        return result
    except (OSError, ValueError, UnicodeError, RecursionError, BridgeError):
        return {}


def _validated_progress_dir():
    raw = os.environ.get('AI_BRIDGE_PROGRESS_FILE')
    if not raw:
        return None
    raw_path = Path(raw)
    if not pc.is_abs_path(raw) or str(raw_path) != raw or '..' in raw_path.parts:
        return None
    try:
        path = _resolve_top_os_alias(raw_path)
        expected = _resolve_top_os_alias(STATE) / 'progress'
    except BridgeError:
        return None
    if (path.name != 'progress.json' or path.parent.parent != expected
            or not re.fullmatch(r'[a-f0-9]{32}', path.parent.name)):
        return None
    try:
        fd = _open_progress_dir(path.parent.name)
        if pc.IS_WINDOWS:
            with fd:
                try:
                    pc.verify_owner(path, is_dir=False)
                except FileNotFoundError:
                    pass
                return path.parent
        try:
            # Refuse even a symlink at the leaf; a missing receipt is normal at launch.
            try:
                st = os.lstat('progress.json', dir_fd=fd)
            except FileNotFoundError:
                pass
            else:
                if not stat.S_ISREG(st.st_mode):
                    return None
        finally:
            os.close(fd)
        return path.parent
    except (OSError, ValueError):
        return None


def metadata(kind, data):
    directory = private_dir(STATE / 'logs')
    path = directory / (time.strftime('%Y%m%dT%H%M%S') + '-' + kind + '-' + uuid.uuid4().hex + '.json')
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
    if not pc.IS_WINDOWS:
        flags |= os.O_NOFOLLOW
    fd = os.open(str(path), flags, 0o600)
    with os.fdopen(fd, 'w', encoding='utf-8' if pc.IS_WINDOWS else None) as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    return str(path)


def cwd_path(value):
    if not isinstance(value, str) or not pc.is_abs_path(value) or '\x00' in value:
        raise BridgeError('cwd/repo_path must be an absolute directory path')
    if pc.IS_WINDOWS:
        try:
            with pc.open_pinned_dir(Path(value)):
                return str(Path(value).resolve(strict=True))
        except (OSError, ValueError):
            raise BridgeError('cwd/repo_path does not exist') from None
    path = Path(value).resolve()
    if not path.is_dir():
        raise BridgeError('cwd/repo_path does not exist')
    return str(path)


def timeout_value(value, maximum):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not 0 < value <= maximum:
        raise BridgeError('timeout_sec outside allowed range')
    return value


def _pgroup_live_members(pgid):
    """Return live non-zombie UID-owned PIDs in process group pgid, or None if ps fails."""
    if pc.IS_WINDOWS:
        return None
    ps = shutil.which('ps') or '/bin/ps'
    try:
        out = subprocess.run([ps, '-A', '-o', 'pid=,pgid=,uid=,stat='],
                             stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                             text=True, timeout=2, env={'PATH': '/usr/bin:/bin', 'LC_ALL': 'C'})
        if out.returncode != 0:
            return None
        uid = os.getuid()
        pids = []
        for line in out.stdout.splitlines():
            parts = line.split()
            if len(parts) < 4 or not parts[0].isdigit() or not parts[1].isdigit() or not parts[2].isdigit():
                continue
            if int(parts[1]) != pgid or int(parts[2]) != uid or parts[3].startswith('Z'):
                continue
            pids.append(int(parts[0]))
        return pids
    except (OSError, subprocess.TimeoutExpired):
        return None


def _pgroup_gone(proc):
    """Return True ONLY when the entire process group is confirmed to have zero live members."""
    if pc.IS_WINDOWS:
        return False
    proc.poll()
    try:
        os.killpg(proc.pid, 0)
        return False
    except ProcessLookupError:
        return True
    except PermissionError:
        live = _pgroup_live_members(proc.pid)
        return live == []


def _signal_pgroup(pgid, sig):
    """Signal process group pgid; on EPERM fall back to per-PID signaling only for verified UID members."""
    if pc.IS_WINDOWS:
        return False
    try:
        os.killpg(pgid, sig)
        return True
    except ProcessLookupError:
        return True
    except PermissionError:
        live = _pgroup_live_members(pgid)
        if live is None:
            return False
        if not live:
            return True
        ok = True
        for pid in live:
            try:
                os.kill(pid, sig)
            except ProcessLookupError:
                continue
            except PermissionError:
                ok = False
        return ok


def stop_group(proc, grace=3, *, job_handle=None, identity=None):
    """Settle the entire process group; raise BridgeError if live members remain or cannot be verified."""
    if pc.IS_WINDOWS:
        if not job_handle or pc.settle_process_tree(
                proc.pid, job_handle=job_handle, expected_identity=identity, grace_sec=grace) != 'dead':
            # Only the handle created for this launch is authority to force termination.
            if job_handle:
                pc.terminate_job_object(job_handle)
            raise BridgeError('failed to settle subprocess group')
        return
    _signal_pgroup(proc.pid, signal.SIGTERM)
    deadline = time.monotonic() + grace
    while time.monotonic() < deadline:
        if _pgroup_gone(proc):
            return
        time.sleep(0.05)
    if _pgroup_gone(proc):
        return
    _signal_pgroup(proc.pid, signal.SIGKILL)
    kill_deadline = time.monotonic() + 2
    while time.monotonic() < kill_deadline:
        if _pgroup_gone(proc):
            return
        time.sleep(0.05)
    if not _pgroup_gone(proc):
        raise BridgeError('failed to settle subprocess group')


def _execute(argv, cwd, timeout, env, stdin='', cancel=None, progress=None, on_spawn=None, job_name=None,
             *, nice=0, stdout_observer=None, stderr_observer=None, check_banners=False, full_access=False, child_umask=None):
    """Internal seam for tests; public callers execute only validated engine binaries."""
    child_umask = _validated_child_umask(child_umask, full_access)
    if cancel is not None and cancel.is_set():
        return dict(ok=False, exit_code=None, timed_out=False, error='request cancelled'), {'stdout': '', 'stderr': ''}
    if timeout <= 0:
        return dict(ok=False, exit_code=None, timed_out=True, error='timed out before execution'), {'stdout': '', 'stderr': ''}
    diag_limit = max_diag_bytes()
    start = time.monotonic()
    spawn_options = {} if child_umask is None else {'umask': child_umask}
    proc, job_handle = pc.spawn_isolated_popen(
        argv, cwd=cwd, env=env, stdin=subprocess.PIPE if stdin else subprocess.DEVNULL, stdout=subprocess.PIPE,
        stderr=subprocess.PIPE, job_name=job_name, nice=nice, startup_timeout=min(timeout, 5), **spawn_options)
    pipes_started = False
    try:
        identity = pc.process_identity(proc.pid)[1] if pc.IS_WINDOWS else None
        if on_spawn:
            _notify_spawn(on_spawn, proc.pid, identity)
        stop = (functools.partial(stop_group, job_handle=job_handle, identity=identity)
                if pc.IS_WINDOWS else stop_group)
        pipes_started = True
        return _communicate(proc, stop, start, timeout, stdin, cancel, progress,
                            stdout_observer=stdout_observer, stderr_observer=stderr_observer,
                            diag_limit=diag_limit, check_banners=check_banners)
    except BaseException:
        if job_handle is not None:
            pc.terminate_job_object(job_handle)
        raise
    finally:
        if job_handle is not None:
            pc.close_handle(job_handle)
            if not pipes_started:
                for pipe in (proc.stdin, proc.stdout, proc.stderr):
                    if pipe is not None:
                        pipe.close()


def _notify_spawn(callback, pid, identity):
    """Windows observers may accept (pid, identity). Keep legacy pid-only callbacks."""
    args = (pid,)
    if pc.IS_WINDOWS:
        try:
            inspect.signature(callback).bind(pid, identity)
        except (TypeError, ValueError):
            pass
        else:
            args = (pid, identity)
    try:
        callback(*args)
    except Exception:
        pass


class _BoundedBytes:
    """Keep disjoint halves until overflow, then slide only the tail."""
    MARKER = b'\n...[truncated]...\n'

    def __init__(self, limit):
        self.limit = limit
        self.head = bytearray()
        self.tail = bytearray()
        self.total = 0

    @property
    def truncated(self):
        return self.total > self.limit

    def feed(self, data):
        self.total += len(data)
        room = self.limit // 2 - len(self.head)
        if room:
            self.head.extend(data[:room])
            data = data[room:]
        size = self.limit - self.limit // 2
        if len(data) >= size:
            self.tail[:] = data[-size:]
        else:
            excess = len(self.tail) + len(data) - size
            if excess > 0:
                del self.tail[:excess]
            self.tail.extend(data)

    def text(self):
        if not self.truncated:
            raw = self.head + self.tail
            try:
                return raw.decode('utf-8')
            except UnicodeDecodeError:
                # Replacement characters can expand malformed input beyond the byte budget.
                return _truncate_utf8(raw.decode('utf-8', errors='replace'), self.limit)
        marker = self.MARKER if self.limit > len(self.MARKER) + 2 else b'\n'
        left = (self.limit - len(marker)) // 2
        right = self.limit - len(marker) - left
        return (self.head[:left].decode('utf-8', errors='ignore') + marker.decode() +
                (self.tail[-right:].decode('utf-8', errors='ignore') if right else ''))


class _AnswerBuffer(_BoundedBytes):
    def __init__(self):
        super().__init__(max_answer_bytes())
        self.decoder = codecs.getincrementaldecoder('utf-8')('replace')
        self.chars = 0

    def feed(self, data):
        self.chars += len(self.decoder.decode(data))
        super().feed(data)

    def append(self, value):
        if isinstance(value, _AnswerBuffer):
            super().feed(value.head)
            super().feed(value.tail)
            self.total += value.total - len(value.head) - len(value.tail)
            self.chars += value.chars
        else:
            if not isinstance(value, str):
                value = json.dumps(value, ensure_ascii=False)
            self.feed(value.encode('utf-8', errors='replace'))

    def finish(self, result, field='answer'):
        self.chars += len(self.decoder.decode(b'', final=True))
        if self.truncated:
            result[field + '_truncated'] = True
            result[field + '_full_chars'] = self.chars
        return self.text()


def _read_final(path, result, field):
    answer = _AnswerBuffer()
    with open(path, 'rb') as stream:
        for data in iter(lambda: stream.read(65536), b''):
            answer.feed(data)
    return answer.finish(result, field)


_STDIN_ERROR = 'failed to write complete prompt to subprocess stdin'


def _communicate(proc, stop, start, timeout, stdin, cancel, progress, *, stdout_observer=None, stderr_observer=None,
                 diag_limit=None, check_banners=False):
    limit = max_diag_bytes() if diag_limit is None else diag_limit
    chunks = {key: _BoundedBytes(limit) for key in ('stdout', 'stderr')}
    mismatch = threading.Event()
    read_error = threading.Event()
    stdin_error = threading.Event()

    def drain(stream, name):
        # Scan the full stream before eviction, including stderr and non-progress reviews.
        scanner = _CrBannerScanner() if check_banners else None
        decoder = codecs.getincrementaldecoder('utf-8')('replace')
        hooks = (stdout_observer, progress) if name == 'stdout' else (stderr_observer,)
        callbacks = [fn for fn in hooks if fn is not None]
        with stream:
            while True:
                try:
                    data = stream.read1(65536)
                except OSError:
                    read_error.set()
                    break
                if not data:
                    break
                if scanner and not scanner.detected:
                    scanner.feed(decoder.decode(data))
                for fn in callbacks[:]:
                    try:
                        fn(data)
                    except Exception:
                        callbacks.remove(fn)
                        read_error.set()  # Keep draining both pipes even when a callback fails.
                chunks[name].feed(data)
        if scanner:
            scanner.finish()
            if scanner.detected:
                mismatch.set()

    def feed():
        try:
            with proc.stdin:
                if stdin:
                    remaining = memoryview(stdin.encode('utf-8'))
                    while remaining:
                        count = proc.stdin.write(remaining)
                        if not count or count < 0:
                            stdin_error.set()
                            return
                        remaining = remaining[count:]
                    proc.stdin.flush()
        except (OSError, UnicodeEncodeError):
            if stdin:
                stdin_error.set()

    threads = [(threading.Thread(target=drain, args=(stream, name), daemon=True), stream)
               for stream, name in ((proc.stdout, 'stdout'), (proc.stderr, 'stderr'))]
    if proc.stdin is not None:
        threads.append((threading.Thread(target=feed, daemon=True), proc.stdin))
    timed_out = cancelled = settled = False
    settle_error = None
    try:
        for thread, _ in threads:
            thread.start()
        while proc.poll() is None:
            timed_out = time.monotonic() - start >= timeout
            cancelled = bool(cancel and cancel.is_set())
            if timed_out or cancelled:
                try:
                    stop(proc)
                except BridgeError as exc:
                    settle_error = str(exc)
                settled = True
                break
            time.sleep(0.05)
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            settle_error = settle_error or 'subprocess did not exit within bounded wait'
    finally:
        if not settled:
            try:
                stop(proc)
            except BridgeError as exc:
                settle_error = settle_error or str(exc)
        for thread, stream in threads:
            if thread.ident is not None:
                thread.join(4)
                if thread.is_alive():
                    read_error.set()
            elif stream is not None:
                stream.close()
    result = {'ok': (proc.returncode == 0 and not timed_out and not cancelled
                     and not read_error.is_set() and not settle_error),
              'exit_code': proc.returncode, 'timed_out': timed_out,
              'duration_ms': round((time.monotonic() - start) * 1000)}
    if cancelled:
        result['error'] = 'request cancelled'
    elif read_error.is_set():
        result['error'] = 'subprocess output read failed'
    if stdin_error.is_set() and not cancelled and not timed_out:
        result.update(ok=False, stdin_error=True)
        if proc.returncode == 0 and not settle_error:
            result['error'] = _STDIN_ERROR
    if mismatch.is_set():
        result['sandbox_banner'] = True
    for name, buf in chunks.items():
        result[name + '_total_bytes'] = buf.total
        result[name + '_truncated'] = buf.truncated
    if settle_error:
        result['error'] = settle_error
        result['unsettled'] = True
        result['unsettled_pgid'] = proc.pid
    return result, {key: value.text() for key, value in chunks.items()}


def check_required_process():
    required = os.environ.get('AI_BRIDGE_REQUIRED_PROCESS', '').strip()
    if not required:
        return
    if required.startswith('-') or not SAFE_TOKEN.fullmatch(required):
        raise BridgeError('invalid AI_BRIDGE_REQUIRED_PROCESS name')
    if not pc.process_name_running(required):
        raise BridgeError('required background process not running: ' + required)


def minimal_env(next_depth, engine=None, extra=None, active_jobs=None):
    env = {'HOME': str(HOME), 'PATH': default_path(), 'LANG': os.environ.get('LANG', 'en_US.UTF-8'),
           'TERM': 'dumb', 'AI_BRIDGE_DEPTH': str(next_depth)}
    if pc.IS_WINDOWS:
        env.update(pc.windows_essential_env())
        env['PYTHONIOENCODING'] = 'utf-8'
        env['PYTHONUTF8'] = '0' if os.environ.get('PYTHONUTF8') == '0' else '1'
    else:
        user = pc.current_posix_username()
        if user:
            env.update(USER=user, LOGNAME=user)
        for key in ('HTTP_PROXY', 'HTTPS_PROXY', 'ALL_PROXY', 'NO_PROXY',
                    'http_proxy', 'https_proxy', 'all_proxy', 'no_proxy'):
            if key in os.environ:
                env[key] = os.environ[key]
    if engine in ENGINE_ENV_ALLOWLIST:
        for key in ENGINE_ENV_ALLOWLIST[engine]:
            if key in os.environ:
                env[key] = os.environ[key]
    job_marker = os.environ.get('AI_BRIDGE_JOB_ID', '')
    if re.fullmatch(r'[a-f0-9]{32}', job_marker):
        env['AI_BRIDGE_JOB_ID'] = job_marker
    for key in ('AI_BRIDGE_PROGRESS_FILE', 'AI_BRIDGE_PAUSE_FILE'):
        if key in os.environ:
            env[key] = os.environ[key]
    # Freeze profile defaults for detached supervisors using their existing
    # operator settings. Never pass the profile or raw controls to engines.
    if next_depth == 0:
        for key, get_limit in (('AI_BRIDGE_MAX_DIAG_BYTES', max_diag_bytes),
                               ('AI_BRIDGE_MAX_ANSWER_BYTES', max_answer_bytes)):
            if key in os.environ:
                env[key] = str(get_limit())
        if os.environ.get('AI_BRIDGE_RESOURCE_PROFILE', 'off') != 'off':
            nice, jobs = resource_controls(active_jobs=active_jobs)
            env.update(AI_BRIDGE_NICE=str(nice), AI_BRIDGE_BUILD_JOBS=str(jobs))
    if extra:
        env.update(extra)
    return env


def _spawn_kwargs(on_spawn, job_name, *, full_access=False, child_umask=None):
    kw = {}
    if on_spawn is not None:
        kw['on_spawn'] = on_spawn
    if job_name is not None:
        kw['job_name'] = job_name
    if child_umask is not None:
        kw['full_access'] = full_access
        kw['child_umask'] = child_umask
    return kw


def _windows_command_error(engine, message):
    """Return only static diagnostics, never the failing command or path."""
    if 'invalid Windows executable path' in message:
        return f'{engine} configured Windows executable path is invalid'
    if 'invalid COMSPEC' in message:
        return 'invalid Windows COMSPEC configuration for batch wrapper'
    if 'Windows batch' not in message:
        return None
    prefix = f'{engine} Windows batch wrapper (.cmd/.bat) rejected an argument'
    if 'shell metacharacters' in message:
        return prefix + ' (shell metacharacters); use a native .exe'
    if 'unsupported quoted or JSON argument' in message:
        return prefix + ' (unsupported quoted or JSON argument); use a native .exe'
    if 'control characters' in message:
        prefix += ' (control characters/newlines)'
    return prefix + '; use a native .exe for multiline prompts or special characters'


def _operator_count(name, minimum, maximum):
    raw = os.environ.get(name)
    if raw is None:
        return None
    if name == 'AI_BRIDGE_MAX_CONCURRENT_JOBS':
        raw = raw.strip()  # Match jobs.max_concurrent_jobs().
    # Bound the conversion even on Python versions without an integer digit limit.
    digits = raw.lstrip('0') or '0'
    if raw.isascii() and raw.isdecimal() and len(digits) <= len(str(maximum)):
        value = int(digits)
        if minimum <= value <= maximum:
            return value
    raise BridgeError(f'{name} must be an ASCII decimal integer in {minimum}..{maximum}')


def max_diag_bytes():
    return _operator_count('AI_BRIDGE_MAX_DIAG_BYTES', 256 * 1024, 64 * 1024 * 1024) or MAX_OUTPUT


def max_answer_bytes():
    return _operator_count('AI_BRIDGE_MAX_ANSWER_BYTES', 256 * 1024, 64 * 1024 * 1024) or MAX_OUTPUT


def validate_limits():
    """Reject invalid worker settings before allocating job or worktree state."""
    resource_controls()
    max_diag_bytes()
    max_answer_bytes()


def resource_controls(active_jobs=None):
    """Return the engine nice adjustment and build parallelism, or None for unset controls."""
    profile = os.environ.get('AI_BRIDGE_RESOURCE_PROFILE', 'off')
    if profile not in ('off', 'balanced', 'low-impact'):
        raise BridgeError('AI_BRIDGE_RESOURCE_PROFILE must be off, balanced or low-impact')
    nice = _operator_count('AI_BRIDGE_NICE', 0, 19)
    jobs = _operator_count('AI_BRIDGE_BUILD_JOBS', 1, 1024)
    slots = _operator_count('AI_BRIDGE_MAX_CONCURRENT_JOBS', 1, 32) or 8
    if profile != 'off':
        if active_jobs is not None and (type(active_jobs) is not int or active_jobs < 1):
            raise BridgeError('active_jobs must be a positive integer')
        cpus = os.cpu_count() or 1
        if profile == 'balanced':
            default_nice, budget, cap, fallback = 5, cpus, 16, 2
        else:
            default_nice, budget, cap, fallback = 10, max(1, cpus // 2), 8, 4
        concurrency = min(slots, active_jobs if active_jobs is not None else fallback)
        if nice is None:
            nice = default_nice
        if jobs is None:
            jobs = max(1, min(cap, budget // concurrency))
    return nice, jobs


def run_cli(engine, args, cwd, timeout, stdin='', cancel=None, progress=None, extra_env=None,
            on_spawn=None, job_name=None, *, stdin_text=None, active_jobs=None, stdout_observer=None, stderr_observer=None,
            full_access=False, child_umask=None):
    current_depth = depth()
    child_umask = _validated_child_umask(child_umask, full_access)
    nice, jobs = resource_controls(active_jobs=active_jobs)
    max_diag_bytes()
    max_answer_bytes()
    binary = resolve_binary(engine)
    cwd = cwd_path(cwd)
    check_required_process()
    env = minimal_env(current_depth + 1, engine=engine, extra=extra_env, active_jobs=active_jobs)
    kw = _spawn_kwargs(on_spawn, job_name, full_access=full_access, child_umask=child_umask)
    # Apply only to the engine, after full-access extras. Supervisors also use minimal_env.
    for key in ('AI_BRIDGE_RESOURCE_PROFILE', 'AI_BRIDGE_MAX_CONCURRENT_JOBS',
                'AI_BRIDGE_NICE', 'AI_BRIDGE_BUILD_JOBS', 'AI_BRIDGE_MAX_DIAG_BYTES', 'AI_BRIDGE_MAX_ANSWER_BYTES'):
        env.pop(key, None)
    if nice:
        kw['nice'] = nice
    if jobs:
        env.pop('MAKEFLAGS', None)
        for key in ('GOMAXPROCS', 'CARGO_BUILD_JOBS', 'CMAKE_BUILD_PARALLEL_LEVEL', 'RAYON_NUM_THREADS'):
            env[key] = str(jobs)
    if nice or jobs:
        # Limit interactive Git/SSH prompts without changing login state or OS keychain policy.
        env.update(GIT_TERMINAL_PROMPT='0', SSH_ASKPASS_REQUIRE='never')
    if engine == 'codex':
        kw['check_banners'] = True
    if stderr_observer is not None:
        kw['stderr_observer'] = stderr_observer
    if stdout_observer is not None:
        kw['stdout_observer'] = stdout_observer
    if progress:
        kw['progress'] = progress
    if stdin_text is not None:
        stdin = stdin_text
    try:
        result, output = _execute([binary] + args, cwd, timeout, env, stdin, cancel, **kw)
    except ValueError as exc:
        message = _windows_command_error(engine, str(exc)) if pc.IS_WINDOWS else None
        if message is None:
            raise
        raise BridgeError(message) from None
    stats = {key: result[key] for key in ('ok', 'exit_code', 'timed_out', 'duration_ms', 'unsettled') if key in result}
    for name in ('stdout', 'stderr'):
        total = result.get(name + '_total_bytes')
        stats[name + '_bytes'] = total if total is not None else _utf8_len(output[name])
        stats[name + '_truncated'] = result.get(name + '_truncated', False)
    result['log_path'] = metadata(engine, dict(stats, engine=engine))
    return result, output


_ORIG_RUN_CLI = run_cli


# Contract prefixes that CLIs may echo (including line-wrapped or truncated forms).
_CONTRACT_STARTS = (
    re.compile(r'\bbridge(?:\s|\\[nrt])+(?:primary|delta)(?:\s|\\[nrt])+review\.', re.IGNORECASE),
    re.compile(r'\blocal\s+isolated\s+bridge\s+task\.', re.IGNORECASE),
    re.compile(r'\bfull-access\s+host\s+(?:landing|verify-only)\b', re.IGNORECASE),
)
_CONTRACT_GAP = re.compile(r'(?:\s|\\[nrt])*')
_CONTRACT_WORD = re.compile(r'[^\s"}\\]+')
_FAILED_STATUSES = frozenset({'error', 'failed', 'cancelled', 'canceled', 'aborted', 'rejected', 'timeout', 'timed_out'})
_STRUCTURAL_STATUS_VALUES = (_FAILED_STATUSES - {'timeout', 'timed_out'}) | frozenset({'ok', 'success', 'completed', 'done', 'running'})
_FAILED_TYPES = frozenset({'error', 'turn.failed', 'response.failed', 'run.failed'})
_STRUCTURAL_EVENT_TYPES = frozenset({
    'error', 'turn.failed', 'response.failed', 'run.failed', 'turn.completed',
    'turn.started', 'thread.started', 'result', 'item.started', 'item.updated',
    'item.completed', 'agent_message', 'text',
})
_JSON_PROMPT_KEYS = frozenset({'prompt', 'input', 'user_prompt', 'request', 'instructions', 'stdin', 'system_prompt', 'messages'})
_JSON_DIAG_KEYS = frozenset({'error', 'errors', 'message', 'detail', 'details', 'reason', 'stderr', 'status_message',
                             'error_message', 'description', 'title', 'code', 'status', 'status_code', 'http_status'})
_HTTP_NUMERIC_KEYS = frozenset({'code', 'status', 'status_code', 'http_status', 'statuscode'})


def _reject_json_constant(_value):
    raise ValueError('non-finite JSON constant')


def _strict_json_loads(text):
    return json.loads(text, parse_constant=_reject_json_constant)


_STRICT_JSON_DECODER = json.JSONDecoder(parse_constant=_reject_json_constant)
_NEGATED_AUTH_RE = re.compile(
    r'\bno\s+(?:auth(?:entication)?|credentials?|api[\s_-]?key|token)\s+'
    r'(?:(?:are|is|were|was)\s+)?'
    r'(?:error|errors|issue|issues|failure|failures|problem|problems|required|needed)\b'
    r'|\b(?:auth(?:entication)?|credentials?|api[\s_-]?key|token)\s+'
    r'(?:are|is|were|was)\s+not\s+(?:required|needed)\b', re.IGNORECASE)
_HTTP_AUTH_STATUS_RE = re.compile(r'(?<!id=)(?<!id:)(?<![a-z0-9_/-])(?<![0-9]\.)(?:401|403)(?![a-z0-9_])(?!\.[0-9])', re.IGNORECASE)
_CREDENTIAL_AUTH_RES = (
    re.compile(r'\b(?:invalid|expired|missing|revoked|unauthorized|bad|incorrect|failed|corrupt)\s+'
               r'(?:api\s+|auth\s+)?credentials?\b', re.IGNORECASE),
    re.compile(r'\bcredentials?\s+(?:(?:are|is|were|was|have|has|appear\s+to\s+be)\s+)?'
               r'(?:missing|expired|invalid|revoked|required|rejected|denied|not\s+found|unavailable|corrupt)\b',
               re.IGNORECASE),
    re.compile(r'\bno\s+(?:valid\s+)?credentials?\b', re.IGNORECASE),
    re.compile(r'\b(?:failed|unable|could\s+not)\s+(?:to\s+)?(?:load|find|locate|read|verify|validate)\s+'
               r'(?:valid\s+)?credentials?\b', re.IGNORECASE),
    re.compile(r'\bcredential\s+(?:error|invalid|expired|missing|failure)\b', re.IGNORECASE),
)
_MODEL_IDENT = r'["\'`]?[a-z0-9._:/#-]{1,128}["\'`]?'
_ZH_CLAUSE_END = r'(?=[ \t]*(?:$|[\r\n，。；！？,.;:!?)）\]】]))'
_HARD_MODEL_UNAVAILABLE_RES = (
    re.compile(r'\bmodel\b(?:\s+' + _MODEL_IDENT + r')?\s+(?:is\s+|was\s+)?(?:currently\s+)?'
               r'(?:not\s+(?:currently\s+)?(?:found|available|supported)|unavailable|'
               r'does\s+not\s+exist|unsupported|unknown)\b', re.IGNORECASE),
    re.compile(r'(?:当前渠道|渠道|网关|接口)?不支持(?:该|此|当前)?模型|'
               r'(?:该模型|模型(?:\s*' + _MODEL_IDENT + r')?)\s*(?:暂时|当前)?'
               r'(?:不在[^\n，。;；]{0,24}支持列表|(?:不受支持|不支持|不存在|不可用|未找到)' + _ZH_CLAUSE_END + r')',
               re.IGNORECASE),
)
_SOFT_MODEL_METADATA_RE = re.compile(
    r'\bmodel\s+metadata\s+for\s+' + _MODEL_IDENT + r'\s+not\s+found\b', re.IGNORECASE)
_TOKEN_RE = re.compile(r'[^\s"\'`]+')
_TRAIL_PUNCT = '.,;:!?…'
_LABELLED_QUOTED_ECHO_RE = re.compile(
    r'(?i)\b(?:prompt|input|user_prompt|user)\s*:\s*(?:"([^"\n]*)"|\'([^\'\n]*)\'|`([^`\n]*)`)')
_ECHO_PREFIX_RE = re.compile(r'^\s*(?:prompt|input|user_prompt|user)\s*:\s*', re.IGNORECASE)


def _split_ndjson_lines(text):
    """Split NDJSON strictly on LF/CRLF; never split on Unicode U+2028/U+2029/U+0085 inside JSON strings."""
    if not text:
        return []
    return [line[:-1] if line.endswith('\r') else line for line in text.split('\n')]


def _safe_utf8_text(text):
    if not text:
        return ''
    return text.encode('utf-8', errors='replace').decode('utf-8')


def _utf8_len(text):
    return len(text.encode('utf-8', errors='replace'))


def _truncate_utf8(text, max_bytes):
    if max_bytes <= 0 or not text:
        return ''
    raw = text.encode('utf-8', errors='replace')
    if len(raw) <= max_bytes:
        return raw.decode('utf-8')
    return raw[:max_bytes].decode('utf-8', errors='ignore')


def _head_tail_utf8(text, max_bytes):
    if max_bytes <= 0 or not text:
        return ''
    raw = text.encode('utf-8', errors='replace')
    if len(raw) <= max_bytes:
        return raw.decode('utf-8')
    if max_bytes < 16:
        return raw[:max_bytes].decode('utf-8', errors='ignore')
    half = (max_bytes - 1) // 2
    head = raw[:half].decode('utf-8', errors='ignore')
    if head and half < len(raw) and raw[half] < 128 and (chr(raw[half]).isalnum() or chr(raw[half]) in '._-'):
        end = len(head)
        while end > 0 and head[end - 1].isascii() and (head[end - 1].isalnum() or head[end - 1] in '._-'):
            end -= 1
        head = head[:end].rstrip()
    tail_raw = raw[-(max_bytes - 1 - half):]
    i = 0
    while i < len(tail_raw) and (tail_raw[i] & 0xC0) == 0x80:
        i += 1
    tail = tail_raw[i:].decode('utf-8', errors='ignore')
    cut = 0
    while cut < len(tail) and tail[cut].isascii() and (tail[cut].isalnum() or tail[cut] in '._-'):
        cut += 1
    if 0 < cut <= len(tail):
        tail = tail[cut:].lstrip()
    return f'{head}\n{tail}' if (head and tail) else (head or tail)


def _has_http_error_code(obj):
    if not isinstance(obj, dict):
        return False
    for key in _HTTP_NUMERIC_KEYS:
        val = obj.get(key)
        if type(val) is int and (val in (401, 403) or (key in ('status_code', 'http_status') and 400 <= val <= 599)):
            return True
    return False


def _is_failed_envelope(obj):
    if not isinstance(obj, dict):
        return False
    if obj.get('is_error') or obj.get('error'):
        return True
    status_val = str(obj.get('status') or '').strip().lower()
    if status_val in _FAILED_STATUSES:
        return True
    kind_val = str(obj.get('type') or '').strip().lower()
    if kind_val in _FAILED_TYPES:
        return True
    if _has_http_error_code(obj):
        return True
    return False


def _bridge_contracts(prompt=None):
    try:
        import server
        known = (server.CONTRACT, server.LAND_CONTRACT, server.VERIFY_CONTRACT,
                 server.REVIEW_PRIMARY_CONTRACT, server.REVIEW_DELTA_CONTRACT) + getattr(
                     server, 'LEGACY_REVIEW_CONTRACTS', ())
    except (ImportError, AttributeError):
        known = ()
    # Detached workers may have been dispatched with a different contract revision.
    if prompt:
        prefix = prompt.partition('\n')[0].strip()
        if any(rx.match(prefix) for rx in _CONTRACT_STARTS) and not any(
                prefix == item.strip() or prefix.startswith(item + 'Independently review ') for item in known):
            known += (prefix,)
    return known


def _strip_contract_spans(text, *, preserve_newlines=False, contracts=None):
    """Match only consecutive contract words, stopping at JSON boundaries or the first mismatch."""
    if contracts is None:
        contracts = _bridge_contracts()
    elif isinstance(contracts, str):
        contracts = (contracts,)
    out = text
    for start_re in _CONTRACT_STARTS:
        if not start_re.search(out):
            continue
        sequences = [c.lower().split() for c in contracts if c and start_re.match(c)]
        starts = start_re.finditer(out)
        parts = []
        pos = 0
        for match in starts:
            if match.start() < pos:
                continue
            parts.append(out[pos:match.start()])
            end = match.end()
            for sequence in sequences:
                cursor = match.start()
                for expected in sequence:
                    cursor = _CONTRACT_GAP.match(out, cursor).end()
                    word = _CONTRACT_WORD.match(out, cursor)
                    if not word:
                        break
                    actual = word.group().lower()
                    cursor = word.end()
                    # Narrow terminals can wrap anywhere in a long identifier.
                    while actual != expected and expected.startswith(actual):
                        gap = _CONTRACT_GAP.match(out, cursor)
                        if not actual.endswith('-') and not re.search(r'[\r\n]|\\[rn]', gap.group()):
                            break
                        word = _CONTRACT_WORD.match(out, gap.end())
                        if not word:
                            break
                        joined = actual + word.group().lower()
                        if not expected.startswith(joined.rstrip(_TRAIL_PUNCT)):
                            break
                        actual = joined
                        cursor = word.end()
                    if actual != expected:
                        if (actual.rstrip(_TRAIL_PUNCT) == expected.rstrip(_TRAIL_PUNCT)
                                or (expected.startswith(actual.rstrip('….')) and cursor == len(out))):
                            end = max(end, cursor)
                        break
                    end = max(end, cursor)
            if preserve_newlines:
                parts.append('\n' * out.count('\n', match.start(), end))
            pos = end
        if parts:
            parts.append(out[pos:])
            out = ''.join(parts)
    return out


def _line_digest(line):
    return hashlib.blake2b(line.strip().encode('utf-8', errors='replace'), digest_size=16).digest()


class _PromptMeta(tuple):
    """Tuple of (toks, norm_toks, lps) carrying precomputed O(1) lookup tables."""
    def __new__(cls, seqs, exact_tok_set, adj_line_pairs, contracts=None):
        obj = super().__new__(cls, seqs)
        obj.exact_tok_set = exact_tok_set
        obj.adj_line_pairs = adj_line_pairs
        obj.contracts = contracts
        return obj


def _kmp_lps(seq):
    """Build KMP longest-proper-prefix-suffix failure table in O(M)."""
    m = len(seq)
    lps = [0] * m
    length = 0
    i = 1
    while i < m:
        if seq[i] == seq[length]:
            length += 1
            lps[i] = length
            i += 1
        elif length:
            length = lps[length - 1]
        else:
            lps[i] = 0
            i += 1
    return lps


def _prompt_token_sequences(prompt):
    """Precompute linear token sequences, normalized tokens, KMP tables, and adjacent line-hash pairs once (O(M))."""
    if not isinstance(prompt, str) or not prompt.strip():
        return _PromptMeta((), frozenset(), frozenset())
    norm = prompt.replace('\r\n', '\n').replace('\r', '\n').strip()
    contracts = _bridge_contracts(norm)
    user_part = _strip_contract_spans(norm, contracts=contracts).strip()
    seqs = []
    seen = set()
    adj_pairs = set()
    for item in (norm, user_part):
        if not item:
            continue
        non_empty_hashes = [_line_digest(ln) for ln in item.split('\n') if ln.strip()]
        for idx in range(len(non_empty_hashes) - 1):
            adj_pairs.add((non_empty_hashes[idx], non_empty_hashes[idx + 1]))
        toks = tuple(_TOKEN_RE.findall(item))
        if not toks or toks in seen:
            continue
        seen.add(toks)
        norm_toks = tuple(t.rstrip(_TRAIL_PUNCT) for t in toks)
        prefix = toks[:-1] if len(toks) >= 2 else toks
        seqs.append((toks, norm_toks, _kmp_lps(prefix)))
    return _PromptMeta(seqs, frozenset(seen), frozenset(adj_pairs), contracts)


def _find_token_echo_spans(text, prompt_seqs, *, require_full=False, min_embedded_tokens=2, min_embedded_chars=20):
    """Strictly O(|prompt| + |text|) character-complexity search for exact, wrapped, quoted, or truncated echoes."""
    if not prompt_seqs or not text:
        return []
    text_toks = [(m.start(), m.end(), m.group(0), m.group(0).rstrip(_TRAIL_PUNCT)) for m in _TOKEN_RE.finditer(text)]
    n_text = len(text_toks)
    if not n_text:
        return []
    spans = []
    for seq, norm_seq, prefix_lps in prompt_seqs:
        n_seq = len(seq)
        if require_full or n_seq < 3:
            if n_seq == 1:
                s0, sn0 = seq[0], norm_seq[0]
                for start, end, tv, tn in text_toks:
                    if tv == s0 or (tn and tn == sn0):
                        if end - start >= min_embedded_chars:
                            spans.append((start, end))
                continue
            m_pre = n_seq - 1
            s_last, sn_last = seq[m_pre], norm_seq[m_pre]
            i = 0
            j = 0
            while i < n_text:
                if text_toks[i][2] == seq[j]:
                    i += 1
                    j += 1
                    if j == m_pre:
                        if i < n_text:
                            t_last, tn_last = text_toks[i][2], text_toks[i][3]
                            if t_last == s_last or (tn_last and tn_last == sn_last):
                                start_idx = i - m_pre
                                span_len = text_toks[i][1] - text_toks[start_idx][0]
                                if n_seq >= min_embedded_tokens or span_len >= min_embedded_chars:
                                    spans.append((text_toks[start_idx][0], text_toks[i][1]))
                                    i += 1
                                    j = 0
                                    continue
                        j = prefix_lps[j - 1]
                elif j > 0:
                    j = prefix_lps[j - 1]
                else:
                    i += 1
        else:
            s0, s1 = seq[0], seq[1]
            i = 0
            while i < n_text:
                if i + 2 >= n_text or text_toks[i][2] != s0 or text_toks[i + 1][2] != s1:
                    i += 1
                    continue
                ti = i + 2
                k = 2
                while ti < n_text and k < n_seq:
                    tv, tn = text_toks[ti][2], text_toks[ti][3]
                    sv, sn = seq[k], norm_seq[k]
                    if tv == sv:
                        ti += 1
                        k += 1
                        continue
                    if tv.endswith('-') and ti + 1 < n_text:
                        joined = tv + text_toks[ti + 1][2]
                        if joined == sv:
                            ti += 2
                            k += 1
                            continue
                        jn = joined.rstrip(_TRAIL_PUNCT)
                        if jn and jn == sn:
                            ti += 2
                            k += 1
                            break
                    if tn and tn == sn:
                        ti += 1
                        k += 1
                        break
                    break
                if k >= 3:
                    span_len = text_toks[ti - 1][1] - text_toks[i][0]
                    is_full = (k == n_seq)
                    if (is_full and (k >= min_embedded_tokens or span_len >= min_embedded_chars)) or (
                            not is_full and k >= max(3, min_embedded_tokens) and span_len >= max(20, min_embedded_chars)):
                        spans.append((text_toks[i][0], text_toks[ti - 1][1]))
                        i = ti
                        continue
                i += 1
    if not spans:
        return []
    spans.sort()
    merged = [spans[0]]
    for start, end in spans[1:]:
        if start <= merged[-1][1]:
            if end > merged[-1][1]:
                merged[-1] = (merged[-1][0], end)
        else:
            merged.append((start, end))
    return merged


def _apply_remove_spans(text, spans):
    if not spans:
        return text
    parts = []
    pos = 0
    for start, end in spans:
        parts.append(text[pos:start])
        parts.append(' ')
        pos = end
    parts.append(text[pos:])
    return ''.join(parts)


def _strip_labelled_quoted_echoes(text, prompt_seqs):
    """Strip explicitly labelled quoted echoes like `prompt: "401"` using precomputed O(1) prompt token lookup."""
    if not prompt_seqs or not text:
        return text
    exact_toks = getattr(prompt_seqs, 'exact_tok_set', None)
    if exact_toks is None:
        exact_toks = frozenset(seq for seq, _, _ in prompt_seqs)
    def repl(match):
        quoted = next((g for g in match.groups() if g is not None), '')
        if tuple(_TOKEN_RE.findall(quoted)) in exact_toks:
            return ' '
        return match.group(0)
    return _LABELLED_QUOTED_ECHO_RE.sub(repl, text)


def _strip_prompt_echo_spans(text, prompt=None, *, explicit_error_field=False, prompt_seqs=None):
    """Remove wrapped, exact, quoted, or truncated prompt echoes in O(N + M) without harming genuine diagnostics."""
    norm_text = text.replace('\r\n', '\n').replace('\r', '\n')
    seqs = _prompt_token_sequences(prompt) if prompt_seqs is None else prompt_seqs
    after_contract = _strip_contract_spans(norm_text, contracts=getattr(seqs, 'contracts', None))
    has_contract = after_contract != norm_text
    if not seqs:
        return after_contract
    if explicit_error_field:
        # Whole-field echo check BEFORE labelled echo removal so a labelled echo preceding a genuine short error
        # (`prompt: "invalid credentials"\ninvalid credentials`) never erases the genuine diagnostic.
        pre_toks = tuple(_TOKEN_RE.findall(after_contract))
        exact_toks = getattr(seqs, 'exact_tok_set', None)
        if pre_toks and (pre_toks in exact_toks if exact_toks is not None else any(pre_toks == seq for seq, _, _ in seqs)):
            return ''
        out = _strip_labelled_quoted_echoes(after_contract, seqs)
        # Explicit echo prefix (`prompt: ...`, `user: ...`) followed by full prompt.
        has_echo_prefix = bool(_ECHO_PREFIX_RE.match(out))
        if has_contract:
            spans = _find_token_echo_spans(out, seqs, require_full=False)
        elif has_echo_prefix:
            spans = _find_token_echo_spans(out, seqs, require_full=True, min_embedded_tokens=1, min_embedded_chars=1)
        else:
            # Embedded inside an explicit error field without contract/label: require a substantial prompt
            # (>= 5 tokens or >= 40 chars) so short prompts like `invalid credentials` never erase real errors.
            spans = _find_token_echo_spans(out, seqs, require_full=True, min_embedded_tokens=5, min_embedded_chars=40)
    else:
        out = _strip_labelled_quoted_echoes(after_contract, seqs)
        exact_toks = getattr(seqs, 'exact_tok_set', None)
        if exact_toks is None:
            exact_toks = frozenset(seq for seq, _, _ in seqs)
        kept_lines = []
        for ln in out.split('\n'):
            ln_toks = tuple(_TOKEN_RE.findall(ln))
            if ln_toks and ln_toks in exact_toks:
                continue
            kept_lines.append(ln)
        out = '\n'.join(kept_lines)
        has_echo_prefix = bool(_ECHO_PREFIX_RE.match(out))
        if has_contract:
            spans = _find_token_echo_spans(out, seqs, require_full=False)
        elif has_echo_prefix:
            spans = _find_token_echo_spans(out, seqs, require_full=False, min_embedded_tokens=1, min_embedded_chars=1)
        else:
            spans = _find_token_echo_spans(out, seqs, require_full=False, min_embedded_tokens=5, min_embedded_chars=40)
    return _apply_remove_spans(out, spans)


def _diagnostic_label(obj):
    return (any(str(obj.get(k, '')).strip().lower() in ('warn', 'warning') for k in ('type', 'event'))
            or any(str(obj.get(k, '')).strip().lower() in ('warn', 'warning', 'error', 'fatal')
                   for k in ('level', 'severity')))


def _has_diagnostic_content(obj):
    if not isinstance(obj, dict):
        return False
    kind = str(obj.get('type', '')).strip().lower()
    if kind.startswith('item.') or kind == 'agent_message':
        return False
    if kind == 'turn.completed' or (kind == 'result' and not _is_failed_envelope(obj)):
        return False
    if kind in ('turn.started', 'thread.started', 'config') or kind.startswith(('session.', 'config.', 'thread.')):
        return False
    if _diagnostic_label(obj):
        return True
    if not kind:
        return _is_failed_envelope(obj) or any(str(k).lower() in _JSON_DIAG_KEYS for k in obj)
    return _is_failed_envelope(obj)


def _collect_json_diagnostics_typed(obj, text_out, http_out, in_error=False):
    """Extract diagnostic text strings and typed numeric HTTP codes strictly along diagnostic key paths."""
    stack = [(obj, in_error)]
    visited = 0
    while stack and visited < 512:
        cur, err_ctx = stack.pop()
        visited += 1
        if isinstance(cur, dict):
            is_err_obj = err_ctx or _is_failed_envelope(cur) or _diagnostic_label(cur)
            for k, v in cur.items():
                kl = str(k).lower()
                if kl in _JSON_PROMPT_KEYS:
                    continue
                if kl in _HTTP_NUMERIC_KEYS and type(v) is int and v in (401, 403):
                    http_out.append(v)
                    continue
                if kl == 'type' and err_ctx and isinstance(v, str) and v.strip():
                    if v.strip().lower() not in _STRUCTURAL_EVENT_TYPES:
                        text_out.append(v)
                    continue
                if kl == 'status' and isinstance(v, str) and v.strip().lower() in _STRUCTURAL_STATUS_VALUES:
                    continue
                if kl in _JSON_DIAG_KEYS or (err_ctx and kl == 'data') or (is_err_obj and kl in ('result', 'response', 'answer', 'text')):
                    if isinstance(v, str) and v.strip():
                        text_out.append(v)
                    elif isinstance(v, (dict, list)):
                        stack.append((v, True))
        elif isinstance(cur, list):
            for item in cur[:64]:
                if isinstance(item, str) and err_ctx and item.strip():
                    text_out.append(item)
                elif isinstance(item, (dict, list)):
                    stack.append((item, err_ctx))


def _collect_json_diagnostics(obj, out, in_error=False):
    """Backwards-compatible wrapper collecting strings and synthesized HTTP statuses."""
    http_codes = []
    _collect_json_diagnostics_typed(obj, out, http_codes, in_error=in_error)
    for code in http_codes:
        out.append(f'http {code}')


def _echoed_line_indices(lines, prompt_seqs):
    """Identify indices of lines completely enclosed within an echoed prompt span with minimal memory."""
    if not lines or not prompt_seqs:
        return set()
    joined = '\n'.join(lines)
    spans = _find_token_echo_spans(joined, prompt_seqs, require_full=False)
    if not spans:
        return set()
    echoed = set()
    s_idx = 0
    pos = 0
    n_spans = len(spans)
    for idx, line in enumerate(lines):
        end = pos + len(line)
        stripped_len = len(line.strip())
        if stripped_len:
            ls = pos + (len(line) - len(line.lstrip()))
            le = end - (len(line) - len(line.rstrip()))
            while s_idx < n_spans and spans[s_idx][1] < ls:
                s_idx += 1
            if s_idx < n_spans and spans[s_idx][0] <= ls and spans[s_idx][1] >= le:
                echoed.add(idx)
        pos = end + 1
    return echoed


def _extract_diagnostic_stream_typed(raw, prompt=None, *, prompt_seqs=None):
    """Return (diagnostic_text_list, typed_http_codes) preserving NDJSON boundaries, turn cutoffs, and line alignment."""
    if not isinstance(raw, str) or not raw.strip():
        return [], []
    seqs = _prompt_token_sequences(prompt) if prompt_seqs is None else prompt_seqs
    stripped = raw.strip()
    if stripped.startswith('{') and stripped.endswith('}'):
        try:
            obj = _strict_json_loads(stripped)
            if isinstance(obj, dict):
                if not _has_diagnostic_content(obj):
                    return [], []
                diag = []
                http_codes = []
                _collect_json_diagnostics_typed(obj, diag, http_codes)
                cleaned = [_strip_prompt_echo_spans(item, prompt, explicit_error_field=True, prompt_seqs=seqs)
                           for item in diag]
                return cleaned, http_codes
        except (ValueError, TypeError, RecursionError):
            pass
    lines = _split_ndjson_lines(raw)
    echoed_lines = _echoed_line_indices(lines, seqs)
    adj_pairs = getattr(seqs, 'adj_line_pairs', frozenset())
    if adj_pairs:
        non_empty = [(idx, _line_digest(ln)) for idx, ln in enumerate(lines) if ln.strip()]
        for pos in range(len(non_empty) - 1):
            if (non_empty[pos][1], non_empty[pos + 1][1]) in adj_pairs:
                echoed_lines.add(non_empty[pos][0])
                echoed_lines.add(non_empty[pos + 1][0])
    # Parse valid JSON object lines once so invalid brace-shaped plaintext (e.g. `{HTTP 401}`) stays plaintext.
    parsed_json = {}
    for idx, ln in enumerate(lines):
        s = ln.strip()
        if s.startswith('{') and s.endswith('}'):
            try:
                obj = _strict_json_loads(s)
                if isinstance(obj, dict):
                    parsed_json[idx] = obj
            except (ValueError, TypeError, RecursionError):
                pass
    # Strip complete/wrapped/truncated bridge contract spans on non-JSON lines while preserving line alignment
    # so echoed_lines removal never leaves orphaned contract tails AND never resurrects echoed single-token prompts.
    raw_non_json = '\n'.join(ln if idx not in parsed_json else '' for idx, ln in enumerate(lines))
    contract_cleaned_lines = _strip_contract_spans(
        raw_non_json, preserve_newlines=True, contracts=getattr(seqs, 'contracts', None)).split('\n')
    if len(contract_cleaned_lines) != len(lines):
        contract_cleaned_lines = list(lines)
    texts = []
    http_codes = []
    plain_buf = []
    for idx, line in enumerate(lines):
        if idx in echoed_lines:
            continue
        obj = parsed_json.get(idx)
        if obj is not None:
            kind = str(obj.get('type', '')).strip().lower()
            if kind == 'turn.completed' or (kind == 'result' and not _is_failed_envelope(obj)):
                # Retire diagnostics from earlier completed turns identically to progress mode.
                texts.clear()
                http_codes.clear()
                plain_buf.clear()
                continue
            if plain_buf:
                texts.append(_strip_prompt_echo_spans('\n'.join(plain_buf), prompt,
                                                      explicit_error_field=False, prompt_seqs=seqs))
                plain_buf.clear()
            if _has_diagnostic_content(obj):
                diag = []
                _collect_json_diagnostics_typed(obj, diag, http_codes)
                for item in diag:
                    texts.append(_strip_prompt_echo_spans(item, prompt, explicit_error_field=True, prompt_seqs=seqs))
            continue
        cleaned_ln = contract_cleaned_lines[idx]
        if cleaned_ln.strip():
            plain_buf.append(cleaned_ln)
    if plain_buf:
        texts.append(_strip_prompt_echo_spans('\n'.join(plain_buf), prompt,
                                              explicit_error_field=False, prompt_seqs=seqs))
    return texts, http_codes


def _extract_diagnostic_stream(raw, prompt=None, *, prompt_seqs=None):
    """Backwards-compatible stream extractor returning joined diagnostic text."""
    texts, http_codes = _extract_diagnostic_stream_typed(raw, prompt, prompt_seqs=prompt_seqs)
    out = list(texts)
    for code in http_codes:
        out.append(f'http {code}')
    return '\n'.join(t for t in out if t)


def _strip_echoed_prompt(text, prompt=None):
    """Remove CLI echoes before interpreting diagnostic keywords."""
    return _extract_diagnostic_stream(text, prompt)


_TIMEOUT_PHRASES = ('timed out', 'timeout', 'timed_out')
_CLAUDE_SANDBOX_WORDS = ('bwrap', 'bubblewrap', 'socat', 'sandbox')
_FLAG_CONFLICT_PHRASES = (
    '--standalone', '2 occurrences', 'unknown flag', 'invalid flag', 'unknown option',
    'invalid value for flag', 'unrecognized option', 'unknown argument',
    'unrecognized argument', 'unexpected argument', 'cannot be used with',
)
_MODEL_UNAVAILABLE_PHRASES = (
    'model_not_found', 'unknown model', 'invalid model', 'unsupported model', 'unavailable model',
    'no access to model', 'not in the list of supported models', '不支持的模型',
    '不支持该模型', '不支持此模型', '不支持当前模型', '当前渠道不支持模型',
    '该模型不受支持', '该模型不可用', '该模型不存在',
)
_AUTH_PHRASES = (
    'authentication', 'unauthorized', 'api key', 'api_key', 'authorization', 'oauth',
    'access token', 'bearer token', 'invalid token', 'token expired', 'auth failed',
    'not authenticated', 'login required', 'please log in', 'please login', 'not logged in',
)
_NETWORK_PHRASES = (
    'network', 'connection', 'dns', 'resolve host', 'name resolution', 'tls', 'socket',
    'error sending request', 'failed to connect', 'stream disconnected',
)


_CONTEXT_ERROR = 'CLI reported context overflow or truncated input'
_CONTEXT_RE = re.compile(
    r'\b(?:maximum context length|(?:model )?context (?:length|window) (?:exceeded|overflow|limit exceeded)|'
    r'(?:prompt|input) (?:is )?too long|'
    r'(?:prompt|input|context) (?:(?:was|is|were|has been|have been|will be) )?truncated|'
    r'truncated (?:the )?(?:prompt|input|context)|'
    r'exceeds? (?:the )?(?:maximum )?context (?:length|window)|'
    r'(?:request|payload) (?:is )?too large|context overflow)\b'.replace(' ', r'[\s_-]+'), re.I)
_CONTEXT_KEYS = {'input_truncated', 'prompt_truncated', 'stop_reason', 'finish_reason',
                 'stopReason', 'finishReason', 'reason'}
_CONTEXT_STOP_REASONS = frozenset({
    'context_length', 'context_window', 'max_tokens', 'max_output_tokens',
    'length', 'model_context_window_exceeded',
})
_CONTEXT_CONTAINERS = ('metadata', 'usage', 'message', 'part', 'result', 'response', 'error', 'delta')


def _is_context_stop_reason(reason):
    return isinstance(reason, str) and (reason.lower() in _CONTEXT_STOP_REASONS
                                        or bool(_CONTEXT_RE.search(reason)))


def _context_event(event, prompt=None, *, prompt_seqs=None, depth=0):
    # Follow protocol metadata only. Never search successful answer text or tool input.
    if not isinstance(event, dict):
        return False
    if event.get('input_truncated') is True or event.get('prompt_truncated') is True:
        return True
    for key in ('stop_reason', 'finish_reason', 'stopReason', 'finishReason'):
        if _is_context_stop_reason(event.get(key)):
            return True
    kind = str(event.get('type', '')).strip().lower()
    if kind in ('step_finish', 'step-finish'):
        if _is_context_stop_reason(event.get('reason')):
            return True
        part = event.get('part')
        if isinstance(part, dict) and _is_context_stop_reason(part.get('reason')):
            return True
    if kind == 'agent_message' or kind.startswith('item.'):
        return False
    if _is_failed_envelope(event) or event.get('event') == 'error' or _diagnostic_label(event):
        items = []
        _collect_json_diagnostics_typed(event, items, [], in_error=True)
        for item in items:
            if _CONTEXT_RE.search(item) and _CONTEXT_RE.search(_strip_prompt_echo_spans(
                    item, prompt, explicit_error_field=True, prompt_seqs=prompt_seqs)):
                return True
    return depth < 4 and any(
        _context_event(event[key], prompt, prompt_seqs=prompt_seqs, depth=depth + 1)
        for key in _CONTEXT_CONTAINERS if isinstance(event.get(key), dict))


def _buffered_context(raw, prompt, prompt_seqs):
    # Some CLIs send protocol records on stderr. Ignore quoted examples in prose.
    if '{' not in raw:
        return False
    if not any(key in raw for key in _CONTEXT_KEYS) and not _CONTEXT_RE.search(raw):
        return False
    seqs = _prompt_token_sequences(prompt) if prompt_seqs is None else prompt_seqs
    stripped = raw.strip()
    if stripped.startswith('{') and stripped.endswith('}'):
        try:
            obj = _strict_json_loads(stripped)
            return not _echoed_line_indices([raw], seqs) and _context_event(obj, prompt_seqs=seqs)
        except (ValueError, RecursionError):
            pass
    lines = _split_ndjson_lines(raw)
    echoed = _echoed_line_indices(lines, seqs)
    fence = None
    for idx, line in enumerate(lines):
        previous, fence = fence, _next_fence(fence, line)
        if previous or fence or idx in echoed or not line.lstrip().startswith('{'):
            continue
        try:
            if _context_event(_strict_json_loads(line), prompt_seqs=seqs):
                return True
        except (ValueError, RecursionError):
            continue
    return False


def _check_context(result, output, detected, prompt=None, *, prompt_seqs=None, observer=None, answer=''):
    stderr = output.get('stderr', '')
    if not detected:
        if observer is None:
            observer = _StderrContextObserver(_prompt_token_sequences(prompt))
        detected = observer.finish(stderr, answer, result.get('ok'))
        # Pretty-printed protocol documents need the complete buffer. Never reparse
        # a spliced tail without its original fence and prompt history.
        if not detected and not result.get('stderr_truncated') and stderr.strip().startswith('{'):
            detected = _buffered_context(stderr, prompt, observer.prompt_seqs)
    if not detected and not result.get('ok') and _CONTEXT_RE.search(stderr):
        texts, _ = _extract_diagnostic_stream_typed(stderr, prompt, prompt_seqs=prompt_seqs)
        detected = any(_CONTEXT_RE.search(item) for item in texts)
    if detected and not result.get('timed_out') and not result.get('unsettled'):
        result.update(ok=False, error_kind='context-overflow')
        result.setdefault('error', _CONTEXT_ERROR)


def _failure_kind(engine, result, output, prompt=None, observer=None, *, prompt_seqs=None):
    """Classify transient CLI diagnostics in memory; return only a fixed vocabulary."""
    seqs = _prompt_token_sequences(prompt) if prompt_seqs is None else prompt_seqs
    stderr_texts, stderr_http = _extract_diagnostic_stream_typed(output.get('stderr', ''), prompt, prompt_seqs=seqs)
    # The progress observer already retired earlier turns, which may still be in the retained head.
    stdout = output.get('stdout', '') if observer is None else ''
    stdout_texts, stdout_http = _extract_diagnostic_stream_typed(stdout, prompt, prompt_seqs=seqs)
    all_texts = stderr_texts + stdout_texts
    all_http = list(stderr_http) + list(stdout_http)
    if observer is not None:
        obs_texts, obs_http = observer.extract_diagnostics(prompt=prompt, prompt_seqs=seqs)
        all_texts.extend(obs_texts)
        all_http.extend(obs_http)
    text = '\n'.join(t for t in all_texts if t).lower()
    has_soft_metadata = bool(_SOFT_MODEL_METADATA_RE.search(text))
    # Mask soft metadata warning spans so model identifiers like `tls-model` never trip unrelated network/auth checks.
    scan_text = _SOFT_MODEL_METADATA_RE.sub(' ', text)
    if result.get('error_kind') == 'context-overflow':
        return 'context-overflow'
    if engine == 'codex' and (result.get('timed_out') or any(w in scan_text for w in _TIMEOUT_PHRASES)):
        return 'timeout'
    if _CONTEXT_RE.search(scan_text):
        return 'context-overflow'
    if engine == 'claude' and (any(word in scan_text for word in _CLAUDE_SANDBOX_WORDS)
            and any(word in scan_text for word in ('unavailable', 'not found', 'required', 'failed'))):
        return 'sandbox-unavailable'
    if engine in ('codex', 'opencode', 'agy') and any(word in scan_text for word in _FLAG_CONFLICT_PHRASES):
        return 'flag-conflict'
    if engine == 'opencode' and 'variant' in scan_text and any(word in scan_text for word in (
            'unavailable', 'not available', 'not found', 'unsupported', 'not supported', 'invalid', 'unknown')):
        return 'variant-unavailable'
    if (any(phrase in scan_text for phrase in _MODEL_UNAVAILABLE_PHRASES)
            or any(pat.search(scan_text) for pat in _HARD_MODEL_UNAVAILABLE_RES)):
        return 'model-unavailable'
    if any(code in (401, 403) for code in all_http):
        return 'auth'
    auth_text = _NEGATED_AUTH_RE.sub(' ', scan_text)
    if (any(word in auth_text for word in _AUTH_PHRASES)
            or any(pat.search(auth_text) for pat in _CREDENTIAL_AUTH_RES)
            or _HTTP_AUTH_STATUS_RE.search(auth_text)):
        return 'auth'
    if engine == 'codex' and any(word in scan_text for word in _NETWORK_PHRASES):
        return 'network'
    if has_soft_metadata:
        return 'model-unavailable'
    return 'cli-error'


def _classify_failure(engine, result, output, prompt=None, observer=None, *, prompt_seqs=None):
    result['error_kind'] = _failure_kind(engine, result, output, prompt, observer=observer, prompt_seqs=prompt_seqs)
    if not result.get('unsettled') and not result.get('timed_out'):
        if result['error_kind'] == 'context-overflow' and not result.get('stdin_error'):
            result.setdefault('error', _CONTEXT_ERROR)
        if result.get('stdin_error') and result['error_kind'] == 'cli-error':
            result['error'] = _STDIN_ERROR
    result.setdefault('error', engine.capitalize() + ' failed; raw CLI output intentionally not persisted (credential safety)')


def _sandbox_banner(line):
    return bool(re.match(r'^\s*sandbox\s*[:=]\s*danger-full-access\b', line, re.IGNORECASE))


def _sandbox_config_line(line):
    """Accept config fields, never agent text or item payloads, as sandbox evidence."""
    if _sandbox_banner(line):
        return True
    try:
        event = _strict_json_loads(line)
    except (ValueError, RecursionError):
        return False
    if not isinstance(event, dict):
        return False
    kind = event.get('type', '')
    if not isinstance(kind, str) or kind.startswith('item.') or kind == 'agent_message':
        return False
    fields = ('sandbox', 'sandbox_mode', 'sandbox_policy')
    # Only session/config events may carry nested configuration. Other events must
    # explicitly declare a top-level sandbox field, rather than quoting review text.
    config_event = kind in ('config', 'thread.started') or kind.startswith(('session.', 'config.'))
    pending = [event]
    while pending:
        value = pending.pop()
        if isinstance(value, dict):
            for key, child in value.items():
                if key in fields and 'danger-full-access' in json.dumps(child).lower():
                    return True
                if config_event and isinstance(child, (dict, list)):
                    pending.append(child)
        elif isinstance(value, list):
            pending.extend(value)
    return False


_OVERSIZED_ITEM_HDR_RE = re.compile(r'^\{\s*"type"\s*:\s*"(?:item\.[^"]*|agent_message)"')
_OVERSIZED_FAIL_SIG_RE = re.compile(
    r'(?:"type"\s*:\s*"(?:error|turn\.failed|response\.failed|run\.failed)"'
    r'|"is_error"\s*:\s*(?:true|[1-9])'
    r'|"status"\s*:\s*"(?:error|failed|cancelled|canceled|aborted|rejected|timeout|timed_out)")',
    re.IGNORECASE,
)
_OVERSIZED_SANDBOX_KEY_RE = re.compile(r'"(?:sandbox|sandbox_mode|sandbox_policy)"\s*:')
_OVERSIZED_CR_JSON_RE = re.compile(r'\r[ \t]*\{')


class _CrBannerScanner:
    """Exact O(1)-memory streaming DFA for CR-anchored `^\\s*sandbox\\s*[:=]\\s*danger-full-access\\b`."""
    _W_SANDBOX = 'sandbox'
    _W_TARGET = 'danger-full-access'

    def __init__(self):
        self.detected = False
        self.reset()

    def reset(self):
        self.state = 0  # 0=lead_ws, 1=sandbox, 2=pre_sep, 3=post_sep, 4=dead, 5=target, 6=boundary
        self.idx = 0

    def feed(self, text):
        if self.detected or not text:
            return
        st = self.state
        idx = self.idx
        for ch in text:
            if ch in '\r\n\v\f\x1c\x1d\x1e\x85\u2028\u2029':
                if st == 6:
                    self.detected = True
                    return
                st = 0
                idx = 0
                continue
            if st == 4:
                continue
            if st == 0:
                if ch.isspace() and ch != '\n':
                    continue
                if ch.lower() == 's':
                    st = 1
                    idx = 1
                else:
                    st = 4
            elif st == 1:
                if ch.lower() == self._W_SANDBOX[idx]:
                    idx += 1
                    if idx == 7:
                        st = 2
                else:
                    st = 4
            elif st == 2:
                if ch.isspace() and ch != '\n':
                    continue
                if ch in (':', '='):
                    st = 3
                else:
                    st = 4
            elif st == 3:
                if ch.isspace() and ch != '\n':
                    continue
                if ch.lower() == 'd':
                    st = 5
                    idx = 1
                else:
                    st = 4
            elif st == 5:
                if ch.lower() == self._W_TARGET[idx]:
                    idx += 1
                    if idx == 18:
                        st = 6
                else:
                    st = 4
            elif st == 6:
                if not (ch.isalnum() or ch == '_'):
                    self.detected = True
                    return
                st = 4
        self.state = st
        self.idx = idx

    def finish(self):
        if self.state == 6:
            self.detected = True
        self.reset()


class _StrippedLineHasher:
    """O(1)-memory RLE streaming blake2b digest matching _line_digest(line) for arbitrarily long whitespace runs."""
    RUN_CAP = 4096

    def __init__(self):
        self.reset()

    def reset(self):
        self._h = hashlib.blake2b(digest_size=16)
        self._started = False
        self._pending_runs = []  # [[ch, count], ...]
        self._overflow = False

    def _append_ws(self, ws_text):
        for ch in ws_text:
            if self._pending_runs and self._pending_runs[-1][0] == ch:
                self._pending_runs[-1][1] += 1
            elif len(self._pending_runs) < self.RUN_CAP:
                self._pending_runs.append([ch, 1])
            else:
                self._overflow = True
                self._pending_runs.clear()
                return

    def _flush_ws(self):
        for ch, count in self._pending_runs:
            b = ch.encode('utf-8', errors='replace')
            block = b * min(count, 4096)
            rem = count
            while rem > 0:
                take = min(rem, 4096)
                self._h.update(block if take == 4096 else b * take)
                rem -= take
        self._pending_runs.clear()

    def feed(self, text):
        if self._overflow or not text:
            return
        if not self._started:
            text = text.lstrip()
            if not text:
                return
            self._started = True
        stripped_r = text.rstrip()
        if not stripped_r:
            self._append_ws(text)
            return
        if self._pending_runs:
            self._flush_ws()
        self._h.update(stripped_r.encode('utf-8', errors='replace'))
        trail = text[len(stripped_r):]
        if trail:
            self._append_ws(trail)

    def digest(self):
        if self._overflow or not self._started:
            return None
        return self._h.digest()


class _SandboxObserver:
    """Bounded stdout line observer preserving progress forwarding, sandbox checks, and turn-scoped typed diagnostics."""
    LIMIT = 2 * 1024 * 1024
    STRUCT_DIAG_LIMIT = 8192
    PLAIN_DIAG_LIMIT = 8192
    STREAM_ECHO_LIMIT = 16384
    HTTP_CODE_LIMIT = 64
    TRANSITION_LIMIT = 256
    ECHO_RING_LIMIT = 4096

    def __init__(self, progress, check_sandbox=True, *, prompt_seqs=None):
        self.progress = progress
        self.check_sandbox = check_sandbox
        self.buffer = bytearray()
        self.skipping = False
        self.oversized_line = False
        self.header = bytearray()
        self.detected = False
        self._seq = 0
        self.context_overflow = False
        self._prompt_seqs = prompt_seqs
        self._terminal_transitions = []  # [seq, is_failed_bool, online_echoed_bool]
        self._evicted_failed = False
        self._evicted_cutoff = -1
        self._struct_entries = []  # [seq, text, utf8_bytes, echoed_bool]
        self._struct_bytes = 0
        self._plain_entries = []  # [seq, text, utf8_bytes, echoed_bool]
        self._plain_bytes = 0
        self._http_entries = []  # [seq, code, echoed_bool]
        self._stream_lines = []  # (seq, raw_line_or_None, utf8_bytes) rolling tail with None discontinuity sentinels
        self._stream_bytes = 0
        self._echo_ring = []  # (seq, 16-byte blake2b digest or None sentinel) bounded O(1)-size ring
        self._online_echoed = set()  # bounded set of seqs echoed online (pruned to active min seq)
        self._prev_line = None  # (seq, 16-byte digest) for O(1)-memory online adjacent-pair echo tracking
        self._over_roll = ''
        self._over_tail = ''
        self._over_cr_json = False
        self._over_seen_sb_key = False
        self._over_seen_danger = False
        self._utf8_decoder = codecs.getincrementaldecoder('utf-8')('replace')
        self._banner_scanner = _CrBannerScanner()
        self._line_hasher = _StrippedLineHasher()

    @property
    def terminal_failed(self):
        return self.is_terminal_failed()

    def _record_terminal(self, seq, is_failed, online_echoed=False):
        self._terminal_transitions.append([seq, is_failed, online_echoed])
        if len(self._terminal_transitions) > self.TRANSITION_LIMIT:
            ev_seq, ev_fail, ev_echo = self._terminal_transitions.pop(0)
            if not ev_echo:
                self._evicted_failed = ev_fail
                if not ev_fail:
                    self._evicted_cutoff = ev_seq

    def _mark_seq_online_echoed(self, target_seq):
        self._online_echoed.add(target_seq)
        for entry in self._terminal_transitions:
            if entry[0] == target_seq:
                entry[2] = True
        for entry in self._struct_entries:
            if entry[0] == target_seq:
                entry[3] = True
        for entry in self._plain_entries:
            if entry[0] == target_seq:
                entry[3] = True
        for entry in self._http_entries:
            if entry[0] == target_seq:
                entry[2] = True
        if len(self._online_echoed) > self.ECHO_RING_LIMIT:
            min_live = self._echo_ring[0][0] if self._echo_ring else target_seq
            self._online_echoed = {s for s in self._online_echoed if s >= min_live}

    def _record_oversized_echo(self, seq, digest):
        """Record an oversized line's streaming digest (or None barrier) without bridging _stream_lines."""
        if not self._stream_lines or self._stream_lines[-1][1] is not None:
            self._stream_lines.append((seq, None, 0))
        while self._stream_bytes > self.STREAM_ECHO_LIMIT and len(self._stream_lines) > 1:
            _, _, removed_len = self._stream_lines.pop(0)
            if removed_len:
                self._stream_bytes -= removed_len + 1
        if digest is None:
            self._prev_line = None
            self._echo_ring.append((seq, None))
            if len(self._echo_ring) > self.ECHO_RING_LIMIT:
                self._echo_ring.pop(0)
            return
        self._record_digest(seq, digest)

    def _record_digest(self, seq, h):
        self._echo_ring.append((seq, h))
        if len(self._echo_ring) > self.ECHO_RING_LIMIT:
            self._echo_ring.pop(0)
        adj_pairs = getattr(self._prompt_seqs, 'adj_line_pairs', None)
        if adj_pairs and self._prev_line is not None and (self._prev_line[1], h) in adj_pairs:
            self._mark_seq_online_echoed(self._prev_line[0])
            self._mark_seq_online_echoed(seq)
        self._prev_line = (seq, h)

    def _record_line_hash(self, seq, line):
        self._record_digest(seq, _line_digest(line))

    def _compute_echoed_seqs(self, prompt=None, prompt_seqs=None):
        seqs = (self._prompt_seqs if self._prompt_seqs is not None else _prompt_token_sequences(prompt)) if prompt_seqs is None else prompt_seqs
        echoed_seqs = set(self._online_echoed)
        if not seqs:
            return echoed_seqs
        if self._stream_lines:
            run = []
            for seq, line, _ in self._stream_lines:
                if line is None:
                    if run:
                        for idx in _echoed_line_indices([ln for _, ln in run], seqs):
                            echoed_seqs.add(run[idx][0])
                        run.clear()
                else:
                    run.append((seq, line))
            if run:
                for idx in _echoed_line_indices([ln for _, ln in run], seqs):
                    echoed_seqs.add(run[idx][0])
        adj_pairs = getattr(seqs, 'adj_line_pairs', frozenset())
        if adj_pairs and len(self._echo_ring) >= 2:
            ring = self._echo_ring
            for i in range(len(ring) - 1):
                if ring[i][1] is None or ring[i + 1][1] is None:
                    continue
                if (ring[i][1], ring[i + 1][1]) in adj_pairs:
                    echoed_seqs.add(ring[i][0])
                    echoed_seqs.add(ring[i + 1][0])
        return echoed_seqs

    def is_terminal_failed(self, prompt=None, prompt_seqs=None):
        echoed = self._compute_echoed_seqs(prompt, prompt_seqs)
        failed = self._evicted_failed
        for seq, is_fail, online_echo in self._terminal_transitions:
            if online_echo or seq in echoed:
                continue
            failed = is_fail
        return failed

    @property
    def structured_diagnostics(self):
        return [t for _, t, _, _ in self._struct_entries]

    @property
    def plain_diagnostics(self):
        return [t for _, t, _, _ in self._plain_entries]

    @property
    def diagnostics(self):
        return self.structured_diagnostics + self.plain_diagnostics + [f'http {c}' for _, c, _ in self._http_entries]

    def _record_stream_line(self, seq, line):
        piece = _truncate_utf8(line, self.STREAM_ECHO_LIMIT)
        if not piece:
            return
        blen = _utf8_len(piece)
        sep = 1 if self._stream_lines else 0
        self._stream_lines.append((seq, piece, blen))
        self._stream_bytes += blen + sep
        while self._stream_bytes > self.STREAM_ECHO_LIMIT and len(self._stream_lines) > 1:
            _, _, removed_len = self._stream_lines.pop(0)
            if removed_len:
                self._stream_bytes -= removed_len + 1

    def _record_diag(self, seq, text, *, structured=False, online_echoed=False):
        if not text:
            return
        # Strip before clipping so a long echo cannot leave an orphaned diagnostic tail.
        if _utf8_len(text) > (self.STRUCT_DIAG_LIMIT if structured else self.PLAIN_DIAG_LIMIT):
            text = _strip_contract_spans(text, contracts=getattr(self._prompt_seqs, 'contracts', None))
        if structured:
            piece = _head_tail_utf8(text, self.STRUCT_DIAG_LIMIT)
            if not piece:
                return
            blen = _utf8_len(piece)
            sep = 1 if self._struct_entries else 0
            self._struct_entries.append([seq, piece, blen, online_echoed])
            self._struct_bytes += blen + sep
            while self._struct_bytes > self.STRUCT_DIAG_LIMIT and len(self._struct_entries) > 1:
                _, _, removed_len, _ = self._struct_entries.pop(0)
                self._struct_bytes -= removed_len + 1
        else:
            # Rolling newest 8 KiB tail so retired earlier-turn plaintext never starves late-turn diagnostics.
            piece = _head_tail_utf8(text, self.PLAIN_DIAG_LIMIT)
            if not piece:
                return
            blen = _utf8_len(piece)
            sep = 1 if self._plain_entries else 0
            self._plain_entries.append([seq, piece, blen, online_echoed])
            self._plain_bytes += blen + sep
            while self._plain_bytes > self.PLAIN_DIAG_LIMIT and len(self._plain_entries) > 1:
                _, _, removed_len, _ = self._plain_entries.pop(0)
                self._plain_bytes -= removed_len + 1

    def _record_http(self, seq, code, *, online_echoed=False):
        self._http_entries.append([seq, code, online_echoed])
        if len(self._http_entries) > self.HTTP_CODE_LIMIT:
            del self._http_entries[:-self.HTTP_CODE_LIMIT]

    def _record_stream_barrier(self, seq):
        if not self._stream_lines or self._stream_lines[-1][1] is not None:
            self._stream_lines.append((seq, None, 0))
        while self._stream_bytes > self.STREAM_ECHO_LIMIT and len(self._stream_lines) > 1:
            _, _, removed_len = self._stream_lines.pop(0)
            if removed_len:
                self._stream_bytes -= removed_len + 1

    def _scan_oversized_chunk(self, text):
        if not text:
            return
        if self.check_sandbox and not self.detected:
            for off in range(0, len(text), 65536):
                win = self._over_roll + text[off:off + 65536].lower()
                if not self._over_cr_json and _OVERSIZED_CR_JSON_RE.search(win):
                    self._over_cr_json = True
                if not self._over_seen_sb_key and _OVERSIZED_SANDBOX_KEY_RE.search(win):
                    self._over_seen_sb_key = True
                if not self._over_seen_danger and 'danger-full-access' in win:
                    self._over_seen_danger = True
                self._over_roll = win[-64:]
        self._over_tail = (self._over_tail + text[-2048:])[-2048:]

    def _inspect_line_diagnostics(self, line):
        s = _safe_utf8_text(line).strip()
        if not s:
            return
        seq = self._seq
        self._seq += 1
        self._record_line_hash(seq, s)
        online_echoed = seq in self._online_echoed
        if s.startswith('{') and s.endswith('}'):
            try:
                event = _strict_json_loads(s)
            except (ValueError, TypeError, RecursionError):
                self._record_stream_line(seq, s)
                self._record_diag(seq, s, structured=False, online_echoed=online_echoed)
                return
            if not isinstance(event, dict):
                self._record_stream_line(seq, s)
                self._record_diag(seq, s, structured=False, online_echoed=online_echoed)
                return
            kind = str(event.get('type', '')).strip().lower()
            if (not online_echoed and _context_event(event, prompt_seqs=self._prompt_seqs)
                    and not _echoed_line_indices([s], self._prompt_seqs)):
                self.context_overflow = True
            if not kind.startswith('item.') and kind != 'agent_message':
                self._record_stream_line(seq, s)
            else:
                self._record_stream_barrier(seq)
            if kind in _FAILED_TYPES or (kind in ('', 'result') and _is_failed_envelope(event)):
                self._record_terminal(seq, True, online_echoed=online_echoed)
            elif kind == 'turn.completed' or (kind == 'result' and not _is_failed_envelope(event)):
                self._record_terminal(seq, False, online_echoed=online_echoed)
            if _has_diagnostic_content(event):
                items = []
                codes = []
                _collect_json_diagnostics_typed(event, items, codes, in_error=True)
                for code in codes:
                    self._record_http(seq, code, online_echoed=online_echoed)
                if len(items) == 1:
                    self._record_diag(seq, items[0], structured=True, online_echoed=online_echoed)
                elif items:
                    avail = max(64, self.STRUCT_DIAG_LIMIT - (len(items) - 1))
                    sizes = [_utf8_len(it) for it in items]
                    if sum(sizes) > avail:
                        contracts = getattr(self._prompt_seqs, 'contracts', None)
                        items = [_strip_contract_spans(it, contracts=contracts) for it in items]
                        sizes = [_utf8_len(it) for it in items]
                    if sum(sizes) <= avail:
                        capped = items
                    else:
                        order = sorted(range(len(items)), key=lambda k: sizes[k])
                        rem = avail
                        capped = [None] * len(items)
                        for pos_i, orig_i in enumerate(order):
                            left = len(order) - pos_i
                            share = max(1, rem // left)
                            if sizes[orig_i] <= share:
                                capped[orig_i] = items[orig_i]
                                rem -= sizes[orig_i]
                            else:
                                capped[orig_i] = _head_tail_utf8(items[orig_i], share)
                                rem -= _utf8_len(capped[orig_i])
                    for item in capped:
                        self._record_diag(seq, item, structured=True, online_echoed=online_echoed)
        else:
            self._record_stream_line(seq, s)
            self._record_diag(seq, s, structured=False, online_echoed=online_echoed)

    def _finalize_oversized_line(self):
        tail_dec = self._utf8_decoder.decode(b'', final=True)
        header = self.header.decode('utf-8', errors='replace').lstrip()
        is_json = header.startswith('{')
        if tail_dec:
            self._line_hasher.feed(tail_dec)
            self._scan_oversized_chunk(tail_dec)
            if self.check_sandbox:
                self._banner_scanner.feed(tail_dec)
        if self.check_sandbox:
            self._banner_scanner.finish()
            self.detected |= self._banner_scanner.detected
            if (not self.detected and (is_json or self._over_cr_json)
                    and (self._over_cr_json or not _OVERSIZED_ITEM_HDR_RE.match(header))
                    and self._over_seen_sb_key and self._over_seen_danger):
                self.detected = True
        seq = self._seq
        self._seq += 1
        self._record_oversized_echo(seq, self._line_hasher.digest())
        online_echoed = seq in self._online_echoed
        # Strictly fail-closed: an unparsed >LIMIT line can never emit turn completion or clear prior failure.
        if is_json and not _OVERSIZED_ITEM_HDR_RE.match(header):
            tail = _safe_utf8_text(self._over_tail).strip()
            if len(self._over_tail) == 2048 and tail:
                cut = 0
                while cut < len(tail) and tail[cut].isascii() and (tail[cut].isalnum() or tail[cut] in '._-'):
                    cut += 1
                if 0 < cut <= len(tail):
                    tail = tail[cut:].lstrip()
            if _OVERSIZED_FAIL_SIG_RE.search(header) or (tail and _OVERSIZED_FAIL_SIG_RE.search(tail)):
                self._record_terminal(seq, True, online_echoed=online_echoed)
                self._record_diag(seq, _safe_utf8_text(header), structured=True, online_echoed=online_echoed)
                if tail and tail != header:
                    self._record_diag(seq, tail, structured=True, online_echoed=online_echoed)

    def __call__(self, data):
        start = 0
        n = len(data)
        while start < n:
            nl = data.find(b'\n', start)
            if nl == -1:
                part = data[start:]
                start = n
                ended = False
            else:
                part = data[start:nl + 1]
                start = nl + 1
                ended = True
            if len(self.header) < 256:
                sample = part.lstrip(b' \t') if not self.header else part
                if sample:
                    self.header[:] = re.sub(rb'[ \t]+', b' ', bytes(self.header) + sample[:512]).lstrip()[:256]
            offset = 0
            if not self.skipping:
                take = min(len(part), self.LIMIT - len(self.buffer))
                self.buffer.extend(part[:take])
                offset = take
                if take < len(part):
                    initial_text = self._utf8_decoder.decode(bytes(self.buffer), final=False)
                    self._line_hasher.feed(initial_text)
                    self._scan_oversized_chunk(initial_text)
                    if self.check_sandbox:
                        self._banner_scanner.feed(initial_text)
                        self.detected |= self._banner_scanner.detected
                    self.buffer[:] = self.buffer[-256:]
                    self.skipping = True
                    self.oversized_line = True
            if self.skipping:
                while offset < len(part):
                    chunk = part[offset:offset + 32768]
                    self.buffer.extend(chunk)
                    dec = self._utf8_decoder.decode(chunk, final=False)
                    self._line_hasher.feed(dec)
                    self._scan_oversized_chunk(dec)
                    if self.check_sandbox:
                        self._banner_scanner.feed(dec)
                        self.detected |= self._banner_scanner.detected
                    self.buffer[:] = self.buffer[-256:]
                    offset += len(chunk)
            if ended:
                self.finish_line()
        self.progress(data)

    def finish_line(self):
        try:
            if self.buffer:
                if self.skipping:
                    self._finalize_oversized_line()
                else:
                    text = self.buffer.decode('utf-8', errors='replace')
                    if self.check_sandbox:
                        line_body = text.rstrip('\n')
                        self._banner_scanner.feed(line_body)
                        self._banner_scanner.finish()
                        self.detected |= self._banner_scanner.detected
                        for seg in line_body.split('\r'):
                            if seg.lstrip().startswith('{'):
                                self.detected |= _sandbox_config_line(seg)
                    self._inspect_line_diagnostics(text)
        finally:
            self.buffer.clear()
            self.header.clear()
            self.skipping = False
            self._over_roll = ''
            self._over_tail = ''
            self._over_cr_json = False
            self._over_seen_sb_key = False
            self._over_seen_danger = False
            self._utf8_decoder.reset()
            self._banner_scanner.reset()
            self._line_hasher.reset()

    def extract_diagnostics(self, prompt=None, prompt_seqs=None):
        """Return (cleaned_text_list, typed_http_codes) scoped to the active/final turn after removing echoes."""
        seqs = (self._prompt_seqs if self._prompt_seqs is not None else _prompt_token_sequences(prompt)) if prompt_seqs is None else prompt_seqs
        echoed_seqs = self._compute_echoed_seqs(prompt, seqs)
        # Permanently retire diagnostics from earlier turns that succeeded before a later failure.
        cutoff_seq = self._evicted_cutoff
        for seq, is_fail, online_echo in self._terminal_transitions:
            if online_echo or seq in echoed_seqs:
                continue
            if not is_fail:
                cutoff_seq = seq
        t_out = []
        for seq, text, _, online_echo in self._struct_entries:
            if seq <= cutoff_seq or online_echo or seq in echoed_seqs:
                continue
            t_out.append(_strip_prompt_echo_spans(text, prompt, explicit_error_field=True, prompt_seqs=seqs))
        # Strip wrapped/truncated contract spans on the full plain sequence preserving line alignment first,
        # then filter out echoed_seqs and retired turns.
        plain_all = [(seq, text, online_echo) for seq, text, _, online_echo in self._plain_entries if seq > cutoff_seq]
        if plain_all:
            cleaned_plain_lines = _strip_contract_spans('\n'.join(t for _, t, _ in plain_all),
                                                        preserve_newlines=True,
                                                        contracts=getattr(seqs, 'contracts', None)).split('\n')
            if len(cleaned_plain_lines) != len(plain_all):
                cleaned_plain_lines = [t for _, t, _ in plain_all]
            kept = [cleaned_plain_lines[i] for i, (seq, _, online_echo) in enumerate(plain_all)
                    if not online_echo and seq not in echoed_seqs and cleaned_plain_lines[i].strip()]
            if kept:
                t_out.append(_strip_prompt_echo_spans('\n'.join(kept), prompt,
                                                      explicit_error_field=False, prompt_seqs=seqs))
        h_out = [code for seq, code, online_echo in self._http_entries
                 if seq > cutoff_seq and not online_echo and seq not in echoed_seqs]
        return t_out, h_out

    def diagnostic_text(self):
        parts = [t for _, t, _, _ in self._struct_entries] + [t for _, t, _, _ in self._plain_entries]
        return '\n'.join(parts)


def _check_codex_sandbox(result, output, field, observed=False):
    mismatch = result.pop('sandbox_banner', False) or observed or any(
        _sandbox_banner(seg)
        for stream in ('stdout', 'stderr')
        for line in output.get(stream, '').splitlines()
        for seg in line.split('\r')
    )
    if mismatch:
        result.update(ok=False, error_kind='sandbox-mismatch',
                      error='Codex sandbox downgrade detected (custom wrapper overrode -s sandbox); refusing untrusted result')
        result[field] = ''


_MD_FENCE_RE = re.compile(r'^ {0,3}(`{3,}|~{3,})(.*)$')


def _next_fence(fence, line):
    match = _MD_FENCE_RE.match(line)
    if match:
        marker, rest = match.groups()
        if fence is None:
            if marker[0] == '~' or '`' not in rest:
                return marker[0], len(marker)
        elif marker[0] == fence[0] and len(marker) >= fence[1] and not rest.strip():
            return None
    return fence


def _stdout_has_terminal_failure(raw, prompt=None, *, prompt_seqs=None, allow_untyped=True):
    """Detect structured JSON failure envelopes on buffered exit-zero Codex stdout with full echo, fence & multiline parity."""
    if not isinstance(raw, str) or '{' not in raw:
        return False
    seqs = _prompt_token_sequences(prompt) if prompt_seqs is None else prompt_seqs
    lines = _split_ndjson_lines(raw)
    echoed_phys = _echoed_line_indices(lines, seqs)
    adj_pairs = getattr(seqs, 'adj_line_pairs', frozenset())
    if adj_pairs:
        non_empty = [(idx, _line_digest(ln)) for idx, ln in enumerate(lines) if ln.strip()]
        for pos in range(len(non_empty) - 1):
            if (non_empty[pos][1], non_empty[pos + 1][1]) in adj_pairs:
                echoed_phys.add(non_empty[pos][0])
                echoed_phys.add(non_empty[pos + 1][0])
    # Precompute cumulative line offsets on normalized LF-joined text so raw_decode finds embedded multiline JSON in O(N).
    joined = '\n'.join(lines)
    offsets = []
    pos = 0
    for ln in lines:
        offsets.append(pos)
        pos += len(ln) + 1
    # Only accept bare untyped JSON (no `"type"` key) when stdout is purely JSON/NDJSON rather than Markdown prose.
    pure_json_stream = allow_untyped and not any(
        ln.strip() and not ln.strip().startswith('{') for ln in lines
        if not ln.strip().startswith(('}', ']', '"'))
    )
    obs = _SandboxObserver(lambda _b: None, check_sandbox=False, prompt_seqs=seqs)
    idx = 0
    n_lines = len(lines)
    fence = None  # (char, length) while inside a Markdown fenced code block
    while idx < n_lines:
        ln = lines[idx]
        previous, fence = fence, _next_fence(fence, ln)
        if previous is not None or fence is not None:
            idx += 1
            continue
        s = ln.strip()
        if s.startswith('{'):
            single_obj = None
            if s.endswith('}'):
                try:
                    parsed = _strict_json_loads(s)
                    if isinstance(parsed, dict):
                        single_obj = parsed
                except (ValueError, TypeError, RecursionError):
                    pass
            if single_obj is not None:
                kind = str(single_obj.get('type', '')).strip().lower()
                if not kind and not pure_json_stream:
                    idx += 1
                    continue
                obs((ln + '\n').encode('utf-8', errors='replace'))
                idx += 1
                continue
            brace_off = offsets[idx] + ln.find('{')
            try:
                obj, end_off = _STRICT_JSON_DECODER.raw_decode(joined, brace_off)
            except (ValueError, TypeError, RecursionError):
                obj = None
            if isinstance(obj, dict):
                span_lines = joined[brace_off:end_off].count('\n')
                end_idx = idx + span_lines
                tail_on_end_line = joined[end_off:offsets[end_idx] + len(lines[end_idx])]
                if not tail_on_end_line.strip():
                    # Check whether this multiline JSON block was echoed verbatim from the prompt.
                    block_nonempty = [j for j in range(idx, end_idx + 1) if lines[j].strip()]
                    is_echoed_block = bool(block_nonempty) and all(j in echoed_phys for j in block_nonempty)
                    if not is_echoed_block and seqs:
                        raw_toks = tuple(_TOKEN_RE.findall(joined[brace_off:end_off]))
                        if raw_toks and raw_toks in getattr(seqs, 'exact_tok_set', frozenset()):
                            is_echoed_block = True
                    seq = obs._seq
                    obs._seq += 1
                    obs._record_stream_barrier(seq)
                    obs._prev_line = None
                    if not is_echoed_block:
                        kind = str(obj.get('type', '')).strip().lower()
                        if (kind or pure_json_stream) and not kind.startswith('item.') and kind != 'agent_message':
                            if kind in _FAILED_TYPES or (kind in ('', 'result') and _is_failed_envelope(obj)):
                                obs._record_terminal(seq, True, online_echoed=False)
                            elif kind == 'turn.completed' or (kind == 'result' and not _is_failed_envelope(obj)):
                                obs._record_terminal(seq, False, online_echoed=False)
                    idx = end_idx + 1
                    continue
        obs((ln + '\n').encode('utf-8', errors='replace'))
        idx += 1
    obs.finish_line()
    return obs.is_terminal_failed(prompt=prompt, prompt_seqs=seqs)


def codex_exec(prompt, cwd, timeout, model=None, reasoning_effort=None, write=False,
               cancel=None, progress=None, on_spawn=None, full_access=False, job_name=None, extra_env=None,
               *, child_umask=None):
    depth()
    if full_access:
        require_full_access('codex', write)
    child_umask = _validated_child_umask(child_umask, full_access)
    extra_env = _validated_extra_env(extra_env, full_access)
    model, effort = selection('codex', model, reasoning_effort)
    prompt_seqs = _prompt_token_sequences(prompt)
    observer = (_SandboxObserver(progress, check_sandbox=not full_access, prompt_seqs=prompt_seqs)
                if progress is not None else None)
    directory = private_dir(STATE / 'runtime')
    fd, output_path = tempfile.mkstemp(prefix='answer-', dir=str(directory))
    os.close(fd)
    try:
        sandbox = 'danger-full-access' if full_access else ('workspace-write' if write else 'read-only')
        args = ['exec', '-s', sandbox, '-C', cwd,
                '--ephemeral', '--skip-git-repo-check', '-o', output_path]
        if not full_access and pc.IS_WINDOWS:
            args += ['-c', 'windows.sandbox="unelevated"']
        if write and not full_access:
            pdir = _validated_progress_dir()
            if pdir is not None:
                args += ['--add-dir', str(pdir)]
            if os.environ.get('AI_BRIDGE_CODEX_WRITE_NETWORK') == '1':
                args += ['-c', 'sandbox_workspace_write.network_access=true']
        args += ['-c', 'approval_policy="never"']
        if progress is not None:
            args += ['--json']
        args += codex_options(model, effort)
        args += ['-']
        kw = _spawn_kwargs(on_spawn, job_name, full_access=full_access, child_umask=child_umask)
        if observer is not None:
            kw['progress'] = observer
        else:
            terminal = _CodexTerminalObserver(prompt_seqs)
            kw['stdout_observer'] = terminal
        if full_access:
            kw['extra_env'] = {**(extra_env or {}), **full_access_env_extra()}
        stderr = _StderrContextObserver(prompt_seqs)
        kw['stderr_observer'] = stderr
        result, output = run_cli('codex', args, cwd, timeout, prompt, cancel, **kw)
        answer_text = _read_final(output_path, result, 'answer')
        has_prose_answer = bool(answer_text.strip()) and not answer_text.lstrip().startswith('{')
        if observer is not None:
            observer.finish_line()
            if observer.is_terminal_failed(prompt=prompt, prompt_seqs=prompt_seqs):
                result['ok'] = False
        elif result['ok'] and terminal.failed(output, allow_untyped=not has_prose_answer):
            result['ok'] = False
        # Also cover pretty-printed JSON and buffered output without observer callbacks.
        detected = (observer or terminal).context_overflow or _buffered_context(
            output.get('stdout', ''), prompt, prompt_seqs)
        _check_context(result, output, detected, prompt, prompt_seqs=prompt_seqs, observer=stderr, answer=answer_text)
        result['answer'] = answer_text if result['ok'] else ''
        result.update(model=model, reasoning_effort=effort)
        if not full_access:
            _check_codex_sandbox(result, output, 'answer', observer.detected if observer is not None else False)
        classify_stdin = (result.get('stdin_error') and result.get('exit_code')
                          and not result.get('unsettled') and result.get('error_kind') != 'sandbox-mismatch')
        if not result['ok'] and ('error' not in result or classify_stdin):
            _classify_failure('codex', result, output, prompt, observer=observer, prompt_seqs=prompt_seqs)
        return result
    finally:
        os.unlink(output_path)


def codex_review_exec(cwd, timeout, target, value=None, model=None, reasoning_effort=None, cancel=None, on_spawn=None, job_name=None):
    """Run native `codex exec ... review` with full config/rules/sandbox isolation."""
    depth()
    model, effort = selection('codex', model, reasoning_effort)
    directory = private_dir(STATE / 'runtime')
    fd, output_path = tempfile.mkstemp(prefix='review-', dir=str(directory))
    os.close(fd)
    try:
        args = ['exec', '-s', 'read-only', '-C', cwd, '--ephemeral', '--skip-git-repo-check',
                '-o', output_path, '-c', 'approval_policy="never"']
        if pc.IS_WINDOWS:
            args += ['-c', 'windows.sandbox="unelevated"']
        args += codex_options(model, effort)
        args += ['review', '--' + target] + ([value] if value else [])
        kw = _spawn_kwargs(on_spawn, job_name)
        fallback = _AnswerBuffer()
        terminal = _CodexTerminalObserver()
        stderr = _StderrContextObserver(None)
        kw['stderr_observer'] = stderr

        def observe(data):
            fallback.feed(data)
            terminal(data)

        result, output = run_cli('codex', args, cwd, timeout, cancel=cancel, stdout_observer=observe, **kw)
        text = _read_final(output_path, result, 'review').strip()
        has_prose_review = bool(text) and not text.startswith('{')
        if result['ok'] and terminal.failed(output, allow_untyped=not has_prose_review):
            result['ok'] = False
        if not text:
            if not fallback.total:
                fallback.append(output['stdout'])
            text = fallback.finish(result, 'review').strip()
        detected = terminal.context_overflow or _buffered_context(output['stdout'], None, None)
        _check_context(result, output, detected, observer=stderr, answer=text)
        result['review'] = text if result['ok'] else ''
        result.update(model=model, reasoning_effort=effort)
        if result['ok'] and not result['review']:
            result.update(ok=False, error='Codex review returned no review text')
        _check_codex_sandbox(result, output, 'review')
        if not result['ok'] and 'error' not in result:
            _classify_failure('codex', result, output)
        return result
    finally:
        os.unlink(output_path)


def _run_with_settings(engine, args, cwd, timeout, **kw):
    """Keep JSON quotes out of Windows wrapper arguments and close the file before spawn."""
    if not pc.IS_WINDOWS:
        return run_cli(engine, args, cwd, timeout, **kw)
    index = args.index('--settings') + 1
    directory = private_dir(STATE / 'runtime')
    fd, path = tempfile.mkstemp(prefix=engine + '-settings-', suffix='.json', dir=directory)
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as stream:
            stream.write(args[index])
        args[index] = path
        return run_cli(engine, args, cwd, timeout, **kw)
    finally:
        Path(path).unlink(missing_ok=True)


class _LargeEvent:
    """Project oversized JSON into just the fields used by the engine protocols.

    Used for records that outgrow the diagnostic buffer and multiline JSON.
    Skip nested tool payloads without retaining them, even inside one huge string.
    """
    FIELDS = {'type', 'event', 'level', 'severity', 'status', 'is_error', 'error', 'part', 'text',
              'response', 'answer', 'result'} | _HTTP_NUMERIC_KEYS | _CONTEXT_KEYS | set(_CONTEXT_CONTAINERS)
    STRING_RUN = re.compile(r'[^"\\]+')
    ATOM = re.compile(r'[^,\]}\s]+')

    def __init__(self):
        self.buf = ''
        self.pos = 0
        self.complete = False
        self.parser = self._parse()
        next(self.parser)
        self.decoder = codecs.getincrementaldecoder('utf-8')('replace')

    def feed(self, data):
        chunk = self.decoder.decode(data)
        if chunk:
            self.parser.send(chunk)

    def finish(self):
        self.feed(b' ')  # Terminate a final scalar.
        try:
            self.parser.send('')
        except StopIteration as done:
            return done.value
        raise ValueError

    def _more(self):
        self.buf = self.buf[self.pos:] + (yield)
        self.pos = 0

    def _peek(self, *, outer=False):
        while True:
            if self.pos == len(self.buf):
                yield from self._more()
                if not self.buf:
                    return ''
            ch = self.buf[self.pos]
            # Match json.loads(raw.strip()) at document edges only.
            if ch not in ' \r\n\t' and not (outer and ch.isspace()):
                return ch
            self.pos += 1

    def _need(self, count):
        while len(self.buf) - self.pos < count:
            before = len(self.buf) - self.pos
            yield from self._more()
            if len(self.buf) == before:
                raise ValueError

    def _escape_size(self):
        yield from self._need(2)
        if self.buf[self.pos + 1] != 'u':
            return 2
        yield from self._need(6)
        if not 0xd800 <= int(self.buf[self.pos + 2:self.pos + 6], 16) <= 0xdbff:
            return 6
        # Don't wait for another code unit if the string ends in a lone high surrogate.
        for offset, char in enumerate('\\u', 6):
            yield from self._need(offset + 1)
            if self.buf[self.pos + offset] != char:
                return 6
        yield from self._need(12)
        return 12 if 0xdc00 <= int(self.buf[self.pos + 8:self.pos + 12], 16) <= 0xdfff else 6

    def _string(self, answer=False):
        self.pos += 1
        value = _AnswerBuffer() if answer else ''
        while True:
            if self.pos == len(self.buf):
                yield from self._more()
                if not self.buf:
                    raise ValueError
            if self.buf[self.pos] == '"':
                self.pos += 1
                return value
            run = self.STRING_RUN.match(self.buf, self.pos)
            if run:
                piece = self.buf[self.pos:run.end()]
                self.pos = run.end()
                if re.search(r'[\x00-\x1f]', piece):
                    raise ValueError
            else:
                n = yield from self._escape_size()
                piece = json.loads('"' + self.buf[self.pos:self.pos + n] + '"')
                self.pos += n
            if answer:
                value.append(piece)
            elif len(value) < 128:
                value += piece[:128 - len(value)]

    def _value(self, key=None, depth=0):
        ch = yield from self._peek(outer=depth == 0)
        if ch == '"':
            return (yield from self._string(key in ('result', 'answer', 'response', 'text')))
        if ch in ('{', '['):
            self.pos += 1
            close = '}' if ch == '{' else ']'
            project = depth == 0 or (depth <= 4 and key in _CONTEXT_CONTAINERS + ('answer',))
            obj = {}
            if (yield from self._peek()) == close:
                self.pos += 1
                return obj if ch == '{' else []
            while True:
                name = None
                if ch == '{':
                    if (yield from self._peek()) != '"':
                        raise ValueError
                    name = yield from self._string()
                    if (yield from self._peek()) != ':':
                        raise ValueError
                    self.pos += 1
                keep = project and name in self.FIELDS
                if name == 'text' and obj.get('type', 'text') != 'text':
                    keep = False
                val = yield from self._value(name if keep else None, depth + 1)
                if keep:
                    obj[name] = val
                sep = yield from self._peek()
                self.pos += 1
                if sep == close:
                    # A nonempty error object must stay truthy even if all its fields were skipped.
                    return obj if project and (obj or key != 'error') else True
                if sep != ',':
                    raise ValueError
        atom = ''
        while True:
            m = self.ATOM.match(self.buf, self.pos)
            if m:
                atom += m.group()
                self.pos = m.end()
            if len(atom) > 128:
                raise ValueError
            if self.pos < len(self.buf):
                return json.loads(atom)
            yield from self._more()
            if not self.buf:
                raise ValueError

    def _parse(self):
        value = yield from self._value()
        self.complete = True
        if (yield from self._peek(outer=True)):
            raise ValueError
        return value


class _RecordStream:
    """Buffer one physical record, switching to projection for oversized JSON."""
    large_event = _LargeEvent

    def __init__(self):
        self.limit = max_diag_bytes()
        self.context_overflow = False
        self._reset_record()

    def _reset_record(self):
        self.line = bytearray()
        self.large = None
        self.multiline = False
        self.invalid = False

    def _feed(self, parts):
        for index, part in enumerate(parts):
            if index:
                self._end_line()
            if not part or self.invalid:
                continue
            if not self.large and len(self.line) + len(part) <= self.limit:
                self.line.extend(part)
                continue
            try:
                if not self.large:
                    self.large = self.large_event()
                    for offset in range(0, len(self.line), 65536):
                        self.large.feed(self.line[offset:offset + 65536])
                    self.line.clear()
                self.large.feed(part)
            except (ValueError, RecursionError) as exc:
                self.invalid = RecursionError if isinstance(exc, RecursionError) else ValueError


class _CodexEvent(_LargeEvent):
    FIELDS = {'type', 'event', 'level', 'severity', 'status', 'is_error', 'error'} | _HTTP_NUMERIC_KEYS | _CONTEXT_KEYS | set(_CONTEXT_CONTAINERS)


_CLI_LABEL = re.compile(
    r'^(?:\[?\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:?\d{2})?\]?\s+)?'
    r'(?:(?i:\[(?:error|err|warning|warn|fatal|api error|cli error|413)\])(?:\s*[:-]\s*|\s+)'
    r'|(?i:(?:error|err|warning|warn|fatal|api error|cli error|413))\s*[:-]\s*'
    r'|(?:ERROR|ERR|WARNING|WARN|FATAL)\s+)'
)
_QUOTED_CONTEXT = re.compile(r'''"[^"]*"|(?<!\w)'[^']*'|`[^`]*`|“[^”]*”|‘[^’]*’''')


def _explicit_context(line):
    label = _CLI_LABEL.match(line)
    if label:
        return bool(_CONTEXT_RE.search(_QUOTED_CONTEXT.sub('…', line[label.end():])))
    return bool(_CONTEXT_RE.match(line))


class _StderrContextObserver(_RecordStream):
    """Keep protocol evidence and a bounded set of possible final-answer echoes."""
    large_event = _CodexEvent

    def __init__(self, prompt_seqs):
        super().__init__()
        self.limit = _SandboxObserver.LIMIT
        self.prompt_seqs = prompt_seqs
        self.pairs = getattr(prompt_seqs, 'adj_line_pairs', ())
        self.previous = self.pending = self.fence = None
        self.seen = self.failed_context = False
        self.candidates = set()
        self.skip_tail = False

    def __call__(self, data):
        self.seen = True
        for index, part in enumerate(data.split(b'\n')):
            if index:
                self._end_line()
                self.skip_tail = False
            if self.skip_tail:
                continue
            if not self.large and len(self.line) + len(part) > self.limit:
                # Project oversized JSON, but keep the anchored diagnostic prefix
                # of oversized plaintext until its physical newline.
                if not self.line.lstrip().startswith(b'{'):
                    self.line.extend(part[:self.limit - len(self.line)])
                    self.skip_tail = True
                    continue
            self._feed((part,))

    def _commit_pending(self):
        if self.pending is None:
            return
        structured, explicit, digest = self.pending
        self.pending = None
        self.failed_context = True
        if structured:
            self.context_overflow = True
        elif explicit:
            self.candidates.add(digest)
            if len(self.candidates) > 16:
                # More distinct diagnostics than we can safely reconcile.
                self.context_overflow = True

    def _end_line(self):
        try:
            line = self.line.decode('utf-8', errors='replace')
            s = line.strip()
            if not s and not self.large:
                return
            # Delay one record so either half of an adjacent prompt pair is ignored.
            digest = _line_digest(s) if self.pairs else None
            echoed = (self.previous, digest) in self.pairs
            self.previous = digest
            before, self.fence = self.fence, _next_fence(self.fence, line)
            if echoed:
                self.pending = None
                return
            self._commit_pending()
            if before or self.fence or self.invalid or self.context_overflow:
                return
            if self.large or s.startswith('{'):
                obj = self.large.finish() if self.large else _strict_json_loads(s)
                if _context_event(obj, prompt_seqs=self.prompt_seqs) and not _echoed_line_indices([s], self.prompt_seqs):
                    self.pending = (True, False, None)
            elif _CONTEXT_RE.search(s):
                cleaned = _strip_prompt_echo_spans(s, prompt_seqs=self.prompt_seqs)
                if _CONTEXT_RE.search(cleaned):
                    self.pending = (False, _explicit_context(s), digest or _line_digest(s))
        except (ValueError, RecursionError):
            pass
        finally:
            self._reset_record()

    def finish(self, raw, answer, ok):
        if not self.seen and raw:
            self(raw.encode('utf-8', errors='replace'))
        self._end_line()
        self._commit_pending()
        if not ok:
            return self.failed_context
        if self.candidates:
            for line in answer.split('\n'):
                self.candidates.discard(_line_digest(line))
        return self.context_overflow or bool(self.candidates)


class _CodexTerminalObserver(_RecordStream):
    """Track terminal transitions before eviction, deferring bare errors until -o is read."""
    large_event = _CodexEvent

    def __init__(self, prompt_seqs=None):
        super().__init__()
        self.limit = min(self.limit, _SandboxObserver.LIMIT)
        self.prompt_seqs = prompt_seqs
        self.pairs = getattr(prompt_seqs, 'adj_line_pairs', ())
        self.previous = None
        self.fence = None
        self.pure_json = True
        self.typed_failed = self.bare_failed = False
        self.before_previous = (False, False)

    def __call__(self, data):
        self._feed(data.split(b'\n'))

    def _end_line(self):
        try:
            line = self.line.decode('utf-8', errors='replace').rstrip('\r')
            s = line.strip()
            if not s and not self.large:
                return
            if self.invalid or (s and not s.startswith(('{', '}', ']', '"'))):
                self.pure_json = False
            previous, self.fence = self.fence, _next_fence(self.fence, line)
            if previous or self.fence:
                return
            if self.pairs:
                digest = _line_digest(s) if s else None
                echoed = (self.previous, digest) in self.pairs
                self.previous = digest
                if echoed:
                    # Both lines belong to the prompt. Undo the preceding transition.
                    self.typed_failed, self.bare_failed = self.before_previous
                    return
                self.before_previous = self.typed_failed, self.bare_failed
            if self.invalid or (not self.large and not s.startswith('{')):
                return
            obj = self.large.finish() if self.large else _strict_json_loads(s)
            if not isinstance(obj, dict):
                return
            kind = str(obj.get('type', '')).strip().lower()
            if _context_event(obj, prompt_seqs=self.prompt_seqs) and not _echoed_line_indices([s], self.prompt_seqs):
                self.context_overflow = True
            if kind not in _FAILED_TYPES and kind not in ('', 'result', 'turn.completed'):
                return
            if not kind and not _is_failed_envelope(obj):
                return
            if self.prompt_seqs and _echoed_line_indices([s], self.prompt_seqs):
                return
            if not kind:
                self.bare_failed = True
            else:
                self.typed_failed = kind in _FAILED_TYPES or (kind == 'result' and _is_failed_envelope(obj))
                self.bare_failed = False
        except (ValueError, RecursionError):
            pass
        finally:
            self._reset_record()

    def failed(self, output, *, allow_untyped):
        self._end_line()
        return (self.typed_failed or (allow_untyped and self.pure_json and self.bare_failed)
                or _stdout_has_terminal_failure(output.get('stdout', ''), prompt_seqs=self.prompt_seqs,
                                                allow_untyped=allow_untyped))


class _EngineStream(_RecordStream):
    """Collect answers independently of the retained diagnostics."""
    def __init__(self, engine, prompt=None):
        super().__init__()
        self.prompt = prompt
        self.stderr = _StderrContextObserver(_prompt_token_sequences(prompt))
        self.engine = engine
        self.answer = _AnswerBuffer()
        self.seen = False
        self.records = 0
        self.legacy = None
        self.event = None
        self.error = None
        self._opencode_break = False
        self._opencode_part_id = None

    def _append_opencode_text(self, value, *, part_id=None, force_break=False):
        empty = (value.total == 0) if isinstance(value, _AnswerBuffer) else (value == '')
        if empty:
            return
        need_break = (self._opencode_break or force_break or
                      (part_id is not None and self._opencode_part_id is not None and part_id != self._opencode_part_id))
        if need_break and self.answer.total:
            tail = self.answer.tail or self.answer.head
            starts_nl = ((value.head[:1] == b'\n' or value.head[:2] == b'\r\n')
                         if isinstance(value, _AnswerBuffer) else value.startswith(('\n', '\r\n')))
            if not (tail and tail[-1] == 10) and not starts_nl:
                self.answer.append('\n')
        self._opencode_break = False
        if part_id is not None:
            self._opencode_part_id = part_id
        self.answer.append(value)

    def __call__(self, data):
        self.seen = True
        if self.engine == 'deepseek':
            # dsh emits one document or a plain answer. Never parse individual examples in prose.
            self.answer.feed(data)
            self._feed((data,))
        else:
            self._feed(data.split(b'\n'))

    def _end_line(self, final=False):
        try:
            if self.invalid:
                raise self.invalid
            # Only an explicit pretty-print opener permits continuation across LF.
            # An oversized NDJSON record always ends here, even if malformed.
            if self.engine != 'opencode' and not final:
                if not self.large and self.line.strip() == b'{':
                    self.multiline = True
                    self.large = _LargeEvent()
                    self.large.feed(self.line)
                    self.line.clear()
                if self.multiline:
                    self.large.feed(b'\n')
                    if not self.large.complete:
                        return
            if self.large:
                event = self.large.finish()
            elif self.line.strip():
                event = json.loads(self.line.decode('utf-8', errors='replace').strip())
            else:
                self.line.clear()
                return
            self.records += 1
            self._accept(event)
        except (ValueError, RecursionError) as exc:
            self.records += 1
            if self.engine == 'deepseek' and isinstance(exc, RecursionError):
                self.error = 'DeepSeek Harness returned invalid JSON result'
            if self.engine == 'opencode':
                self.error = 'OpenCode emitted malformed JSON event'
        self._reset_record()

    def _accept(self, event):
        if not isinstance(event, dict):
            if self.engine == 'opencode':
                self.error = 'OpenCode emitted non-object JSON event'
            return
        if _context_event(event, self.prompt):
            self.context_overflow = True
        if _is_failed_envelope(event) or event.get('event') == 'error':
            self.error = 'OpenCode reported an error event' if self.engine == 'opencode' else 'engine reported an error'
        if self.engine == 'deepseek':
            self.event = event
        elif self.engine == 'opencode':
            self.event = True
            kind = event.get('type')
            if kind == 'text':
                part = event.get('part')
                if isinstance(part, dict) and part.get('type', 'text') == 'text' and isinstance(
                        part.get('text'), (str, _AnswerBuffer)):
                    pid = part.get('id') if isinstance(part.get('id'), str) else None
                    self._append_opencode_text(part['text'], part_id=pid)
                elif isinstance(event.get('text'), (str, _AnswerBuffer)):
                    self._append_opencode_text(event['text'])
            elif kind == 'result' and isinstance(event.get('result'), (str, _AnswerBuffer)):
                self._append_opencode_text(event['result'], force_break=True)
            elif kind in ('step_start', 'step_finish', 'tool_use', 'tool_call', 'tool_result') and self.answer.total:
                self._opencode_break = True
        elif self.engine == 'agy' and event.get('event', event.get('type')) == 'text':
            if isinstance(event.get('text'), (str, _AnswerBuffer)):
                self.answer.append(event['text'])
        elif self.engine == 'agy' and event.get('event') == 'result' and isinstance(event.get('result'), dict):
            self.event = event['result']
            if _is_failed_envelope(self.event) or self.event.get('status') not in (
                    None, 'SUCCESS', 'success', 'completed', 'ok'):
                self.error = 'AGY reported an error'
        elif self.engine == 'agy':
            # A legacy response is valid only if it occupies the entire output.
            if 'event' not in event:
                self.legacy = event
        elif any(key in event for key in ('response', 'result', 'answer')):
            self.event = event

    def finish(self, result, output):
        raw = output['stdout']
        if not self.seen and raw:
            self(raw.encode('utf-8', errors='replace'))
        self._end_line(final=True)
        if (self.engine not in ('deepseek', 'opencode') and not result.get('stdout_truncated')
                and self.records != 1 and self.event is None and raw.strip().startswith('{')):
            try:
                document = json.loads(raw.strip())
                self.records = 1
                self._accept(document)
            except (ValueError, RecursionError):
                pass
        try:
            answer = self._final_answer(result)
        except (ValueError, TypeError, AttributeError, RecursionError):
            _check_context(result, output, self.context_overflow, self.prompt, observer=self.stderr)
            raise
        _check_context(result, output, self.context_overflow, self.prompt, observer=self.stderr, answer=answer)
        if result.get('error_kind') == 'context-overflow':
            self.error = _CONTEXT_ERROR
            return ''
        return answer

    def _final_answer(self, result):
        if self.engine == 'opencode':
            if self.event is None and not self.error:
                self.error = 'OpenCode returned no JSON events'
            return '' if self.error else self.answer.finish(result)
        if self.engine == 'agy' and self.records == 1 and self.event is None:
            self.event = self.legacy
        if self.error:
            raise ValueError
        if self.event is None:
            if self.engine == 'deepseek':
                return self.answer.finish(result)
            raise ValueError
        event = self.event
        if self.engine == 'agy':
            if event.get('status') not in (None, 'SUCCESS', 'success', 'completed', 'ok'):
                self.error = 'AGY reported an error'
                raise ValueError
            value = event.get('response', event.get('result', event.get('answer', '')))
            if isinstance(value, dict):
                value = value.get('text', value)
            if not value and self.answer.total:
                return self.answer.finish(result)
        else:
            value = event.get('result', event.get('response', event.get('answer', '')))
        answer = _AnswerBuffer()
        answer.append(value)
        return answer.finish(result)


def _agy_stdin_payload(prompt):
    return json.dumps({'event': 'user', 'message': {'content': prompt}}, ensure_ascii=False) + '\n'


def serialized_stdin_bytes(engine, prompt, *, write=False, full_access=False):
    if engine not in ENGINES:
        raise BridgeError('unknown engine')
    if not isinstance(prompt, str):
        raise BridgeError('prompt must be a string')
    if engine == 'deepseek':
        return 0
    payload = _agy_stdin_payload(prompt) if engine == 'agy' else prompt
    return len(payload.encode('utf-8'))


def agy_exec(prompt, cwd, timeout, model=None, effort=None, write=False, cancel=None, on_spawn=None,
             full_access=False, job_name=None, extra_env=None, *, child_umask=None):
    depth()
    if full_access:
        require_full_access('agy', write)
    child_umask = _validated_child_umask(child_umask, full_access)
    extra_env = _validated_extra_env(extra_env, full_access)
    requested_model = model if model is not None else os.environ.get('AI_BRIDGE_AGY_MODEL', DEFAULT_MODELS['agy'])
    model, effort = selection('agy', model, effort)
    preflight_engine('agy', prompt, write=write, full_access=full_access)
    formats = ['--input-format', 'stream-json', '--output-format', 'stream-json']
    if full_access:
        args = ['--no-server', '--mode', 'auto', '--dangerously-skip-permissions'] + formats + [
            '--disable-slash-commands', '--log-file', pc.DEVNULL_PATH]
        settings = {'agentMode': 'auto',
                    'permissions': {'deny': ['mcp(*)']},
                    'allowNonWorkspaceAccess': True,
                    'enableTerminalSandbox': False}
    else:
        args = ['--no-server', '--mode', 'accept-edits' if write else 'plan'] + formats + [
            '--disable-slash-commands', '--log-file', pc.DEVNULL_PATH, '--sandbox']
        if write:
            pdir = _validated_progress_dir()
            if pdir is not None:
                args += ['--add-dir', str(pdir)]
        deny = ['mcp(*)', 'execute_url(*)', 'read_url(*)']
        if not write:
            deny += ['write_file(*)', 'command(*)']
        settings = {'agentMode': 'accept-edits' if write else 'plan',
                    'permissions': {'deny': deny}, 'allowNonWorkspaceAccess': False,
                    'enableTerminalSandbox': True,
                    'toolPermission': 'proceed-in-sandbox'}
    args += ['--settings', json.dumps(settings, separators=(',', ':'))]
    args += model_flag('--model', model) + ['--effort', effort]
    kw = _spawn_kwargs(on_spawn, job_name, full_access=full_access, child_umask=child_umask)
    if full_access:
        kw['extra_env'] = {**(extra_env or {}), **full_access_env_extra()}
    args.append('-p=')
    kw['stdin_text'] = _agy_stdin_payload(prompt)
    stream = _EngineStream('agy', prompt)
    kw['stdout_observer'] = stream
    kw['stderr_observer'] = stream.stderr
    result, output = _run_with_settings('agy', args, cwd, timeout, cancel=cancel, **kw)
    result.update(model=model, effort=effort)
    if requested_model != model:
        result['requested_model'] = requested_model
    try:
        result['answer'] = stream.finish(result, output)
        if result['ok'] and not result['answer']:
            result.update(ok=False, error='AGY JSON contained no answer')
    except (ValueError, AttributeError, TypeError, RecursionError):
        message = 'AGY reported an error' if stream.error else 'AGY returned no valid JSON result'
        result.update(ok=False, answer='')
        result.setdefault('error', message)
    if not result['ok']:
        _classify_failure('agy', result, output, prompt)
        result['answer'] = ''
    return result


def claude_exec(prompt, cwd, timeout, model=None, effort=None, write=False, cancel=None, on_spawn=None,
                full_access=False, job_name=None, extra_env=None, *, child_umask=None):
    """Run Claude Code with inherited MCPs, hooks, plugins, and user settings sealed off."""
    depth()
    if full_access:
        require_full_access('claude', write)
    child_umask = _validated_child_umask(child_umask, full_access)
    extra_env = _validated_extra_env(extra_env, full_access)
    model, effort = selection('claude', model, effort)
    args = ['-p', '--output-format', 'json', '--no-session-persistence',
            '--strict-mcp-config', '--disable-slash-commands',
            '--permission-prompts', 'none'] + model_flag('--model', model) + ['--effort', effort]
    if full_access:
        # Operator opted into no-sandbox landing: hooks/user settings stay sealed, permissions bypassed.
        args += ['--setting-sources', '', '--settings', json.dumps({'disableAllHooks': True}, separators=(',', ':')),
                 '--tools', 'Read,Edit,Write,Glob,Grep,Bash', '--permission-mode', 'bypassPermissions']
    elif not write:
        # --restricted strips command/code/web tools, ignores user/project/local settings,
        # and confines file tools to cwd; --settings additionally disables all hooks.
        args += ['--restricted', '--settings', json.dumps({'disableAllHooks': True}, separators=(',', ':')),
                 '--tools', 'Read,Glob,Grep', '--permission-mode', 'dontAsk']
    else:
        settings = {'disableAllHooks': True,
                    'sandbox': {'enabled': True,
                                'failIfUnavailable': True,
                                'allowUnsandboxedCommands': False,
                                'autoAllowBashIfSandboxed': True}}
        args += ['--setting-sources', '', '--settings', json.dumps(settings, separators=(',', ':')),
                 '--tools', 'Read,Edit,Write,Glob,Grep,Bash', '--permission-mode', 'acceptEdits']
    if write and not full_access:
        pdir = _validated_progress_dir()
        if pdir is not None:
            args += ['--add-dir', str(pdir)]
    kw = _spawn_kwargs(on_spawn, job_name, full_access=full_access, child_umask=child_umask)
    if full_access:
        kw['extra_env'] = {**(extra_env or {}), **full_access_env_extra()}
    stream = _EngineStream('claude', prompt)
    kw['stdout_observer'] = stream
    kw['stderr_observer'] = stream.stderr
    result, output = _run_with_settings('claude', args, cwd, timeout, stdin=prompt, cancel=cancel, **kw)
    result.update(model=model, effort=effort)
    try:
        result['answer'] = stream.finish(result, output)
        if not result['ok']:
            _classify_failure('claude', result, output, prompt)
            result['answer'] = ''
        if result['ok'] and not result['answer']:
            result.update(ok=False, error='Claude Code JSON contained no result')
    except (ValueError, AttributeError, TypeError, RecursionError):
        if not result['ok'] or stream.error:
            result['ok'] = False
            _classify_failure('claude', result, output, prompt)
            result['answer'] = ''
        else:
            result.update(ok=False, answer='', error='Claude Code returned no valid JSON result')
    return result


def _parse_opencode_output(raw):
    stream = _EngineStream('opencode')
    return stream.finish({}, {'stdout': raw}), stream.error


def preflight_engine(engine, prompt, write=False, *, full_access=False):
    """Check policy and the assembled prompt before dispatch and again before launch."""
    if engine not in ENGINES:
        raise BridgeError('unknown engine')
    if full_access:
        require_full_access(engine, write)
        pass_names = full_access_pass_names()
        if engine == 'opencode' and 'OPENCODE_CONFIG_CONTENT' in pass_names:
            raise BridgeError('AI_BRIDGE_FULL_ACCESS_PASS_ENV cannot forward OPENCODE_CONFIG_CONTENT')
    if engine == 'deepseek':
        if pc.IS_WINDOWS:
            # CreateProcess counts UTF-16 units, including argument escaping.
            quoted = subprocess.list2cmdline([prompt])
            if len(quoted.encode('utf-16-le', errors='surrogatepass')) > 60000:
                raise BridgeError('deepseek prompt exceeds Windows command-line limit (30000 chars); shorten the prompt')
        return require_deepseek_profile(write=write)
    if engine != 'opencode' or full_access:
        return
    if not write and os.environ.get('AI_BRIDGE_ALLOW_OPENCODE_APP_POLICY') != '1':
        raise BridgeError('opencode read-only tasks require AI_BRIDGE_ALLOW_OPENCODE_APP_POLICY=1 '
                          '(inherited OpenCode agent/MCP configs can override top-level permissions)')
    if write and os.environ.get('AI_BRIDGE_ALLOW_UNSANDBOXED_WRITE') != '1':
        raise BridgeError('opencode write tasks require AI_BRIDGE_ALLOW_UNSANDBOXED_WRITE=1 '
                          '(OpenCode has no OS kernel sandbox for shell commands)')


def opencode_exec(prompt, cwd, timeout, model=None, effort=None, write=False, cancel=None, on_spawn=None,
                  full_access=False, job_name=None, extra_env=None, *, child_umask=None):
    """Run OpenCode with explicit opt-in gates and inline OPENCODE_CONFIG_CONTENT policy."""
    depth()
    if full_access:
        require_full_access('opencode', write)
    child_umask = _validated_child_umask(child_umask, full_access)
    extra_env = _validated_extra_env(extra_env, full_access)
    model, effort = selection('opencode', model, effort)
    preflight_engine('opencode', prompt, write=write, full_access=full_access)
    effective_model = model[:-1] if model.endswith('#') else (model if '#' in model else model + '#' + effort)
    ro_perms = {
        '*': 'deny',
        'read': 'allow',
        'glob': 'allow',
        'grep': 'allow',
        'list': 'allow',
        'external_directory': 'deny',
        'edit': 'deny',
        'bash': 'deny',
        'webfetch': 'deny',
        'task': 'deny',
    }
    if full_access:
        config = {
            'permission': {
                'external_directory': 'allow',
                'webfetch': 'deny',
                'task': 'deny',
            },
            'mcp': {},
        }
        args = ['--format', 'json', '--auto', '--model', effective_model]
    elif not write:
        config = {
            'permission': ro_perms,
            'agent': {'plan': {'permission': ro_perms}, 'build': {'permission': ro_perms}},
            'mcp': {},
        }
        args = ['--agent', 'plan', '--format', 'json', '--model', effective_model]
    else:
        config = {
            'permission': {
                'external_directory': 'deny',
                'webfetch': 'deny',
                'task': 'deny',
            },
            'mcp': {},
        }
        args = ['--format', 'json', '--auto', '--model', effective_model]
    standalone = [] if os.environ.get('AI_BRIDGE_OPENCODE_OMIT_STANDALONE') == '1' else ['--standalone']
    args = ['run'] + standalone + args
    kw = _spawn_kwargs(on_spawn, job_name, full_access=full_access, child_umask=child_umask)
    stream = _EngineStream('opencode', prompt)
    kw['stdout_observer'] = stream
    kw['stderr_observer'] = stream.stderr
    if full_access:
        if extra_env and 'OPENCODE_CONFIG_CONTENT' in extra_env:
            raise BridgeError('extra_env cannot override OPENCODE_CONFIG_CONTENT')
        kw['extra_env'] = {**(extra_env or {}), **full_access_env_extra(),
                           'OPENCODE_CONFIG_CONTENT': json.dumps(config, separators=(',', ':'))}
    else:
        kw['extra_env'] = {'OPENCODE_CONFIG_CONTENT': json.dumps(config)}
    result, output = run_cli('opencode', args, cwd, timeout, prompt, cancel=cancel, **kw)
    result.update(model=effective_model, effort=effort)
    text = stream.finish(result, output)
    parse_err = stream.error
    result['answer'] = text.strip() if write else text
    if parse_err and result['ok']:
        result.update(ok=False, error=parse_err)
    elif result['ok'] and not result['answer'].strip():
        result.update(ok=False, error='OpenCode returned no final text output')
    if not result['ok']:
        _classify_failure('opencode', result, output, prompt)
        result['answer'] = ''
    return result


def require_deepseek_profile(write=False):
    """Validate an operator-selected profile before any worktree or process creation."""
    env_var = 'AI_BRIDGE_DEEPSEEK_WRITE_PROFILE' if write else 'AI_BRIDGE_DEEPSEEK_READONLY_PROFILE'
    profile = os.environ.get(env_var, '').strip()
    if not profile:
        raise BridgeError(
            'deepseek requires explicit ' + env_var +
            ' (upstream dsh --profile headless defaults to workspace-write and does not enforce read-only)')
    if not SAFE_PROFILE.fullmatch(profile):
        raise BridgeError('invalid ' + env_var + ' value')
    return profile


def deepseek_exec(prompt, cwd, timeout, model=None, effort=None, write=False, cancel=None, on_spawn=None, job_name=None):
    """Run dsh with an explicit verified profile; headless defaults to workspace-write."""
    depth()
    profile = preflight_engine('deepseek', prompt, write=write)
    model, effort = selection('deepseek', model, effort)
    args = ['--profile', profile, prompt]
    extra_env = {'DEEPSEEK_EFFORT': effort}
    if model != CLI_DEFAULT:
        extra_env['DEEPSEEK_MODEL'] = model
    kw = _spawn_kwargs(on_spawn, job_name)
    stream = _EngineStream('deepseek', prompt)
    kw['stdout_observer'] = stream
    result, output = run_cli('deepseek', args, cwd, timeout, cancel=cancel, extra_env=extra_env, **kw)
    result.update(model=model, effort=effort)
    # Plain dsh output has one transport line ending. Preserve any other
    # whitespace in read answers so the receipt can count the original text.
    try:
        raw = stream.finish(result, output)
        if stream.event is None:
            if write:
                raw = raw.strip()
            elif raw.endswith('\n'):
                before = len(raw)
                raw = raw[:-1].removesuffix('\r')
                if result.get('answer_truncated'):
                    result['answer_full_chars'] -= before - len(raw)
        result['answer'] = raw
    except (ValueError, RecursionError):
        result.update(ok=False, answer='', error='DeepSeek Harness reported an error')
    if result['ok'] and not result['answer'].strip():
        result.update(ok=False, error='DeepSeek Harness returned no output')
    if not result['ok']:
        _classify_failure('deepseek', result, output, prompt)
        result['answer'] = ''
    return result


def run_engine(engine, prompt, cwd, timeout, model=None, effort=None, write=False,
               cancel=None, progress=None, on_spawn=None, full_access=False, job_name=None, extra_env=None,
               *, child_umask=None):
    if engine not in ENGINES:
        raise BridgeError('unknown engine')
    if full_access:
        require_full_access(engine, write)
    child_umask = _validated_child_umask(child_umask, full_access)
    kw = dict(model=model, write=write, cancel=cancel, **_spawn_kwargs(on_spawn, job_name))
    if full_access:
        kw['full_access'] = True
        if child_umask is not None:
            kw['child_umask'] = child_umask
    if extra_env is not None:
        kw['extra_env'] = _validated_extra_env(extra_env, full_access)
    if engine == 'codex':
        if progress:
            kw['progress'] = progress
        result = codex_exec(prompt, cwd, timeout, reasoning_effort=effort, **kw)
    else:
        fn = globals()[engine + '_exec']
        if engine == 'opencode' and model is not None and model.endswith('#') and effort == 'none':
            effort = None
        result = fn(prompt, cwd, timeout, effort=effort, **kw)
    # jobs owns receipt sizing. Preserve the entire successful answer up to
    # the configured answer limit, including leading and trailing space.
    if not write and result['ok']:
        if cancel is not None and cancel.is_set():
            result.update(ok=False, answer='', error='request cancelled')
        elif not result['answer'].strip():
            result.update(ok=False, answer='', error=engine + ' returned a blank answer')
    return result
