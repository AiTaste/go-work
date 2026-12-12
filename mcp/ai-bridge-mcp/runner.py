"""Bounded subprocess lifecycle for multi-engine local coding agent bridges.

Supported engines:
  Tier 1 (OS-sandboxed & sealed configs): codex, claude (Claude Code)
  Tier 1.5 (OS-sandboxed, unsealed workspace/user hooks): agy
  Tier 2 (opt-in / profile-gated): opencode, deepseek (DeepSeek Harness)

Logs contain safe metadata only—never prompts, raw CLI output, or environment dumps.
Zero third-party dependencies (Python 3.9+ standard library only; POSIX only).
"""
import codecs
import functools
import hashlib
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

HOME = Path.home()
STATE = Path(os.environ.get('AI_BRIDGE_STATE_DIR', str(HOME / '.local/state/ai-bridge-mcp')))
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
FULL_ACCESS_ENGINES = ('codex', 'claude')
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


def full_access_env_extra():
    names = full_access_pass_names() + ['AI_BRIDGE_PROGRESS_FILE', 'AI_BRIDGE_PAUSE_FILE']
    return {name: os.environ[name] for name in names if name in os.environ}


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
    return os.pathsep.join(entry for entry in str(raw).split(os.pathsep) if entry and os.path.isabs(entry))


def default_path():
    fallback = str(HOME / '.local/bin') + ':/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin'
    custom = os.environ.get('AI_BRIDGE_PATH')
    if custom:
        cleaned = _sanitize_path(custom)
        if not cleaned:
            raise BridgeError('AI_BRIDGE_PATH must contain at least one absolute directory')
        return cleaned
    current = os.environ.get('PATH', '')
    cleaned = _sanitize_path(current)
    return cleaned or fallback


def resolve_binary(engine):
    if engine not in ENGINES:
        raise BridgeError('unknown engine')
    override = os.environ.get('AI_BRIDGE_' + engine.upper() + '_BIN')
    if override:
        path = Path(override).expanduser()
        if not path.is_file() or not os.access(str(path), os.X_OK):
            raise BridgeError('configured ' + engine + ' binary is not executable')
        return str(path.resolve())
    search_path = default_path()
    for candidate in DEFAULT_BINARIES[engine]:
        found = shutil.which(candidate, path=search_path)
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


def _check_owned_dir(path):
    st = os.lstat(str(path))
    if stat.S_ISLNK(st.st_mode) or not stat.S_ISDIR(st.st_mode):
        raise BridgeError('private directory must be a real directory, not a symlink')
    if st.st_uid != os.getuid():
        raise BridgeError('private directory must be owned by current user')
    if st.st_mode & 0o077:
        os.chmod(str(path), 0o700)
        st = os.lstat(str(path))
        if st.st_mode & 0o077:
            raise BridgeError('private directory permissions must be 0700')


def private_dir(path):
    """Create and verify a UID-owned 0700 directory with no symlink traversal in created suffix."""
    path = Path(path)
    if not path.is_absolute():
        raise BridgeError('private directory must be absolute')
    # Reject symlinks anywhere along the target path once inside existing parents that match user/state trees.
    cur = Path(path.anchor)
    for part in path.parts[1:]:
        cur = cur / part
        if os.path.lexists(str(cur)):
            st = os.lstat(str(cur))
            if stat.S_ISLNK(st.st_mode):
                # Allow OS-level system symlinks (e.g. /var -> /private/var, /tmp -> /private/tmp)
                # only for top-level system directories; forbid user-level symlink redirections.
                if len(cur.parts) > 2:
                    raise BridgeError('symlink component refused in private directory path')
                cur = Path(os.path.realpath(str(cur)))
        else:
            try:
                os.mkdir(str(cur), 0o700)
            except FileExistsError:
                st = os.lstat(str(cur))
                if stat.S_ISLNK(st.st_mode):
                    raise BridgeError('symlink component refused in private directory path')
    _check_owned_dir(cur)
    return cur


def _resolve_top_os_alias(path):
    """Resolve only a top-level OS symlink (e.g. /tmp -> /private/tmp); never follow deeper links."""
    path = Path(path)
    if not path.is_absolute() or '..' in path.parts:
        raise BridgeError('state directory must be absolute')
    parts = path.parts[1:]
    if not parts:
        raise BridgeError('state directory must not be root')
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
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
    state = _resolve_top_os_alias(STATE)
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
    if not raw_path.is_absolute() or str(raw_path) != raw or '..' in raw_path.parts:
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
    except (OSError, BridgeError):
        return None


def metadata(kind, data):
    directory = private_dir(STATE / 'logs')
    path = directory / (time.strftime('%Y%m%dT%H%M%S') + '-' + kind + '-' + uuid.uuid4().hex + '.json')
    fd = os.open(str(path), os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, 'w') as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    return str(path)


def cwd_path(value):
    if not isinstance(value, str) or not os.path.isabs(value) or '\x00' in value:
        raise BridgeError('cwd/repo_path must be an absolute directory path')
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


def stop_group(proc, grace=3):
    """Settle the entire process group; raise BridgeError if live members remain or cannot be verified."""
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


def _execute(argv, cwd, timeout, env, stdin='', cancel=None, progress=None, on_spawn=None):
    """Internal seam for tests; public callers execute only validated engine binaries."""
    if cancel is not None and cancel.is_set():
        return dict(ok=False, exit_code=None, timed_out=False, error='request cancelled'), {'stdout': '', 'stderr': ''}
    if timeout <= 0:
        return dict(ok=False, exit_code=None, timed_out=True, error='timed out before execution'), {'stdout': '', 'stderr': ''}
    start = time.monotonic()
    proc = subprocess.Popen(argv, cwd=cwd, env=env, stdin=subprocess.PIPE,
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE, start_new_session=True)
    if on_spawn:
        try:
            on_spawn(proc.pid)
        except Exception:
            pass
    chunks = {'stdout': bytearray(), 'stderr': bytearray()}
    overflow = threading.Event()

    def drain(stream, name):
        while True:
            data = stream.read1(65536)
            if not data:
                break
            if progress and name == 'stdout':
                progress(data)
                continue
            room = MAX_OUTPUT - len(chunks[name])
            chunks[name].extend(data[:max(room, 0)])
            if len(data) > room:
                overflow.set()
        stream.close()

    def feed():
        try:
            if stdin:
                proc.stdin.write(stdin.encode('utf-8'))
                proc.stdin.flush()
        except (BrokenPipeError, OSError):
            pass
        finally:
            proc.stdin.close()

    threads = [threading.Thread(target=drain, args=(proc.stdout, 'stdout'), daemon=True),
               threading.Thread(target=drain, args=(proc.stderr, 'stderr'), daemon=True),
               threading.Thread(target=feed, daemon=True)]
    for thread in threads:
        thread.start()
    timed_out = cancelled = settled = False
    settle_error = None
    try:
        while proc.poll() is None:
            timed_out = time.monotonic() - start >= timeout
            cancelled = bool(cancel and cancel.is_set())
            if timed_out or cancelled or overflow.is_set():
                try:
                    stop_group(proc)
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
                stop_group(proc)
            except BridgeError as exc:
                settle_error = settle_error or str(exc)
        for thread in threads:
            thread.join(4)
    result = {'ok': (proc.returncode == 0 and not timed_out and not cancelled
                     and not overflow.is_set() and not settle_error),
              'exit_code': proc.returncode, 'timed_out': timed_out,
              'duration_ms': round((time.monotonic() - start) * 1000)}
    if cancelled:
        result['error'] = 'request cancelled'
    if overflow.is_set():
        result['error'] = 'subprocess output limit exceeded'
    if settle_error:
        result['error'] = settle_error
        result['unsettled'] = True
        result['unsettled_pgid'] = proc.pid
    return result, {key: value.decode('utf-8', errors='replace') for key, value in chunks.items()}


