#!/usr/bin/env python3
"""Live local terminal dashboard for ai-bridge-mcp detached jobs.

Examples: ai-bridge-watch (latest 20, brief) | -d (latest 6, detail) | --all --once
"""
import sys

sys.dont_write_bytecode = True

import argparse
import ctypes as ct
import datetime
import json
import math
import os
import re
import select
import signal
import time
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass
from typing import Optional

termios = tty = None
if sys.platform != 'win32':
    try:
        import termios
        import tty
    except ImportError:
        termios = tty = None

import platform_compat as pc
import runner
from runner import BridgeError

try:
    import jobs
    HAS_SUPERVISOR = True
except ModuleNotFoundError as exc:
    if not pc.IS_WINDOWS or exc.name != 'fcntl':
        raise
    from wait import jobs
    HAS_SUPERVISOR = False

MAX_RECEIPT_BYTES = 1024 * 1024
COMMAND_CATEGORIES = (set(jobs.COMMAND_CATEGORIES.values()) if HAS_SUPERVISOR else
                      {'test', 'build', 'lint', 'git', 'python', 'node', 'go', 'rust', 'shell'}) | {'other'}

PHASES = {'running': 'RUNNING', 'preparing': 'PREPARING', 'thinking': 'THINKING', 'files': 'EDITING',
          'command': 'COMMAND', 'finishing': 'FINISHING', 'landing_confirmed': 'CLEANING',
          'done': 'DONE', 'failed': 'FAILED',
          'unsettled': 'UNSETTLED', 'timed_out': 'TIMED OUT', 'cancelled': 'CANCELLED'}

STYLES = {'heading': '1;36', 'title': '1', 'muted': '90', 'model': '35',
          'running': '1;36', 'done': '1;32', 'failed': '1;31',
          'unsettled': '1;31', 'timed_out': '1;33', 'cancelled': '90', 'changed': '33'}


def paint(text, role, enabled):
    return '\033[' + STYLES.get(role, '0') + 'm' + text + '\033[0m' if enabled else text


def safe(value):
    return ''.join(c if c.isprintable() else ' ' for c in str(value))[:200]


def task_subject(row):
    if row.get('mode') == 'land':
        marker = '[FULL-ACCESS] '
    elif row.get('mode') == 'verify' or row.get('run_kind') == 'verify':
        marker = '[VERIFY] '
    elif row.get('mode') == 'ask':
        marker = '[ASK] '
    elif row.get('mode') == 'review':
        marker = '[REVIEW] '
    elif row.get('mode') == 'task':
        marker = '[TASK] '
    else:
        marker = ''
    return marker + _task_subject(row)


def _task_subject(row):
    if row.get('title'):
        if HAS_SUPERVISOR:
            title = safe(jobs.sanitize_title(row['title']))
        else:
            # Without the supervisor's redactor, show only short plain labels.
            title = safe(row['title'])
            if (not re.fullmatch(r'[\w .-]{1,120}', title)
                    or re.search(r'(?i)\b(?:bearer|basic |sk-|ghp_|github_pat_|xox[baprs]-|AKIA|\d+\.\d+\.\d+\.\d+)|PRIVATE KEY', title)):
                title = '[redacted]'
        if row.get('title_source') == 'historical_branch':
            title += ' (historical: from branch)'
        elif row.get('title_source') == 'historical_test_directory':
            title += ' (historical: from test dir)'
        return title
    if row.get('mode') in ('ask', 'review'):
        return 'untitled'
    branch = row.get('branch_name', '').removeprefix('ai-bridge/')
    return safe(branch or 'untitled') + ' (historical: from branch)'


BRIEF_MODEL_MAX_WIDTH = 36


def model_label(row):
    model = safe(row.get('model') or '').strip() or 'cli-default'
    effort = safe(row['reasoning_effort']).strip()
    return f'{model}/{effort}' if effort else model


def brief_model_label(row):
    model = safe(row.get('model') or '').strip() or 'cli-default'
    effort = safe(row['reasoning_effort']).strip()
    full = f'{model}/{effort}' if effort else model
    if len(full) <= BRIEF_MODEL_MAX_WIDTH:
        return full
    if effort:
        suffix = '/' + effort
        keep = BRIEF_MODEL_MAX_WIDTH - len(suffix) - 3
        if keep >= 1:
            return model[:keep] + '...' + suffix
    return full[:BRIEF_MODEL_MAX_WIDTH - 3] + '...'


