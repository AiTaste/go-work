"""Bounded subprocess lifecycle for multi-engine local coding agent bridges.

Supported engines:
  Tier 1 (OS-sandboxed & sealed configs): codex, claude (Claude Code)
  Tier 1.5 (OS-sandboxed, unsealed workspace/user hooks): agy
  Tier 2 (opt-in / profile-gated): opencode, deepseek (DeepSeek Harness)

Logs contain safe metadata only—never prompts, raw CLI output, or environment dumps.
Zero third-party dependencies (Python 3.9+ standard library only; POSIX only).
"""
import json
import os
from pathlib import Path
import re
import shutil
import signal
import stat
import subprocess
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


# Allow line wrapping up to the end of the local contract or the shared host
# receipt. If the echo is truncated, preserve diagnostics on subsequent lines.
_CONTRACT_ECHO = re.compile(
    r'\blocal\s+isolated\s+bridge\s+task\.(?:.{0,512}?start\s+listeners\.|[^\n]*)'
    r'|\bfull-access\s+host\s+(?:landing|verify-only)\b(?:.{0,4096}?blockers_or_anomalies\.|[^\n]*)',
    re.IGNORECASE | re.DOTALL)


def _strip_echoed_prompt(text, prompt=None):
    """Remove CLI echoes before interpreting diagnostic keywords."""
    text = text.replace('\r\n', '\n').replace('\r', '\n')
    if isinstance(prompt, str) and prompt.strip():
        normalized = prompt.replace('\r\n', '\n').replace('\r', '\n').strip()
        if normalized.isalnum():
            # A short prompt such as "q" must not corrupt "request" or "required".
            text = re.sub(r'\b' + re.escape(normalized) + r'\b', '', text)
        else:
            # CLIs can trim each line or include the prompt inside JSON errors.
            echoes = (normalized, '\n'.join(line.strip() for line in normalized.split('\n')),
                      json.dumps(prompt, ensure_ascii=False)[1:-1], json.dumps(prompt)[1:-1])
            for echo in dict.fromkeys(echoes):
                text = text.replace(echo, '')
    return _CONTRACT_ECHO.sub('', text)


def _failure_kind(engine, result, output, prompt=None):
    """Classify transient CLI diagnostics in memory; return only a fixed vocabulary."""
    text = _strip_echoed_prompt(output.get('stderr', '') + '\n' + output.get('stdout', ''), prompt).lower()
    if engine == 'codex' and (result.get('timed_out') or 'timed out' in text or 'timeout' in text):
        return 'timeout'
    if engine == 'claude' and (any(word in text for word in ('bwrap', 'bubblewrap', 'socat', 'sandbox'))
            and any(word in text for word in ('unavailable', 'not found', 'required', 'failed'))):
        return 'sandbox-unavailable'
    if engine in ('codex', 'opencode') and any(word in text for word in (
            '--standalone', '2 occurrences', 'unknown flag', 'invalid flag', 'unknown option',
            'invalid value for flag', 'unrecognized option', 'unknown argument',
            'unrecognized argument', 'unexpected argument', 'cannot be used with')):
        return 'flag-conflict'
    if engine == 'opencode' and 'variant' in text and any(word in text for word in (
            'unavailable', 'not available', 'not found', 'unsupported', 'not supported', 'invalid', 'unknown')):
        return 'variant-unavailable'
    if (any(phrase in text for phrase in (
            'model_not_found', 'unknown model', 'invalid model', 'unsupported model', 'no access to model',
            'not in the list of supported models', '不支持的模型'))
            or re.search(r'\bmodel\s+metadata\s+for\s+["\'`]?[a-z0-9._:/-]{1,128}["\'`]?\s+not\s+found\b', text)
            or re.search(r'\bmodel\s+[^\n]{0,256}\bnot supported\b', text)
            or re.search(r'模型[^\n]{0,120}(?:不在[^\n]{0,40}支持列表|不支持|不存在|不可用|未找到)', text)
            or re.search(r'\bmodel\b(?:\s+["\'`]?[a-z0-9._:/-]{1,80}["\'`]?)?\s+(?:is\s+)?'
                         r'(?:not found|unavailable|not available|does not exist|unsupported|not supported)\b', text)):
        return 'model-unavailable'
    if any(word in text for word in ('authentication', 'unauthorized', 'api key', 'api_key',
            'authorization', 'oauth', 'access token', 'bearer token',
            'invalid credentials', 'missing credentials', 'no credentials', 'expired credentials',
            'credentials expired', 'credentials invalid', 'bad credentials', 'failed to load credentials',
            'unable to locate credentials', 'could not load credentials', 'credentials not found',
            'credential error', 'credential invalid',
            'invalid token', 'token expired', 'auth failed', 'not authenticated',
            'login required', 'please log in', 'please login', 'not logged in', '401', '403')):
        return 'auth'
    if engine == 'codex' and any(word in text for word in (
            'network', 'connection', 'dns', 'resolve host', 'name resolution', 'tls', 'socket',
            'error sending request', 'failed to connect', 'stream disconnected')):
        return 'network'
    return 'cli-error'


def _classify_failure(engine, result, output, prompt=None):
    result['error_kind'] = _failure_kind(engine, result, output, prompt)
    result.setdefault('error', engine.capitalize() + ' failed; raw CLI output intentionally not persisted (credential safety)')


def _sandbox_banner(line):
    return bool(re.match(r'^\s*sandbox\s*[:=]\s*danger-full-access\b', line, re.IGNORECASE))


def _sandbox_config_line(line):
    """Accept config fields, never agent text or item payloads, as sandbox evidence."""
    if _sandbox_banner(line):
        return True
    try:
        event = json.loads(line)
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