def check_required_process():
    required = os.environ.get('AI_BRIDGE_REQUIRED_PROCESS', '').strip()
    if not required:
        return
    if required.startswith('-') or not SAFE_TOKEN.fullmatch(required):
        raise BridgeError('invalid AI_BRIDGE_REQUIRED_PROCESS name')
    pgrep = shutil.which('pgrep') or '/usr/bin/pgrep'
    escaped = re.sub(r'([.^$*+?{}\[\]\\|()])', r'\\\1', required)
    if subprocess.run([pgrep, '-x', '--', escaped], stdout=subprocess.DEVNULL,
                      stderr=subprocess.DEVNULL).returncode:
        raise BridgeError('required background process not running: ' + required)


def minimal_env(next_depth, engine=None, extra=None):
    env = {'HOME': str(HOME), 'PATH': default_path(), 'LANG': os.environ.get('LANG', 'en_US.UTF-8'),
           'TERM': 'dumb', 'AI_BRIDGE_DEPTH': str(next_depth)}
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
    if extra:
        env.update(extra)
    return env


def run_cli(engine, args, cwd, timeout, stdin='', cancel=None, progress=None, extra_env=None, on_spawn=None):
    current_depth = depth()
    binary = resolve_binary(engine)
    cwd = cwd_path(cwd)
    check_required_process()
    env = minimal_env(current_depth + 1, engine=engine, extra=extra_env)
    kw = {}
    if progress:
        kw['progress'] = progress
    if on_spawn:
        kw['on_spawn'] = on_spawn
    result, output = _execute([binary] + args, cwd, timeout, env, stdin, cancel, **kw)
    result['log_path'] = metadata(engine, dict(result, engine=engine,
        stdout_bytes=len(output['stdout'].encode()), stderr_bytes=len(output['stderr'].encode())))
    return result, output


_ORIG_RUN_CLI = run_cli


# Contract prefixes that CLIs may echo (including line-wrapped or truncated forms).
_CONTRACT_STARTS = (
    re.compile(r'\blocal\s+isolated\s+bridge\s+task\.', re.IGNORECASE),
    re.compile(r'\bfull-access\s+host\s+(?:landing|verify-only)\b', re.IGNORECASE),
)
_CONTRACT_TAILS = (
    re.compile(r'start\s+listeners\.', re.IGNORECASE),
    re.compile(r'blockers_or_anomalies\.', re.IGNORECASE),
)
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
_HTTP_NUMERIC_KEYS = frozenset({'code', 'status', 'status_code', 'http_status'})
_HEX_DIGITS = frozenset('0123456789abcdefABCDEF')
_JSON_STR_STOP_RE = re.compile(r'["\\\x00-\x1f]')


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


@functools.lru_cache(maxsize=1)
def _contract_token_sequences():
    """Return tokenized known bridge contracts for accurate wrapped/truncated contract echo stripping."""
    try:
        srv = sys.modules.get('server')
        if srv is None:
            import server as srv
        contracts = (srv.CONTRACT, srv.LAND_CONTRACT, srv.VERIFY_CONTRACT)
    except Exception:
        contracts = ()
    return tuple(tuple(t.lower() for t in _TOKEN_RE.findall(c)) for c in contracts if isinstance(c, str) and c.strip())


def _strip_contract_spans(text, *, preserve_newlines=False):
    """Remove complete, wrapped (including hyphen-wrapped), or truncated bridge contract echoes cleanly."""
    out = text
    contract_seqs = _contract_token_sequences()
    for start_re, tail_re in zip(_CONTRACT_STARTS, _CONTRACT_TAILS):
        max_span = 768 if 'local' in start_re.pattern else 4608
        parts = []
        pos = 0
        while True:
            m = start_re.search(out, pos)
            if not m:
                parts.append(out[pos:])
                break
            parts.append(out[pos:m.start()])
            window = out[m.start():m.start() + max_span]
            tail = tail_re.search(window)
            if tail:
                end_pos = m.start() + tail.end()
            else:
                json_cut = len(window)
                for delim in ('"', '}'):
                    idx = window.find(delim)
                    if idx != -1 and idx < json_cut:
                        json_cut = idx
                sub = window[:json_cut]
                toks = [(tm.start(), tm.end(), tm.group(0).lower()) for tm in _TOKEN_RE.finditer(sub)]
                best_end = 0
                for seq in contract_seqs:
                    ti = 0
                    si = 0
                    matched_end = 0
                    while ti < len(toks) and si < len(seq):
                        tv, sv = toks[ti][2], seq[si]
                        if tv == sv:
                            matched_end = toks[ti][1]
                            ti += 1
                            si += 1
                            continue
                        # Handle hyphen-wrapped compound words (e.g. `non-\nloopback` -> `non-loopback`).
                        if tv.endswith('-') and ti + 1 < len(toks):
                            joined_tok = tv + toks[ti + 1][2]
                            if joined_tok == sv:
                                matched_end = toks[ti + 1][1]
                                ti += 2
                                si += 1
                                continue
                            j_s, sv_s = joined_tok.rstrip(_TRAIL_PUNCT), sv.rstrip(_TRAIL_PUNCT)
                            if j_s and j_s == sv_s:
                                matched_end = toks[ti + 1][1]
                                ti += 2
                                si += 1
                                break
                        tv_s, sv_s = tv.rstrip(_TRAIL_PUNCT), sv.rstrip(_TRAIL_PUNCT)
                        if tv_s and tv_s == sv_s:
                            matched_end = toks[ti][1]
                            ti += 1
                            si += 1
                            break
                        break
                    if si >= 3 and matched_end > best_end:
                        best_end = matched_end
                if best_end > 0:
                    end_pos = m.start() + best_end
                else:
                    cut = json_cut
                    nl = sub.find('\n')
                    if nl != -1 and nl < cut:
                        cut = nl
                    end_pos = m.start() + cut
            if preserve_newlines:
                parts.append('\n' * out[m.start():end_pos].count('\n'))
            pos = end_pos
        out = ''.join(parts)
    return out


def _line_digest(line):
    return hashlib.blake2b(line.strip().encode('utf-8', errors='replace'), digest_size=16).digest()