def timestamp(value, fallback=None):
    try:
        if value is None and fallback:
            value = datetime.datetime.fromisoformat(fallback.replace('Z', '+00:00')).timestamp()
        return datetime.datetime.fromtimestamp(value).astimezone().strftime('%Y-%m-%d %H:%M:%S')
    except (TypeError, ValueError, OverflowError, OSError):
        return 'unknown'


DEFAULT_BRIEF_LIMIT = 20
DEFAULT_DETAIL_LIMIT = 6
DEFAULT_LIMIT = DEFAULT_DETAIL_LIMIT


@dataclass
class DashboardState:
    brief: bool = True
    limit: Optional[int] = DEFAULT_BRIEF_LIMIT
    all_jobs: bool = False
    prompt_active: bool = False
    prompt_buf: str = ''
    notice: str = ''
    quit_requested: bool = False

    @property
    def effective_limit(self):
        return None if self.all_jobs else self.limit

    @property
    def prompt_text(self):
        if self.prompt_active:
            return 'Rows: ' + self.prompt_buf + '_ (digits + Enter, Backspace, Esc cancel)'
        return self.notice or None

    def _reset_limit(self):
        self.limit = DEFAULT_BRIEF_LIMIT if self.brief else DEFAULT_DETAIL_LIMIT
        self.all_jobs = False
        self.notice = ''

    def handle_key(self, ch):
        """Apply one key; complete terminal escape sequences are ignored."""
        if ch in ('q', 'Q', '\x03') and (not self.prompt_active or ch == '\x03'):
            self.quit_requested = True
            return
        if len(ch) != 1:
            return
        if self.prompt_active:
            if '0' <= ch <= '9':
                self.prompt_buf = (self.prompt_buf + ch)[:5]
            elif ch in ('\x7f', '\b'):
                self.prompt_buf = self.prompt_buf[:-1]
            elif ch in ('\r', '\n'):
                if self.prompt_buf and int(self.prompt_buf) >= 1:
                    self.limit = int(self.prompt_buf)
                    self.all_jobs = False
                else:
                    self.notice = 'Limit unchanged (must be >= 1)'
                self.prompt_active = False
            elif ch == '\x1b':
                self.prompt_active = False
            return
        if ch in ('b', 'B', 'd', 'D', '\t', ' '):
            self.brief = ch in ('b', 'B') if ch not in ('\t', ' ') else not self.brief
            self._reset_limit()
        elif ch in ('a', 'A'):
            if self.all_jobs:
                self._reset_limit()
            else:
                self.all_jobs = True
                self.limit = None
                self.notice = ''
        elif ch in ('n', 'N'):
            self.prompt_active = True
            self.prompt_buf = self.notice = ''


def heartbeat(row):
    """Optional C6 fields never affect row validity or add detail block lines."""
    tags = []
    if row.get('status') == 'running' and row.get('pause_requested') is True:
        tags.append('[pausing]')
    stage = row.get('stage')
    stage = safe(stage).strip() if isinstance(stage, str) else ''
    if row.get('mode') in ('ask', 'review') and not re.fullmatch(r'[a-z0-9_:-]{1,40}', stage):
        stage = ''
    if stage:
        progress = row.get('stage_progress')
        suffix = ' %d%%' % progress if type(progress) is int and 0 <= progress <= 100 else ''
        tags.append('[' + stage + suffix + ']')
    category = row.get('command_category')
    if isinstance(category, str) and category in COMMAND_CATEGORIES:
        tags.append('[cmd:' + category + ']')
    return '  ' + ' '.join(tags) if tags else ''


def scan_job_ids(limit=None, check_stop=None):
    """Return job IDs from the state directory, newest file first (None = every job on disk)."""
    candidates = []
    for path in jobs.directory().glob('*.json'):
        if check_stop:
            check_stop()
        if not jobs.JOB_ID.fullmatch(path.stem):
            continue
        try:
            candidates.append((path.stat().st_mtime, path.stem))
        except OSError:
            continue
    candidates.sort(reverse=True)
    return [job_id for _, job_id in (candidates if limit is None else candidates[:limit])]