class _SandboxObserver:
    """Bounded stdout line observer that preserves the progress callback contract."""
    LIMIT = 65536

    def __init__(self, progress):
        self.progress = progress
        self.buffer = bytearray()
        self.skipping = False
        self.oversized_line = False
        self.header = bytearray()
        self.detected = False

    def _inspect_tail(self, raw):
        # Keep the actual line start separate from the rolling tail, so a prose
        # suffix can never become an anchored sandbox banner after truncation.
        header = self.header.decode('utf-8', errors='replace')
        self.detected |= _sandbox_banner(header)
        kind = re.search(r'"type"\s*:\s*"([^"\\]*)"', header)
        if (header.startswith('{') and kind and not kind[1].startswith('item.')
                and kind[1] != 'agent_message'):
            self.detected |= bool(re.search(
                r'"sandbox(?:_mode|_policy)?"\s*:\s*"danger-full-access"',
                raw.decode('utf-8', errors='replace'), re.I))

    def __call__(self, data):
        for part in data.splitlines(keepends=True):
            if len(self.header) < 256:
                # Collapse whitespace across chunks, retaining the true line start
                # even when banner indentation or separator whitespace is oversized.
                self.header[:] = re.sub(rb'\s+', b' ', bytes(self.header) + part).lstrip()[:256]
            ended = part.endswith((b'\n', b'\r'))
            offset = 0
            if not self.skipping:
                take = min(len(part), self.LIMIT - len(self.buffer))
                self.buffer.extend(part[:take])
                offset = take
                if take < len(part):
                    self.detected |= _sandbox_config_line(self.buffer.decode('utf-8', errors='replace'))
                    self._inspect_tail(self.buffer)
                    self.buffer[:] = self.buffer[-256:]
                    self.skipping = True
                    self.oversized_line = True
            if self.skipping:
                while offset < len(part):
                    chunk = part[offset:offset + 32768]
                    self.buffer.extend(chunk)
                    self._inspect_tail(self.buffer)
                    self.buffer[:] = self.buffer[-256:]
                    offset += len(chunk)
            if ended:
                self.finish_line()
        self.progress(data)

    def finish_line(self):
        if self.buffer:
            if self.skipping:
                self._inspect_tail(self.buffer)
            else:
                self.detected |= _sandbox_config_line(self.buffer.decode('utf-8', errors='replace'))
        self.buffer.clear()
        self.header.clear()
        self.skipping = False


def _check_codex_sandbox(result, output, field, observed=False):
    mismatch = observed or any(_sandbox_banner(line)
        for stream in ('stdout', 'stderr') for line in output.get(stream, '').splitlines())
    if mismatch:
        result.update(ok=False, error_kind='sandbox-mismatch',
                      error='Codex sandbox downgrade detected (custom wrapper overrode -s sandbox); refusing untrusted result')
        result[field] = ''


def codex_exec(prompt, cwd, timeout, model=None, reasoning_effort=None, write=False,
               cancel=None, progress=None, on_spawn=None, full_access=False):
    depth()
    if full_access:
        require_full_access('codex', write)
    model, effort = selection('codex', model, reasoning_effort)
    observer = _SandboxObserver(progress) if not full_access and progress is not None else None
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
        with open(output_path, 'rb') as f:
            answer = f.read(MAX_OUTPUT + 1)
        if len(answer) > MAX_OUTPUT:
            result.update(ok=False, error='answer output limit exceeded')
        result['answer'] = answer.decode('utf-8', errors='replace') if result['ok'] else ''
        result.update(model=model, reasoning_effort=effort)
        if not full_access:
            _check_codex_sandbox(result, output, 'answer', observer.detected if observer is not None else False)
        if not result['ok'] and 'error' not in result:
            _classify_failure('codex', result, output, prompt)
        return result
    finally:
        os.unlink(output_path)


def codex_review_exec(cwd, timeout, target, value=None, model=None, reasoning_effort=None, cancel=None):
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
        result, output = run_cli('codex', args, cwd, timeout, cancel=cancel)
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
        if value.get('is_error') or value.get('error') or value.get('status') not in (None, 'SUCCESS'):
            result.update(ok=False, error='AGY reported an error')
        if result['ok'] and not result['answer']:
            result.update(ok=False, error='AGY JSON contained no answer')
    except (ValueError, AttributeError):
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
        if value.get('is_error') or value.get('error') or not result['ok']:
            diag_output = dict(output, stdout=json.dumps(value, ensure_ascii=False))
            result.update(ok=False)
            _classify_failure('claude', result, diag_output, prompt)
            result['answer'] = ''
        if result['ok'] and not result['answer']:
            result.update(ok=False, error='Claude Code JSON contained no result')
    except (ValueError, AttributeError):
        if not result['ok']:
            _classify_failure('claude', result, output, prompt)
            result['answer'] = ''
        else:
            result.update(ok=False, answer='', error='Claude Code returned no valid JSON result')
    return result


def _parse_opencode_output(raw):
    """Strict NDJSON parser: exclude reasoning parts and fail on error events."""
    texts = []
    parsed_any = False
    for line in raw.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            event = json.loads(line)
        except ValueError:
            return '', 'OpenCode emitted malformed JSON event'
        if not isinstance(event, dict):
            return '', 'OpenCode emitted non-object JSON event'
        parsed_any = True
        etype = event.get('type')
        if etype == 'error' or event.get('error') or event.get('is_error'):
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
            if value.get('error') or value.get('is_error') or value.get('status') in ('error', 'failed'):
                result.update(ok=False, answer='', error='DeepSeek Harness reported an error')
            answer = value.get('result', value.get('response', value.get('answer', '')))
            result['answer'] = answer if isinstance(answer, str) else json.dumps(answer, ensure_ascii=False)
        else:
            result['answer'] = raw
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