class _PromptMeta(tuple):
    """Tuple of (toks, norm_toks, lps) carrying precomputed O(1) lookup tables."""
    def __new__(cls, seqs, exact_tok_set, adj_line_pairs):
        obj = super().__new__(cls, seqs)
        obj.exact_tok_set = exact_tok_set
        obj.adj_line_pairs = adj_line_pairs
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
    user_part = _strip_contract_spans(norm).strip()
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
    return _PromptMeta(seqs, frozenset(seen), frozenset(adj_pairs))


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
                    if (is_full and (k >= min_embedded_tokens or span_len >= min_embedded_chars)) or (k >= 3 and span_len >= 20):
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
    after_contract = _strip_contract_spans(norm_text)
    has_contract = after_contract != norm_text
    seqs = _prompt_token_sequences(prompt) if prompt_seqs is None else prompt_seqs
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
        spans = _find_token_echo_spans(out, seqs, require_full=False)
    return _apply_remove_spans(out, spans)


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
            is_err_obj = err_ctx or _is_failed_envelope(cur)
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
                if kl in _JSON_DIAG_KEYS or (is_err_obj and kl in ('result', 'response', 'answer', 'text')):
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
    contract_cleaned_lines = _strip_contract_spans(raw_non_json, preserve_newlines=True).split('\n')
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


def _failure_kind(engine, result, output, prompt=None, observer=None, *, prompt_seqs=None):
    """Classify transient CLI diagnostics in memory; return only a fixed vocabulary."""
    seqs = _prompt_token_sequences(prompt) if prompt_seqs is None else prompt_seqs
    stderr_texts, stderr_http = _extract_diagnostic_stream_typed(output.get('stderr', ''), prompt, prompt_seqs=seqs)
    stdout_texts, stdout_http = _extract_diagnostic_stream_typed(output.get('stdout', ''), prompt, prompt_seqs=seqs)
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
    if engine == 'codex' and (result.get('timed_out') or any(w in scan_text for w in _TIMEOUT_PHRASES)):
        return 'timeout'
    if engine == 'claude' and (any(word in scan_text for word in _CLAUDE_SANDBOX_WORDS)
            and any(word in scan_text for word in ('unavailable', 'not found', 'required', 'failed'))):
        return 'sandbox-unavailable'
    if engine in ('codex', 'opencode') and any(word in scan_text for word in _FLAG_CONFLICT_PHRASES):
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


_SANDBOX_FIELDS = frozenset({'sandbox', 'sandbox_mode', 'sandbox_policy'})
# Single-source-of-truth prefilter built directly from every phrase tuple and regex used by _failure_kind().
_OVERSIZED_DIAG_HIT_RE = re.compile(
    r'(?i)(?:' + '|'.join(
        [_HTTP_AUTH_STATUS_RE.pattern, _SOFT_MODEL_METADATA_RE.pattern]
        + [p.pattern for p in _HARD_MODEL_UNAVAILABLE_RES]
        + [p.pattern for p in _CREDENTIAL_AUTH_RES]
        + [re.escape(w) for w in (
            _TIMEOUT_PHRASES + _CLAUDE_SANDBOX_WORDS + _FLAG_CONFLICT_PHRASES + ('variant',)
            + _MODEL_UNAVAILABLE_PHRASES + _AUTH_PHRASES + _NETWORK_PHRASES
        )]
    ) + r')'
)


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
            if ch == '\r':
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