def _valid_row(row, job_id):
    if not isinstance(row, dict) or row.get('job_id') != job_id:
        return False
    if not isinstance(row.get('status'), str) or row['status'] not in jobs.TERMINAL | jobs.ACTIVE_OR_UNSETTLED:
        return False
    if row['status'] in jobs.ACTIVE_OR_UNSETTLED and not jobs._has_active_ownership(row):
        return False
    for key in ('started_epoch', 'finished_epoch'):
        value = row.get(key)
        if key == 'finished_epoch' and key not in row:
            continue
        if type(value) not in (int, float):
            return False
        try:
            if not math.isfinite(value):
                return False
        except OverflowError:
            return False
    try:
        elapsed = row.get('finished_epoch', time.time()) - row['started_epoch']
        if not math.isfinite(elapsed):
            return False
    except OverflowError:
        return False
    tree_valid = (isinstance(row.get('branch_name'), str)
                  and type(row.get('changed_files_count')) is int and row['changed_files_count'] >= 0)
    return (all(isinstance(row.get(key), str) for key in ('phase', 'reasoning_effort'))
            and isinstance(row.get('recent_events'), list)
            and (row.get('model') is None or isinstance(row['model'], str))
            and (row.get('mode') == 'ask' or tree_valid))


def _snapshot_rows(check_stop=None):
    """Read existing regular receipts without storage helpers, locks, or reconciliation."""
    rows = []
    try:
        with pc.open_pinned_dir(runner.STATE / 'jobs') as directory:
            for name in directory.listdir():
                if check_stop:
                    check_stop()
                if not name.endswith('.json') or not jobs.JOB_ID.fullmatch(name[:-5]):
                    continue
                try:
                    raw = directory.read_regular_file(name, max_bytes=MAX_RECEIPT_BYTES)
                    row = json.loads(raw)
                    if _valid_row(row, name[:-5]):
                        rows.append(row)
                except (OSError, ValueError, RecursionError):
                    continue
    except (OSError, ValueError, TypeError):
        pass
    return rows


def _live_rows(limit, check_stop=None):
    """Pin the jobs directory once for the initial receipt scan, avoiding repeated
    directory ACL updates for N receipts. Active/unsettled rows still reconcile
    through jobs.try_reconcile/jobs.reconcile in render().
    """
    rows = []
    jdir = jobs.directory()
    try:
        with pc.open_pinned_dir(jdir) as directory:
            recent_ids = None
            if limit is not None and limit <= jobs.RECENT_INDEX_LIMIT:
                try:
                    raw = json.loads(directory.read_regular_file('recent.json', max_bytes=MAX_RECEIPT_BYTES))
                    if isinstance(raw, list):
                        recent_ids = list(dict.fromkeys(
                            jid for jid in raw if isinstance(jid, str)
                            and jobs.JOB_ID.fullmatch(jid)))[:jobs.RECENT_INDEX_LIMIT]
                except (OSError, ValueError, RecursionError):
                    pass
            names = (directory.listdir() if recent_ids is None else
                     (jid + '.json' for jid in recent_ids))
            for name in names:
                if check_stop:
                    check_stop()
                if not name.endswith('.json') or not jobs.JOB_ID.fullmatch(name[:-5]):
                    continue
                try:
                    row = json.loads(directory.read_regular_file(name, max_bytes=MAX_RECEIPT_BYTES))
                    if _valid_row(row, name[:-5]):
                        rows.append(row)
                except (OSError, ValueError, RecursionError):
                    continue
    except (OSError, ValueError, TypeError):
        return rows
    return rows


def render(color=False, limit=DEFAULT_LIMIT, brief=False, once=False,
           interactive=False, prompt_text=None, read_only=False, check_stop=None):
    """Live loops supply a stop checkpoint. Leave recovery to the owning bridge."""
    once = once or read_only
    live = not once and (interactive or check_stop is not None)
    if read_only or not HAS_SUPERVISOR:
        rows = _snapshot_rows(check_stop)
    else:
        rows = _live_rows(limit, check_stop)
    ordered = sorted(rows, key=lambda r: (r.get('started_epoch', 0), r['job_id']), reverse=True)
    recent = ordered if limit is None else ordered[:limit]

    def tint(text, role):
        return paint(text, role, color)

    scope = 'All %d jobs' % len(recent) if limit is None else 'Latest %d jobs' % limit
    refresh = 'Refreshes every 1s · Ctrl+C to quit · '
    if interactive:
        refresh = 'Refreshes every 1s · [b]rief [d]etail [Tab]toggle [n]rows [a]ll [q]uit · '
    lines = [tint('◆ ai-bridge-mcp Live Task Dashboard', 'heading') + '  ' +
             tint(datetime.datetime.now().strftime('%Y-%m-%d %H:%M:%S'), 'muted'),
             tint(('Snapshot · ' if once else refresh) + '%s (newest first)' % scope, 'muted')]
    if interactive and prompt_text:
        lines.append(tint(safe(prompt_text), 'heading'))
    lines.append('')
    reconciled = []
    for row in recent:
        if check_stop:
            check_stop()
        job_id = row['job_id']
        stale = False
        if not read_only and HAS_SUPERVISOR and row['status'] in jobs.ACTIVE_OR_UNSETTLED:
            try:
                if live:
                    with _defer_interrupt():
                        row = jobs.try_reconcile(job_id)
                else:
                    row = jobs.reconcile(job_id, _rollback=False)
            except BlockingIOError:
                if not live:
                    continue
                stale = True
            except (BridgeError, ValueError, OSError):
                continue
        if not _valid_row(row, job_id):
            continue
        engine = row.get('engine') if row.get('engine') in runner.ENGINES else 'unknown'
        label = brief_model_label(row) if brief else model_label(row)
        reconciled.append((row, stale, engine, label))

    engine_width = max((len(engine) for _, _, engine, _ in reconciled), default=0) if brief else 0
    model_width = max((len(label) for _, _, _, label in reconciled), default=0) if brief else 0

    for row, stale, engine, label in reconciled:
        if check_stop:
            check_stop()
        elapsed = max(0, row.get('finished_epoch', time.time()) - row['started_epoch'])
        read = row.get('mode') in ('ask', 'review')
        extra = heartbeat(row) if not brief or row['status'] == 'running' else ''
        if row.get('landing_lock_tampered'):
            extra += '  [landing lock tampered]'
        elif row.get('landing_lock_release_pending'):
            extra += '  [landing lock recovery pending]'
        if row.get('approval_release_pending'):
            extra += '  [approval recovery pending]'
        if stale:
            extra += '  [stale]'
        extra = tint(extra, 'muted') if extra else ''
        if brief:
            engine_pad = ' ' * max(0, engine_width - len(engine))
            model_pad = ' ' * max(0, model_width - len(label))
            lines.append(tint(timestamp(row.get('started_epoch'), row.get('started_at')), 'muted') + '  ' +
                         tint('%-9s' % PHASES.get(row['status'], safe(row['status'])), row['status']) + ' ' +
                         tint('%6s' % ('%dm%02ds' % divmod(int(elapsed), 60)), 'muted') + '  ' +
                         engine + engine_pad + '  ' +
                         tint(label, 'model') + model_pad + '  ' +
                         tint(task_subject(row), 'title') +
                         extra)
            continue
        phase = PHASES.get(row['phase'], 'UNKNOWN')
        events = row['recent_events'][-3:]
        if read:
            events = [event for event in events if event in (
                'starting ask', 'starting review', 'thinking', 'running command', 'command finished',
                'editing files', 'calling tool', 'searching web', 'drafting response',
                'model reported error (details suppressed)', 'model completed, finalizing')]
        actions = tint(' -> ', 'muted').join(tint(safe(event), 'muted' if i < len(events) - 1 else row['status'])
                    for i, event in enumerate(events)) or tint('no events yet', 'muted')
        lines += [tint(safe(row['job_id']), 'muted') + '  ' +
                  tint(PHASES.get(row['status'], safe(row['status'])), row['status']) +
                  '  Engine: ' + engine + '  Title: ' + tint(task_subject(row), 'title'),
                  '  Start: ' + tint(timestamp(row.get('started_epoch'), row.get('started_at')), 'muted') +
                  '  End: ' + tint('in progress' if row['status'] == 'running' else timestamp(row.get('finished_epoch')), 'muted') +
                  '  Elapsed: ' + tint('%dm%02ds' % divmod(int(elapsed), 60), row['status']),
                  ('' if read else '  Branch: ' + tint(safe(row['branch_name']), 'muted')) +
                  '  Model: ' + tint(label, 'model') +
                  '  Phase: ' + tint(phase, row['status']) +
                  ('' if read else '  Files: ' + tint(str(row['changed_files_count']),
                                                     'changed' if row['changed_files_count'] else 'muted')) +
                  extra,
                  '  Events: ' + actions]
        lines.append('')
    if not rows:
        lines.append('No jobs found')
    return '\n'.join(lines)