class _StreamingJsonMeta:
    """Chunk-boundary-invariant, RFC-8259-strict O(1)-memory streaming JSON metadata scanner for oversized lines."""
    MAX_DEPTH = 4096
    STR_CAP = 256
    MAX_SNIPPETS = 32
    HEAD_SNIPPETS = 8
    HTTP_CODE_LIMIT = 64
    HOLD_BACK = 128

    def __init__(self):
        self.reset()

    def reset(self):
        self.active = False
        self.closed_root = False
        self.broken = False
        # stack entries: [kind ('{'|'['), state, key_name, diag_ok_bool]
        self.stack = []
        self.in_str = False
        self.escape = False
        self.u_hex = None
        self.str_buf = []
        self.str_len = 0
        self.str_truncated = False
        self.sandbox_roll = ''
        self.diag_win = ''
        self.diag_tail = ''
        # Primitive state: either keyword ('kw') or unbounded O(1)-memory RFC-8259 number DFA ('num')
        self.prim_mode = None  # None | 'kw' | 'num'
        self.kw_buf = ''
        self.num_state = ''  # sign|zero|int|dot|frac|exp_sign|exp_digit|exp
        self.num_nonzero = False
        self.num_int_buf = ''  # first 8 digits of pure unsigned integer for HTTP status_code detection
        self.num_pure_int = True
        self.top_type = None
        self.top_status = None
        self.top_is_error = False
        self.top_http_err = False
        self.top_error_container_depth = None
        self.http_codes = []
        self.diag_snippets = []
        self.sandbox_top_depth = None
        self.sandbox_nested_depth = None
        self.top_sandbox_danger = False
        self.nested_sandbox_danger = False

    def _in_direct_sandbox_val(self):
        return (bool(self.stack) and self.stack[-1][0] == '{'
                and self.stack[-1][1] == 'val' and (self.stack[-1][2] or '').lower() in _SANDBOX_FIELDS)

    def _in_sandbox_context(self):
        return (self.sandbox_top_depth is not None or self.sandbox_nested_depth is not None
                or self._in_direct_sandbox_val())

    def _in_diag_context(self):
        if not self.stack:
            return False
        top = self.stack[-1]
        if not top[3]:
            return False
        if top[0] == '[':
            return True
        if top[0] == '{' and top[1] == 'val':
            key = (top[2] or '').lower()
            if key in _JSON_PROMPT_KEYS:
                return False
            if len(self.stack) == 1 and key in ('type', 'status'):
                return False
            if key == 'type':
                return len(self.stack) >= 2 and self.top_error_container_depth is not None
            return key in _JSON_DIAG_KEYS or key in ('result', 'response', 'answer', 'text')
        return False

    def _push_diag_snippet(self, snip):
        if not snip or (self.diag_snippets and self.diag_snippets[-1] == snip):
            return
        if len(self.diag_snippets) < self.MAX_SNIPPETS:
            self.diag_snippets.append(snip)
        else:
            del self.diag_snippets[self.HEAD_SNIPPETS]
            self.diag_snippets.append(snip)

    def _mark_top_error_nonempty(self):
        if self.top_error_container_depth is not None and len(self.stack) >= self.top_error_container_depth:
            self.top_is_error = True

    def _record_sandbox_danger(self):
        if self.sandbox_top_depth is not None:
            self.top_sandbox_danger = True
        elif self.sandbox_nested_depth is not None:
            self.nested_sandbox_danger = True
        elif self._in_direct_sandbox_val():
            if len(self.stack) == 1:
                self.top_sandbox_danger = True
            else:
                self.nested_sandbox_danger = True

    def _scan_diag_chunk(self, piece, *, final=False):
        if piece:
            self.diag_win += piece
            self.diag_tail = (self.diag_tail + piece)[-256:]
        win = self.diag_win
        if not win:
            return
        safe_end = len(win) if final else (len(win) - self.HOLD_BACK)
        if safe_end <= 0:
            return
        last_consumed = 0
        for m in _OVERSIZED_DIAG_HIT_RE.finditer(win):
            if m.end() > safe_end:
                break
            lo = max(0, m.start() - 96)
            if lo > 0:
                while lo < m.start() and (win[lo - 1].isalnum() or win[lo - 1] in '._-'):
                    lo += 1
            # Never slice past safe_end or mid-token so unfinished/straddling tokens (e.g. `401ms`) never become `401`.
            hi = min(safe_end, m.end() + 160)
            if hi < len(win):
                while hi > m.end() and (win[hi - 1].isalnum() or win[hi - 1] in '._-'):
                    hi -= 1
            snip = _safe_utf8_text(win[lo:hi]).strip()
            self._push_diag_snippet(snip)
            last_consumed = m.end()
        if final:
            self.diag_win = ''
        else:
            keep_from = max(last_consumed, len(win) - (self.HOLD_BACK + 128))
            self.diag_win = win[keep_from:]

    def _append_str_piece(self, piece):
        if not piece:
            return
        if self._in_sandbox_context():
            win = (self.sandbox_roll + piece).lower()
            if 'danger-full-access' in win:
                self._record_sandbox_danger()
            self.sandbox_roll = (self.sandbox_roll + piece)[-64:]
        if self._in_diag_context():
            self._scan_diag_chunk(piece, final=False)
        if not self.str_truncated and self.str_len < self.STR_CAP:
            room = self.STR_CAP - self.str_len
            take = piece[:room]
            self.str_buf.append(take)
            self.str_len += len(take)
            if len(piece) > room:
                self.str_truncated = True
        else:
            self.str_truncated = True

    def _step_number_dfa(self, ch):
        st = self.num_state
        if st == 'sign':
            if ch == '0':
                self.num_state = 'zero'
                self.num_pure_int = False
                return True
            if '1' <= ch <= '9':
                self.num_state = 'int'
                self.num_nonzero = True
                self.num_pure_int = False
                return True
            return False
        if st == 'zero':
            if ch == '.':
                self.num_state = 'dot'
                self.num_pure_int = False
                return True
            if ch in ('e', 'E'):
                self.num_state = 'exp_sign'
                self.num_pure_int = False
                return True
            return False
        if st == 'int':
            if '0' <= ch <= '9':
                if self.num_pure_int:
                    if len(self.num_int_buf) < 8:
                        self.num_int_buf += ch
                    else:
                        self.num_pure_int = False
                return True
            if ch == '.':
                self.num_state = 'dot'
                self.num_pure_int = False
                return True
            if ch in ('e', 'E'):
                self.num_state = 'exp_sign'
                self.num_pure_int = False
                return True
            return False
        if st == 'dot':
            if '0' <= ch <= '9':
                self.num_state = 'frac'
                if ch != '0':
                    self.num_nonzero = True
                return True
            return False
        if st == 'frac':
            if '0' <= ch <= '9':
                if ch != '0':
                    self.num_nonzero = True
                return True
            if ch in ('e', 'E'):
                self.num_state = 'exp_sign'
                return True
            return False
        if st == 'exp_sign':
            if ch in ('+', '-'):
                self.num_state = 'exp_digit'
                return True
            if '0' <= ch <= '9':
                self.num_state = 'exp'
                return True
            return False
        if st == 'exp_digit':
            if '0' <= ch <= '9':
                self.num_state = 'exp'
                return True
            return False
        if st == 'exp':
            return '0' <= ch <= '9'
        return False

    def _finish_primitive(self):
        if self.prim_mode is None:
            return
        mode = self.prim_mode
        self.prim_mode = None
        if mode == 'kw':
            raw = self.kw_buf
            self.kw_buf = ''
            if raw not in ('true', 'false', 'null'):
                self.broken = True
                return
            prim_truthy = (raw == 'true')
            pure_int_str = None
        else:
            st = self.num_state
            self.num_state = ''
            if st not in ('zero', 'int', 'frac', 'exp'):
                self.broken = True
                return
            prim_truthy = self.num_nonzero
            pure_int_str = self.num_int_buf if (self.num_pure_int and self.num_int_buf) else None
            self.num_int_buf = ''
            self.num_nonzero = False
            self.num_pure_int = True
        self._mark_top_error_nonempty()
        if not self.stack:
            return
        top = self.stack[-1]
        if top[0] == '[':
            if top[1] not in ('val', 'val_or_end'):
                self.broken = True
                return
            top[1] = 'comma_or_end'
            return
        if top[0] == '{':
            if top[1] != 'val':
                self.broken = True
                return
            key = (top[2] or '').lower()
            depth = len(self.stack)
            if depth == 1 and key in ('is_error', 'error') and prim_truthy:
                self.top_is_error = True
            elif top[3] and key in _HTTP_NUMERIC_KEYS and pure_int_str is not None:
                code = int(pure_int_str)
                is_err_code = code in (401, 403) or (key in ('status_code', 'http_status') and 400 <= code <= 599)
                if is_err_code:
                    if depth == 1:
                        self.top_http_err = True
                    if code in (401, 403) and len(self.http_codes) < self.HTTP_CODE_LIMIT:
                        self.http_codes.append(code)
            top[1] = 'comma_or_end'
            top[2] = None

    def _on_string_complete(self):
        was_diag = self._in_diag_context()
        if was_diag:
            self._scan_diag_chunk('', final=True)
        tail_snip = _safe_utf8_text(self.diag_tail).strip() if was_diag else ''
        if self.str_truncated and len(self.diag_tail) == 256 and tail_snip:
            # Drop any partial leading ASCII token sliced at the 256-char boundary so `123|401` cannot become `401`.
            cut = 0
            while cut < min(len(tail_snip), 64) and (tail_snip[cut].isascii() and (tail_snip[cut].isalnum() or tail_snip[cut] in '._-')):
                cut += 1
            if 0 < cut < len(tail_snip):
                tail_snip = tail_snip[cut:].lstrip()
        val = ''.join(self.str_buf)
        trunc = self.str_truncated
        self.str_buf.clear()
        self.str_len = 0
        self.str_truncated = False
        self.sandbox_roll = ''
        self.diag_win = ''
        self.diag_tail = ''
        self._mark_top_error_nonempty()
        if not self.stack:
            return
        top = self.stack[-1]
        if top[0] == '[':
            if top[1] not in ('val', 'val_or_end'):
                self.broken = True
                return
            if was_diag:
                if not trunc and val.strip():
                    self._push_diag_snippet(_safe_utf8_text(val).strip())
                elif trunc and tail_snip:
                    self._push_diag_snippet(tail_snip)
            top[1] = 'comma_or_end'
            return
        if top[0] == '{':
            if top[1] in ('key', 'key_or_end'):
                top[2] = val if not trunc else ''
                top[1] = 'colon'
            elif top[1] == 'val':
                key = (top[2] or '').lower()
                depth = len(self.stack)
                if depth == 1:
                    if key == 'type' and not trunc:
                        self.top_type = val
                    elif key == 'status' and not trunc:
                        self.top_status = val
                    elif key in ('is_error', 'error') and val:
                        self.top_is_error = True
                if was_diag:
                    if key == 'status' and not trunc and val.strip().lower() in _STRUCTURAL_STATUS_VALUES:
                        pass
                    elif key == 'type' and not trunc and val.strip().lower() in _STRUCTURAL_EVENT_TYPES:
                        pass
                    elif not trunc and val.strip():
                        self._push_diag_snippet(_safe_utf8_text(val).strip())
                    elif trunc and tail_snip:
                        self._push_diag_snippet(tail_snip)
                top[1] = 'comma_or_end'
                top[2] = None
            else:
                self.broken = True

    def feed(self, text):
        if self.broken or not text:
            return
        i = 0
        n = len(text)
        while i < n:
            if self.in_str:
                if self.u_hex is not None:
                    need = 4 - len(self.u_hex)
                    take = text[i:i + need]
                    for hch in take:
                        if hch not in _HEX_DIGITS:
                            self.broken = True
                            return
                    self.u_hex += take
                    i += len(take)
                    if len(self.u_hex) == 4:
                        decoded = chr(int(self.u_hex, 16))
                        self.u_hex = None
                        self._append_str_piece(_safe_utf8_text(decoded))
                    continue
                if self.escape:
                    ch = text[i]
                    self.escape = False
                    i += 1
                    if ch == 'u':
                        self.u_hex = ''
                    elif ch in ('n', 'r', 't', '"', '\\', '/', 'b', 'f'):
                        esc_map = {'n': '\n', 'r': '\r', 't': '\t', '"': '"', '\\': '\\', '/': '/', 'b': '\b', 'f': '\f'}
                        self._append_str_piece(esc_map[ch])
                    else:
                        self.broken = True
                        return
                    continue
                m = _JSON_STR_STOP_RE.search(text, i)
                nxt = m.start() if m is not None else n
                if nxt > i:
                    self._append_str_piece(text[i:nxt])
                if nxt == n:
                    break
                ch = text[nxt]
                i = nxt + 1
                if ch == '\\':
                    self.escape = True
                elif ch == '"':
                    self.in_str = False
                    self._on_string_complete()
                    if self.broken:
                        return
                else:
                    # RFC-8259 §7 forbids unescaped U+0000..U+001F control characters inside strings.
                    self.broken = True
                    return
                continue
            ch = text[i]
            i += 1
            if ch in ' \t\r\n':
                self._finish_primitive()
                if self.broken:
                    return
                continue
            if self.closed_root:
                self.broken = True
                return
            if ch == '"':
                if self.prim_mode is not None or not self.active:
                    self.broken = True
                    return
                if self.stack:
                    top = self.stack[-1]
                    if top[0] == '{' and top[1] not in ('key', 'key_or_end', 'val'):
                        self.broken = True
                        return
                    if top[0] == '[' and top[1] not in ('val', 'val_or_end'):
                        self.broken = True
                        return
                self.in_str = True
                self.escape = False
                self.u_hex = None
                self.str_buf.clear()
                self.str_len = 0
                self.str_truncated = False
                self.sandbox_roll = ''
                self.diag_win = ''
                self.diag_tail = ''
                continue
            if ch in ('{', '['):
                if self.prim_mode is not None:
                    self.broken = True
                    return
                if not self.active:
                    if ch != '{':
                        self.broken = True
                        return
                    self.active = True
                    child_diag_ok = True
                else:
                    top = self.stack[-1]
                    if top[0] == '{' and top[1] != 'val':
                        self.broken = True
                        return
                    if top[0] == '[' and top[1] not in ('val', 'val_or_end'):
                        self.broken = True
                        return
                    self._mark_top_error_nonempty()
                    if top[0] == '{' and top[1] == 'val':
                        key = (top[2] or '').lower()
                        depth = len(self.stack)
                        if depth == 1 and key in ('error', 'is_error') and self.top_error_container_depth is None:
                            self.top_error_container_depth = depth + 1
                        child_diag_ok = (top[3] and key not in _JSON_PROMPT_KEYS
                                         and (key in _JSON_DIAG_KEYS or key in ('result', 'response', 'answer', 'text')))
                        if key in _SANDBOX_FIELDS:
                            if depth == 1 and self.sandbox_top_depth is None:
                                self.sandbox_top_depth = depth + 1
                            elif depth >= 2 and self.sandbox_nested_depth is None:
                                self.sandbox_nested_depth = depth + 1
                    else:
                        child_diag_ok = top[3]
                if len(self.stack) >= self.MAX_DEPTH:
                    self.broken = True
                    return
                self.stack.append([ch, 'key_or_end' if ch == '{' else 'val_or_end', None, child_diag_ok])
                continue
            if ch in ('}', ']'):
                self._finish_primitive()
                if self.broken:
                    return
                expected_open = '{' if ch == '}' else '['
                cur_d = len(self.stack)
                if self.sandbox_top_depth is not None and cur_d <= self.sandbox_top_depth:
                    self.sandbox_top_depth = None
                if self.sandbox_nested_depth is not None and cur_d <= self.sandbox_nested_depth:
                    self.sandbox_nested_depth = None
                if self.top_error_container_depth is not None and cur_d <= self.top_error_container_depth:
                    self.top_error_container_depth = None
                if not self.stack:
                    self.broken = True
                    return
                frame = self.stack[-1]
                if frame[0] != expected_open or frame[1] not in ('key_or_end', 'val_or_end', 'comma_or_end'):
                    self.broken = True
                    return
                self.stack.pop()
                if not self.stack:
                    self.closed_root = True
                else:
                    parent = self.stack[-1]
                    if parent[0] == '{' and parent[1] == 'val':
                        parent[1] = 'comma_or_end'
                        parent[2] = None
                    elif parent[0] == '[' and parent[1] in ('val', 'val_or_end'):
                        parent[1] = 'comma_or_end'
                continue
            if ch == ':':
                if self.prim_mode is not None or not self.stack or self.stack[-1][0] != '{' or self.stack[-1][1] != 'colon':
                    self.broken = True
                    return
                self.stack[-1][1] = 'val'
                continue
            if ch == ',':
                self._finish_primitive()
                if self.broken:
                    return
                if not self.stack or self.stack[-1][1] != 'comma_or_end':
                    self.broken = True
                    return
                if self.stack[-1][0] == '{':
                    self.stack[-1][1] = 'key'
                    self.stack[-1][2] = None
                else:
                    self.stack[-1][1] = 'val'
                continue
            if not self.active:
                self.broken = True
                return
            if self.prim_mode is None:
                if self.stack:
                    top = self.stack[-1]
                    if top[0] == '{' and top[1] != 'val':
                        self.broken = True
                        return
                    if top[0] == '[' and top[1] not in ('val', 'val_or_end'):
                        self.broken = True
                        return
                if ch in ('t', 'f', 'n'):
                    self.prim_mode = 'kw'
                    self.kw_buf = ch
                elif ch == '-':
                    self.prim_mode = 'num'
                    self.num_state = 'sign'
                    self.num_nonzero = False
                    self.num_int_buf = ''
                    self.num_pure_int = False
                elif ch == '0':
                    self.prim_mode = 'num'
                    self.num_state = 'zero'
                    self.num_nonzero = False
                    self.num_int_buf = '0'
                    self.num_pure_int = True
                elif '1' <= ch <= '9':
                    self.prim_mode = 'num'
                    self.num_state = 'int'
                    self.num_nonzero = True
                    self.num_int_buf = ch
                    self.num_pure_int = True
                else:
                    self.broken = True
                    return
            elif self.prim_mode == 'kw':
                if len(self.kw_buf) >= 5:
                    self.broken = True
                    return
                self.kw_buf += ch
            else:
                if not self._step_number_dfa(ch):
                    self.broken = True
                    return

    def finalize(self):
        self._finish_primitive()
        complete = (self.active and self.closed_root and not self.broken
                    and not self.in_str and self.prim_mode is None and self.u_hex is None)
        t = (self.top_type or '').strip()
        tl = t.lower()
        sl = (self.top_status or '').strip().lower()
        if t.startswith('item.') or t == 'agent_message':
            return False, False, False, [], []
        if t in ('config', 'thread.started') or t.startswith(('session.', 'config.')):
            sandbox_detected = self.top_sandbox_danger or self.nested_sandbox_danger
        else:
            sandbox_detected = self.top_sandbox_danger
        is_failed = (tl in _FAILED_TYPES) or (tl in ('', 'result') and (self.top_is_error or sl in _FAILED_STATUSES or self.top_http_err))
        is_completed = complete and ((tl == 'turn.completed') or (tl == 'result' and not is_failed))
        if not is_failed:
            return sandbox_detected, False, is_completed, [], []
        snippets = list(self.diag_snippets)
        if sl in ('timeout', 'timed_out'):
            snippets.append(sl)
        return sandbox_detected, True, False, list(self.http_codes), snippets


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
    LIMIT = 65536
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
        self._json_meta = _StreamingJsonMeta()
        self._cr_json_meta = _StreamingJsonMeta()
        self._cr_json_seen_cr = False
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
        if structured:
            piece = _truncate_utf8(text, self.STRUCT_DIAG_LIMIT)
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
            piece = _truncate_utf8(text, self.PLAIN_DIAG_LIMIT)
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

    def _feed_cr_json_sandbox(self, text):
        if not self.check_sandbox or self.detected or not text:
            return
        pos = 0
        n = len(text)
        while pos < n:
            cr = text.find('\r', pos)
            seg = text[pos:] if cr == -1 else text[pos:cr]
            if self._cr_json_seen_cr and seg:
                self._cr_json_meta.feed(seg)
            if cr != -1:
                if self._cr_json_seen_cr and self._cr_json_meta.active:
                    if self._cr_json_meta.finalize()[0]:
                        self.detected = True
                        return
                self._cr_json_meta.reset()
                self._cr_json_seen_cr = True
                pos = cr + 1
            else:
                break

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
                for item in items:
                    self._record_diag(seq, item, structured=True, online_echoed=online_echoed)
        else:
            self._record_stream_line(seq, s)
            self._record_diag(seq, s, structured=False, online_echoed=online_echoed)

    def _finalize_oversized_line(self):
        tail_dec = self._utf8_decoder.decode(b'', final=True)
        header = self.header.decode('utf-8', errors='replace')
        is_json = header.startswith('{')
        if tail_dec:
            self._line_hasher.feed(tail_dec)
            if self.check_sandbox:
                self._banner_scanner.feed(tail_dec)
                self._feed_cr_json_sandbox(tail_dec)
            if is_json:
                self._json_meta.feed(tail_dec)
        if self.check_sandbox:
            self._banner_scanner.finish()
            self.detected |= self._banner_scanner.detected
            if self._cr_json_seen_cr and self._cr_json_meta.active and self._cr_json_meta.finalize()[0]:
                self.detected = True
        seq = self._seq
        self._seq += 1
        self._record_oversized_echo(seq, self._line_hasher.digest())
        online_echoed = seq in self._online_echoed
        if not is_json:
            return
        sandbox_det, is_failed, is_completed, http_codes, diag_snippets = self._json_meta.finalize()
        if self.check_sandbox and sandbox_det:
            self.detected = True
        if is_failed:
            self._record_terminal(seq, True, online_echoed=online_echoed)
        elif is_completed:
            self._record_terminal(seq, False, online_echoed=online_echoed)
        for code in http_codes:
            self._record_http(seq, code, online_echoed=online_echoed)
        if is_failed or http_codes:
            for snippet in diag_snippets:
                self._record_diag(seq, snippet, structured=True, online_echoed=online_echoed)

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
                self.header[:] = re.sub(rb'[ \t]+', b' ', bytes(self.header) + part).lstrip()[:256]
            offset = 0
            if not self.skipping:
                take = min(len(part), self.LIMIT - len(self.buffer))
                self.buffer.extend(part[:take])
                offset = take
                if take < len(part):
                    initial_text = self._utf8_decoder.decode(bytes(self.buffer), final=False)
                    self._line_hasher.feed(initial_text)
                    header_text = self.header.decode('utf-8', errors='replace')
                    is_json = header_text.lstrip().startswith('{')
                    if self.check_sandbox:
                        self._banner_scanner.feed(initial_text)
                        self._feed_cr_json_sandbox(initial_text)
                        self.detected |= self._banner_scanner.detected
                    if is_json:
                        self._json_meta.feed(initial_text)
                    self.buffer[:] = self.buffer[-256:]
                    self.skipping = True
                    self.oversized_line = True
            if self.skipping:
                is_json = self.header.decode('utf-8', errors='replace').lstrip().startswith('{')
                while offset < len(part):
                    chunk = part[offset:offset + 32768]
                    self.buffer.extend(chunk)
                    dec = self._utf8_decoder.decode(chunk, final=False)
                    self._line_hasher.feed(dec)
                    if self.check_sandbox:
                        self._banner_scanner.feed(dec)
                        self._feed_cr_json_sandbox(dec)
                        self.detected |= self._banner_scanner.detected
                    if is_json:
                        self._json_meta.feed(dec)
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
            self._json_meta.reset()
            self._cr_json_meta.reset()
            self._cr_json_seen_cr = False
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
                                                        preserve_newlines=True).split('\n')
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
    mismatch = observed or any(
        _sandbox_banner(seg)
        for stream in ('stdout', 'stderr')
        for line in output.get(stream, '').splitlines()
        for seg in line.split('\r')
    )
    if mismatch:
        result.update(ok=False, error_kind='sandbox-mismatch',
                      error='Codex sandbox downgrade detected (custom wrapper overrode -s sandbox); refusing untrusted result')
        result[field] = ''