def positive_int(value):
    try:
        number = int(value)
    except ValueError:
        raise argparse.ArgumentTypeError('must be a positive integer')
    if number < 1:
        raise argparse.ArgumentTypeError('must be a positive integer')
    return number


class _KeyboardInput:
    """Buffer CSI/SS3 sequences across reads; resolve a lone Esc after 30 ms."""
    def __init__(self):
        self.escape = ''
        self.deadline = None

    def feed(self, data, now):
        keys = []
        for byte in data:
            ch = chr(byte)
            if ch == '\x03':
                self.escape = ''
                self.deadline = None
                keys.append(ch)
            elif self.escape:
                if self.escape == '\x1b' and ch in ('[', 'O'):
                    self.escape += ch
                elif self.escape != '\x1b' and ' ' <= ch <= '?':
                    self.escape += ch
                    if len(self.escape) < 64:
                        continue
                    self.escape = ''
                    self.deadline = None
                else:
                    # A final CSI/SS3 byte (or an unknown escape) is discarded.
                    self.escape = ''
                    self.deadline = None
            elif ch == '\x1b':
                self.escape = ch
                self.deadline = now + 0.03
            elif byte < 128:
                keys.append(ch)
        return keys

    def expire(self, now):
        if self.deadline is None or now < self.deadline:
            return []
        keys = ['\x1b'] if self.escape == '\x1b' else []
        self.escape = ''
        self.deadline = None
        return keys


_stop_requested = False
_defer_stop = 0


def _stop_dashboard(signum, frame):
    global _stop_requested
    _stop_requested = True
    # Returning normally lets Python retry a blocked write or wait (PEP 475).
    if not _defer_stop:
        raise KeyboardInterrupt


def _check_stop():
    if _stop_requested:
        raise KeyboardInterrupt


@contextmanager
def _defer_interrupt():
    """Finish a mode change or lock operation without masking an existing error."""
    global _defer_stop
    _defer_stop += 1
    try:
        yield
    finally:
        _defer_stop -= 1
        if not _defer_stop and sys.exc_info()[0] is None:
            _check_stop()


def _print_frame(frame, clear, *, live=False):
    if live and not pc.IS_WINDOWS and not clear and sys.stdout is sys.__stdout__:
        # A buffered flush interrupted on a full pipe can block again at shutdown.
        data = memoryview((frame + '\n').encode(sys.stdout.encoding, sys.stdout.errors))
        while data:
            data = data[os.write(sys.stdout.fileno(), data):]
        return
    if pc.IS_WINDOWS and getattr(sys.stdout, 'encoding', None):
        # Redirected Windows output may lack dashboard glyphs.
        frame = frame.encode(sys.stdout.encoding, errors='replace').decode(sys.stdout.encoding)
    if clear:
        print('\033[2J\033[H', end='')
    print(frame, flush=True)


def _draw(state, color, clear=True, check_stop=_check_stop):
    frame = render(color=color, limit=state.effective_limit, brief=state.brief,
                   once=False, interactive=True, prompt_text=state.prompt_text,
                   check_stop=check_stop)
    check_stop()
    _check_stop()
    _print_frame(frame, clear)


def _interactive_loop(state, color):
    fd = sys.stdin.fileno()
    old = termios.tcgetattr(fd)
    keyboard = _KeyboardInput()
    try:
        with _defer_interrupt():
            tty.setcbreak(fd)
        _draw(state, color)
        next_refresh = time.monotonic() + 1.0
        while not state.quit_requested:
            _check_stop()
            deadline = next_refresh
            if keyboard.deadline is not None:
                deadline = min(deadline, keyboard.deadline)
            timeout = min(0.1, max(0.0, deadline - time.monotonic()))
            ready, _, _ = select.select([fd], [], [], timeout)
            _check_stop()
            now = time.monotonic()
            keys = []
            if ready:
                data = os.read(fd, 4096)
                if not data:  # EOF must not spin on an always-readable descriptor.
                    break
                keys = keyboard.feed(data, now)
            keys += keyboard.expire(now)
            for key in keys:
                state.handle_key(key)
                if state.quit_requested:
                    break
            if keys and not state.quit_requested:
                _draw(state, color)
                next_refresh = time.monotonic() + 1.0
            if not state.quit_requested and time.monotonic() >= next_refresh:
                _draw(state, color)
                next_refresh = time.monotonic() + 1.0
    finally:
        with _defer_interrupt():
            termios.tcsetattr(fd, termios.TCSADRAIN, old)


_DWORD, _BOOL, _PTR, _WORD = ct.c_uint32, ct.c_int32, ct.c_void_p, ct.c_uint16
# One UTF-16 code unit, including on test hosts with 32-bit wchar_t.
_WCHAR = ct.c_wchar if ct.sizeof(ct.c_wchar) == 2 else ct.c_uint16


class _KEY_EVENT_RECORD(ct.Structure):
    _fields_ = [('bKeyDown', _BOOL), ('wRepeatCount', _WORD), ('wVirtualKeyCode', _WORD),
                ('wVirtualScanCode', _WORD), ('uChar', _WCHAR), ('dwControlKeyState', _DWORD)]


class _INPUT_RECORD(ct.Structure):
    # KEY_EVENT_RECORD spans the entire 16-byte event union. Ignore other event types.
    _fields_ = [('EventType', _WORD), ('KeyEvent', _KEY_EVENT_RECORD)]


def _console_api():
    read = (_BOOL, _PTR, ct.POINTER(_INPUT_RECORD), _DWORD, ct.POINTER(_DWORD))
    return pc._bind('kernel32', {
        'GetConsoleMode': (_BOOL, _PTR, ct.POINTER(_DWORD)),
        'SetConsoleMode': (_BOOL, _PTR, _DWORD),
        'PeekConsoleInputW': read,
        'ReadConsoleInputW': read,
    })


def _console_handle(stream):
    import msvcrt
    fd = stream.fileno()
    if not isinstance(fd, int) or fd < 0:
        raise OSError('invalid console descriptor')
    handle = msvcrt.get_osfhandle(fd)
    if handle in (0, -1, -2, _PTR(-1).value):
        raise OSError('invalid console handle')
    return handle  # Borrowed from the stream.


@_defer_interrupt()
def _console_mode(api, handle, clear_bits, set_bits, restore):
    old = _DWORD()
    try:
        if not api.GetConsoleMode(handle, ct.byref(old)):
            return False
        mode = (old.value & ~clear_bits) | set_bits
        if mode == old.value:
            return True
        if not api.SetConsoleMode(handle, mode):
            return False
    except OSError:
        return False
    restore.callback(api.SetConsoleMode, handle, old.value)
    return True


def _windows_key(record):
    key = record.KeyEvent
    if record.EventType != 1 or not key.bKeyDown:
        return None
    vk = key.wVirtualKeyCode
    ch = key.uChar if _WCHAR is ct.c_wchar else chr(key.uChar)
    if ch == '\x03' or (key.dwControlKeyState & 0x000C and vk == 0x43):
        return '\x03'
    if ch in 'qQbBdD\t aAnN0123456789\b\x1b\r':
        return ch
    return {0x09: '\t', 0x08: '\b', 0x1B: '\x1b', 0x0D: '\r'}.get(vk)


class _ViewChanged(Exception):
    pass