def _stdout_has_terminal_failure(raw, prompt=None, *, prompt_seqs=None):
    """Detect structured JSON failure envelopes on buffered exit-zero Codex stdout with full echo & multiline parity."""
    if not isinstance(raw, str) or not raw.strip():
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
    obs = _SandboxObserver(lambda _b: None, check_sandbox=False, prompt_seqs=seqs)
    idx = 0
    n_lines = len(lines)
    while idx < n_lines:
        ln = lines[idx]
        s = ln.strip()
        if s.startswith('{'):
            single_ok = False
            if s.endswith('}'):
                try:
                    if isinstance(_strict_json_loads(s), dict):
                        single_ok = True
                except (ValueError, TypeError, RecursionError):
                    pass
            if not single_ok:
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
                            if not kind.startswith('item.') and kind != 'agent_message':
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
               cancel=None, progress=None, on_spawn=None, full_access=False):
    depth()
    if full_access:
        require_full_access('codex', write)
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
        kw = {}
        if progress is not None:
            kw['progress'] = observer if observer is not None else progress
        if on_spawn:
            kw['on_spawn'] = on_spawn
        if full_access:
            kw['extra_env'] = full_access_env_extra()
        result, output = run_cli('codex', args, cwd, timeout, prompt, cancel, **kw)
        if observer is not None:
            observer.finish_line()
            if observer.is_terminal_failed(prompt=prompt, prompt_seqs=prompt_seqs):
                result['ok'] = False
        elif result['ok'] and _stdout_has_terminal_failure(output.get('stdout', ''), prompt=prompt, prompt_seqs=prompt_seqs):
            result['ok'] = False
        with open(output_path, 'rb') as f:
            answer = f.read(MAX_OUTPUT + 1)
        if len(answer) > MAX_OUTPUT:
            result.update(ok=False, error='answer output limit exceeded')
        result['answer'] = answer.decode('utf-8', errors='replace') if result['ok'] else ''
        result.update(model=model, reasoning_effort=effort)
        if not full_access:
            _check_codex_sandbox(result, output, 'answer', observer.detected if observer is not None else False)
        if not result['ok'] and 'error' not in result:
            _classify_failure('codex', result, output, prompt, observer=observer, prompt_seqs=prompt_seqs)
        return result
    finally:
        os.unlink(output_path)


def codex_review_exec(cwd, timeout, target, value=None, model=None, reasoning_effort=None, cancel=None, on_spawn=None):
    """Run native `codex exec ... review` with full config/rules/sandbox isolation."""
    depth()
    model, effort = selection('codex', model, reasoning_effort)
    directory = private_dir(STATE / 'runtime')
    fd, output_path = tempfile.mkstemp(prefix='review-', dir=str(directory))
    os.close(fd)
    try:
        args = ['exec', '-s', 'read-only', '-C', cwd, '--ephemeral', '--skip-git-repo-check',
                '-o', output_path, '-c', 'approval_policy="never"']
        args += codex_options(model, effort)
        args += ['review', '--' + target] + ([value] if value else [])
        kw = {'on_spawn': on_spawn} if on_spawn is not None else {}
        result, output = run_cli('codex', args, cwd, timeout, cancel=cancel, **kw)
        if result['ok'] and _stdout_has_terminal_failure(output.get('stdout', '')):
            result['ok'] = False
        with open(output_path, 'rb') as f:
            review_bytes = f.read(MAX_OUTPUT + 1)
        if len(review_bytes) > MAX_OUTPUT:
            result.update(ok=False, error='review output limit exceeded')
        text = review_bytes[:MAX_OUTPUT].decode('utf-8', errors='replace').strip()
        if not text:
            text = output['stdout'].strip()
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