def _interactive_loop_windows(state, color):
    """Return False if stream handles or native console input are unavailable."""
    try:
        source = _console_handle(sys.stdin)
        target = _console_handle(sys.stdout)
        api = _console_api()
    except (AttributeError, ImportError, OSError, TypeError, ValueError, OverflowError):
        return False

    records = (_INPUT_RECORD * 32)()
    count = _DWORD()
    dirty = True

    def poll():
        nonlocal dirty, next_poll
        _check_stop()
        # Check for physical Ctrl+C even between receipts during a long --all redraw.
        now = time.monotonic()
        if now < next_poll:
            return
        next_poll = now + 0.05
        # Bound draining so a continuous mouse stream cannot monopolize the loop.
        for _ in range(16):
            if not api.PeekConsoleInputW(source, records, len(records), ct.byref(count)):
                raise OSError('cannot peek console input')
            if not count.value:
                break
            full_batch = count.value == len(records)
            if not api.ReadConsoleInputW(source, records, count.value, ct.byref(count)):
                raise OSError('cannot read console input')
            for i in range(count.value):
                ch = _windows_key(records[i])
                if ch is not None:
                    before = vars(state).copy()
                    state.handle_key(ch)
                    if state.quit_requested:
                        return
                    dirty = dirty or vars(state) != before
            if not full_batch:
                break
        next_poll = time.monotonic() + 0.05

    def check_during_draw():
        poll()
        if state.quit_requested:
            raise KeyboardInterrupt
        if dirty:
            raise _ViewChanged

    restore = ExitStack()
    try:
        # Disable processed, line, echo and VT input. Output VT is optional.
        if not _console_mode(api, source, 0x0007 | 0x0200, 0, restore):
            return False
        vt = _console_mode(api, target, 0, 0x0001 | 0x0004, restore)
        next_refresh = 0.0
        next_poll = time.monotonic() + 0.05
        while not state.quit_requested:
            _check_stop()
            if dirty or time.monotonic() >= next_refresh:
                dirty = False
                try:
                    _draw(state, color and vt, clear=vt, check_stop=check_during_draw)
                except _ViewChanged:
                    continue
                next_refresh = time.monotonic() + 1.0
            poll()
            if not dirty and not state.quit_requested:
                delay = min(next_poll, next_refresh) - time.monotonic()
                if delay > 0:
                    time.sleep(min(delay, 0.05))
    finally:
        with _defer_interrupt():
            restore.close()
    return True


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--once', action='store_true', help='Print once and exit')
    parser.add_argument('--read-only', action='store_true', help='Print an existing snapshot without writing state')
    parser.add_argument('--color', choices=('auto', 'always', 'never'), default='auto', help='ANSI color mode')
    parser.add_argument('-n', '--limit', type=positive_int,
                        help='Show the newest N jobs (default: 20 brief, 6 detail)')
    parser.add_argument('-a', '--all', action='store_true', help='Show full job history from the state directory')
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument('-b', '--brief', dest='brief', action='store_true', help='One line per job (default)')
    modes.add_argument('-d', '--detail', dest='brief', action='store_false', help='Four lines per job')
    parser.set_defaults(brief=True)
    args = parser.parse_args(argv)
    if args.read_only:
        args.once = True
    limit = args.limit if args.limit is not None else (DEFAULT_BRIEF_LIMIT if args.brief else DEFAULT_DETAIL_LIMIT)
    if args.all:
        limit = None
    color = args.color == 'always' or (args.color == 'auto' and sys.stdout.isatty() and
                                      'NO_COLOR' not in os.environ and os.environ.get('TERM') != 'dumb')
    try:
        if args.once:
            snapshot_kw = {'read_only': True} if args.read_only else {}
            _print_frame(render(color=color, limit=limit, brief=args.brief, once=True, **snapshot_kw),
                         clear=False)
            return
        _run_live(DashboardState(brief=args.brief, limit=limit, all_jobs=args.all), color)
    except (KeyboardInterrupt, BrokenPipeError):
        pass


def _reset_stop():
    global _stop_requested
    _stop_requested = False


def _run_live(state, color):
    restore = ExitStack()
    try:
        with _defer_interrupt():
            for name in ('SIGINT', 'SIGTERM', 'SIGBREAK'):
                sig = getattr(signal, name, None)
                if sig is not None:
                    previous = signal.getsignal(sig)
                    if previous is None:  # A foreign handler cannot be restored by Python.
                        continue
                    signal.signal(sig, _stop_dashboard)
                    restore.callback(signal.signal, sig, previous)
        if sys.stdin is not None and sys.stdin.isatty() and sys.stdout.isatty():
            if pc.IS_WINDOWS:
                if _interactive_loop_windows(state, color):
                    return
            elif termios is not None and tty is not None:
                _interactive_loop(state, color)
                return
        clear = not pc.IS_WINDOWS and sys.stdout.isatty()
        while True:
            _check_stop()
            frame = render(color=color and not pc.IS_WINDOWS, limit=state.effective_limit,
                           brief=state.brief, once=False, check_stop=_check_stop)
            _check_stop()
            _print_frame(frame, clear, live=True)
            deadline = time.monotonic() + 1.0
            while True:
                _check_stop()
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    break
                time.sleep(min(0.1, remaining))
    finally:
        try:
            with _defer_interrupt():
                restore.close()
        finally:
            _reset_stop()


if __name__ == '__main__':
    main()