def agy_exec(prompt, cwd, timeout, model=None, effort=None, write=False, cancel=None, on_spawn=None):
    depth()
    requested_model = model if model is not None else os.environ.get('AI_BRIDGE_AGY_MODEL', DEFAULT_MODELS['agy'])
    model, effort = selection('agy', model, effort)
    args = ['--mode', 'accept-edits' if write else 'plan', '--output-format', 'json',
            '--disable-slash-commands', '--log-file', '/dev/null', '--sandbox']
    deny = ['mcp(*)', 'execute_url(*)', 'read_url(*)']
    if not write:
        deny += ['write_file(*)', 'command(*)']
    settings = {'agentMode': 'accept-edits' if write else 'plan',
                'permissions': {'deny': deny}, 'allowNonWorkspaceAccess': False,
                'enableTerminalSandbox': True,
                'toolPermission': 'proceed-in-sandbox'}
    args += ['--settings', json.dumps(settings)] + model_flag('--model', model) + ['--effort', effort, '-p=' + prompt]
    kw = {'on_spawn': on_spawn} if on_spawn else {}
    result, output = run_cli('agy', args, cwd, timeout, cancel=cancel, **kw)
    result.update(model=model, effort=effort)
    if requested_model != model:
        result['requested_model'] = requested_model
    try:
        value = json.loads(output['stdout'])
        answer = value.get('response', value.get('result', value.get('answer', '')))
        if isinstance(answer, dict):
            answer = answer.get('text', json.dumps(answer, ensure_ascii=False))
        result['answer'] = answer if isinstance(answer, str) else json.dumps(answer, ensure_ascii=False)
        if _is_failed_envelope(value) or value.get('status') not in (None, 'SUCCESS', 'success', 'completed', 'ok'):
            result.update(ok=False, error='AGY reported an error')
        if result['ok'] and not result['answer']:
            result.update(ok=False, error='AGY JSON contained no answer')
    except (ValueError, AttributeError, TypeError, RecursionError):
        result.update(ok=False, answer='', error='AGY returned no valid JSON result')
    if not result['ok']:
        _classify_failure('agy', result, output, prompt)
        result['answer'] = ''
    return result


def claude_exec(prompt, cwd, timeout, model=None, effort=None, write=False, cancel=None, on_spawn=None,
                full_access=False):
    """Run Claude Code with inherited MCPs, hooks, plugins, and user settings sealed off."""
    depth()
    if full_access:
        require_full_access('claude', write)
    model, effort = selection('claude', model, effort)
    args = ['-p', '--output-format', 'json', '--no-session-persistence',
            '--strict-mcp-config', '--disable-slash-commands',
            '--permission-prompts', 'none'] + model_flag('--model', model) + ['--effort', effort]
    if full_access:
        # Operator opted into no-sandbox landing: hooks/user settings stay sealed, permissions bypassed.
        args += ['--setting-sources', '', '--settings', json.dumps({'disableAllHooks': True}),
                 '--tools', 'Read,Edit,Write,Glob,Grep,Bash', '--permission-mode', 'bypassPermissions']
    elif not write:
        # --restricted strips command/code/web tools, ignores user/project/local settings,
        # and confines file tools to cwd; --settings additionally disables all hooks.
        args += ['--restricted', '--settings', json.dumps({'disableAllHooks': True}),
                 '--tools', 'Read,Glob,Grep', '--permission-mode', 'dontAsk']
    else:
        settings = {'disableAllHooks': True,
                    'sandbox': {'enabled': True,
                                'failIfUnavailable': True,
                                'allowUnsandboxedCommands': False,
                                'autoAllowBashIfSandboxed': True}}
        args += ['--setting-sources', '', '--settings', json.dumps(settings),
                 '--tools', 'Read,Edit,Write,Glob,Grep,Bash', '--permission-mode', 'acceptEdits']
    if write and not full_access:
        pdir = _validated_progress_dir()
        if pdir is not None:
            args += ['--add-dir', str(pdir)]
    kw = {'on_spawn': on_spawn} if on_spawn else {}
    if full_access:
        kw['extra_env'] = full_access_env_extra()
    result, output = run_cli('claude', args, cwd, timeout, stdin=prompt, cancel=cancel, **kw)
    result.update(model=model, effort=effort)
    try:
        value = json.loads(output['stdout'])
        answer = value.get('result', value.get('response', value.get('answer', '')))
        result['answer'] = answer if isinstance(answer, str) else json.dumps(answer, ensure_ascii=False)
        if _is_failed_envelope(value) or not result['ok']:
            diag_output = dict(output, stdout=json.dumps(value, ensure_ascii=False))
            result.update(ok=False)
            _classify_failure('claude', result, diag_output, prompt)
            result['answer'] = ''
        if result['ok'] and not result['answer']:
            result.update(ok=False, error='Claude Code JSON contained no result')
    except (ValueError, AttributeError, TypeError, RecursionError):
        if not result['ok']:
            _classify_failure('claude', result, output, prompt)
            result['answer'] = ''
        else:
            result.update(ok=False, answer='', error='Claude Code returned no valid JSON result')
    return result


def _parse_opencode_output(raw):
    """Strict NDJSON parser: split only on LF/CRLF, exclude reasoning parts, and fail on failure envelopes."""
    texts = []
    parsed_any = False
    for line in _split_ndjson_lines(raw):
        line = line.strip()
        if not line:
            continue
        try:
            event = json.loads(line)
        except (ValueError, TypeError, RecursionError):
            return '', 'OpenCode emitted malformed JSON event'
        if not isinstance(event, dict):
            return '', 'OpenCode emitted non-object JSON event'
        parsed_any = True
        etype = event.get('type')
        if _is_failed_envelope(event):
            return '', 'OpenCode reported an error event'
        if etype == 'text':
            part = event.get('part')
            if isinstance(part, dict) and part.get('type', 'text') == 'text' and isinstance(part.get('text'), str):
                texts.append(part['text'])
            elif isinstance(event.get('text'), str):
                texts.append(event['text'])
        elif etype == 'result' and isinstance(event.get('result'), str):
            texts.append(event['result'])
    if not parsed_any:
        return '', 'OpenCode returned no JSON events'
    return ''.join(texts).strip(), None


def opencode_exec(prompt, cwd, timeout, model=None, effort=None, write=False, cancel=None, on_spawn=None):
    """Run OpenCode with explicit opt-in gates and inline OPENCODE_CONFIG_CONTENT policy.

    Because OpenCode merges user/project agent configs and MCP declarations with last-match-wins
    precedence and runs shell commands without an OS kernel filesystem sandbox, BOTH read-only
    and write invocations fail closed by default unless explicitly opted in:
      - Read-only (ask/review): requires AI_BRIDGE_ALLOW_OPENCODE_APP_POLICY=1
      - Write (task/task_start): requires AI_BRIDGE_ALLOW_UNSANDBOXED_WRITE=1
    """
    depth()
    model, effort = selection('opencode', model, effort)
    if not write and os.environ.get('AI_BRIDGE_ALLOW_OPENCODE_APP_POLICY') != '1':
        raise BridgeError('opencode read-only tasks require AI_BRIDGE_ALLOW_OPENCODE_APP_POLICY=1 '
                          '(inherited OpenCode agent/MCP configs can override top-level permissions)')
    if write and os.environ.get('AI_BRIDGE_ALLOW_UNSANDBOXED_WRITE') != '1':
        raise BridgeError('opencode write tasks require AI_BRIDGE_ALLOW_UNSANDBOXED_WRITE=1 '
                          '(OpenCode has no OS kernel sandbox for shell commands)')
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
    if not write:
        config = {
            'permission': ro_perms,
            'agent': {'plan': {'permission': ro_perms}, 'build': {'permission': ro_perms}},
            'mcp': {},
        }
        args = ['--agent', 'plan', '--format', 'json', '--model', effective_model, prompt]
    else:
        config = {
            'permission': {
                'external_directory': 'deny',
                'webfetch': 'deny',
                'task': 'deny',
            },
            'mcp': {},
        }
        args = ['--format', 'json', '--auto', '--model', effective_model, prompt]
    standalone = [] if os.environ.get('AI_BRIDGE_OPENCODE_OMIT_STANDALONE') == '1' else ['--standalone']
    args = ['run'] + standalone + args
    kw = {'on_spawn': on_spawn} if on_spawn else {}
    result, output = run_cli('opencode', args, cwd, timeout, cancel=cancel,
                             extra_env={'OPENCODE_CONFIG_CONTENT': json.dumps(config)}, **kw)
    result.update(model=effective_model, effort=effort)
    text, parse_err = _parse_opencode_output(output['stdout'])
    result['answer'] = text
    if parse_err and result['ok']:
        result.update(ok=False, error=parse_err)
    elif result['ok'] and not result['answer']:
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


def deepseek_exec(prompt, cwd, timeout, model=None, effort=None, write=False, cancel=None, on_spawn=None):
    """Run dsh with an explicit verified profile; headless defaults to workspace-write."""
    depth()
    model, effort = selection('deepseek', model, effort)
    profile = require_deepseek_profile(write=write)
    args = ['--profile', profile, prompt]
    extra_env = {'DEEPSEEK_EFFORT': effort}
    if model != CLI_DEFAULT:
        extra_env['DEEPSEEK_MODEL'] = model
    kw = {'on_spawn': on_spawn} if on_spawn else {}
    result, output = run_cli('deepseek', args, cwd, timeout, cancel=cancel, extra_env=extra_env, **kw)
    result.update(model=model, effort=effort)
    raw = output['stdout'].strip()
    try:
        value = json.loads(raw)
        if isinstance(value, dict):
            if _is_failed_envelope(value):
                result.update(ok=False, answer='', error='DeepSeek Harness reported an error')
            answer = value.get('result', value.get('response', value.get('answer', '')))
            result['answer'] = answer if isinstance(answer, str) else json.dumps(answer, ensure_ascii=False)
        else:
            result['answer'] = raw
    except RecursionError:
        result.update(ok=False, answer='', error='DeepSeek Harness returned invalid JSON result')
    except ValueError:
        result['answer'] = raw
    if result['ok'] and not result['answer']:
        result.update(ok=False, error='DeepSeek Harness returned no output')
    if not result['ok']:
        _classify_failure('deepseek', result, output, prompt)
        result['answer'] = ''
    return result


def run_engine(engine, prompt, cwd, timeout, model=None, effort=None, write=False,
               cancel=None, progress=None, on_spawn=None, full_access=False):
    if engine not in ENGINES:
        raise BridgeError('unknown engine')
    if full_access:
        require_full_access(engine, write)
    kw = {'model': model, 'write': write, 'cancel': cancel}
    if on_spawn:
        kw['on_spawn'] = on_spawn
    if full_access:
        kw['full_access'] = True
    if engine == 'codex':
        if progress:
            kw['progress'] = progress
        return codex_exec(prompt, cwd, timeout, reasoning_effort=effort, **kw)
    fn = globals()[engine + '_exec']
    if engine == 'opencode' and model is not None and model.endswith('#') and effort == 'none':
        effort = None
    return fn(prompt, cwd, timeout, effort=effort, **kw)
