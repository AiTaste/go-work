#!/usr/bin/env python3
"""Live local terminal dashboard for ai-bridge-mcp detached jobs.

Examples: ai-bridge-watch (latest 6, live) | -n 20 | --all --brief --once (full history list)
"""
import argparse
import datetime
import math
import os
import sys
import time
import jobs
from runner import BridgeError

PHASES = {'running': 'RUNNING', 'preparing': 'PREPARING', 'thinking': 'THINKING', 'files': 'EDITING',
          'command': 'COMMAND', 'finishing': 'FINISHING', 'done': 'DONE', 'failed': 'FAILED',
          'unsettled': 'UNSETTLED', 'timed_out': 'TIMED OUT', 'cancelled': 'CANCELLED'}

STYLES = {'heading': '1;36', 'title': '1', 'muted': '90', 'model': '35',
          'running': '1;36', 'done': '1;32', 'failed': '1;31',
          'unsettled': '1;31', 'timed_out': '1;33', 'cancelled': '90', 'changed': '33'}


def paint(text, role, enabled):
    return '\033[' + STYLES.get(role, '0') + 'm' + text + '\033[0m' if enabled else text


def safe(value):
    return ''.join(c if c.isprintable() else ' ' for c in str(value))[:200]


def task_subject(row):
    marker = '[FULL-ACCESS] ' if row.get('mode') == 'land' else ''
    return marker + _task_subject(row)


def _task_subject(row):
    if row.get('title'):
        title = safe(jobs.sanitize_title(row['title']))
        if row.get('title_source') == 'historical_branch':
            title += ' (historical: from branch)'
        elif row.get('title_source') == 'historical_test_directory':
            title += ' (historical: from test dir)'
        return title
    branch = row.get('branch_name', '').removeprefix('ai-bridge/')
    return safe(branch or 'untitled') + ' (historical: from branch)'


def timestamp(value, fallback=None):
    try:
        if value is None and fallback:
            value = datetime.datetime.fromisoformat(fallback.replace('Z', '+00:00')).timestamp()
        return datetime.datetime.fromtimestamp(value).astimezone().strftime('%Y-%m-%d %H:%M:%S %z')
    except (TypeError, ValueError, OverflowError, OSError):
        return 'unknown'


DEFAULT_LIMIT = 6


def scan_job_ids(limit=None):
    """Return job IDs from the state directory, newest file first (None = every job on disk)."""
    candidates = []
    for path in jobs.directory().glob('*.json'):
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
    return (all(isinstance(row.get(key), str) for key in ('branch_name', 'phase', 'reasoning_effort'))
            and isinstance(row.get('recent_events'), list)
            and (row.get('model') is None or isinstance(row['model'], str))
            and type(row.get('changed_files_count')) is int and row['changed_files_count'] >= 0)


def render(color=False, limit=DEFAULT_LIMIT, brief=False, once=False):
    """Render the newest `limit` jobs (None = full history from every job file on disk)."""
    recent_ids = jobs.load_recent_ids() if limit is not None and limit <= jobs.RECENT_INDEX_LIMIT else None
    if recent_ids is not None:
        job_ids = recent_ids
    else:
        job_ids = scan_job_ids(None)
    rows = []
    for job_id in job_ids:
        try:
            row = jobs.load(job_id)
            if _valid_row(row, job_id):
                rows.append(row)
        except (BridgeError, ValueError, OSError):
            continue
    ordered = sorted(rows, key=lambda r: (r.get('started_epoch', 0), r['job_id']), reverse=True)
    recent = ordered if limit is None else ordered[:limit]

    def tint(text, role):
        return paint(text, role, color)

    scope = 'All %d jobs' % len(recent) if limit is None else 'Latest %d jobs' % limit
    lines = [tint('◆ ai-bridge-mcp Live Task Dashboard', 'heading') + '  ' +
             tint(datetime.datetime.now().strftime('%Y-%m-%d %H:%M:%S'), 'muted'),
             tint(('Snapshot · ' if once else 'Refreshes every 1s · Ctrl+C to quit · ') +
                  '%s (newest first)' % scope, 'muted'), '']
    for row in recent:
        job_id = row['job_id']
        try:
            row = jobs.reconcile(job_id)
        except (BridgeError, ValueError, OSError):
            continue
        if not _valid_row(row, job_id):
            continue
        elapsed = max(0, row.get('finished_epoch', time.time()) - row['started_epoch'])
        if brief:
            lines.append(tint(timestamp(row.get('started_epoch'), row.get('started_at')), 'muted') + '  ' +
                         tint('%-9s' % PHASES.get(row['status'], safe(row['status'])), row['status']) + ' ' +
                         tint('%6s' % ('%dm%02ds' % divmod(int(elapsed), 60)), 'muted') + '  ' +
                         tint(safe(row['job_id'])[:8], 'muted') + '  ' + tint(task_subject(row), 'title'))
            continue
        events = row['recent_events'][-3:]
        actions = tint(' -> ', 'muted').join(tint(safe(event), 'muted' if i < len(events) - 1 else row['status'])
                    for i, event in enumerate(events)) or tint('no events yet', 'muted')
        model_label = safe(row.get('model') or 'cli-default') + '/' + safe(row['reasoning_effort'])
        lines += [tint(safe(row['job_id']), 'muted') + '  ' +
                  tint(PHASES.get(row['status'], safe(row['status'])), row['status']) +
                  '  Title: ' + tint(task_subject(row), 'title'),
                  '  Start: ' + tint(timestamp(row.get('started_epoch'), row.get('started_at')), 'muted') +
                  '  End: ' + tint('in progress' if row['status'] == 'running' else timestamp(row.get('finished_epoch')), 'muted') +
                  '  Elapsed: ' + tint('%dm%02ds' % divmod(int(elapsed), 60), row['status']),
                  '  Branch: ' + tint(safe(row['branch_name']), 'muted') +
                  '  Model: ' + tint(model_label, 'model') +
                  '  Phase: ' + tint(PHASES.get(row['phase'], safe(row['phase'])), row['status']) +
                  '  Files: ' + tint(str(row['changed_files_count']), 'changed' if row['changed_files_count'] else 'muted'),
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


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--once', action='store_true', help='Print once and exit')
    parser.add_argument('--color', choices=('auto', 'always', 'never'), default='auto', help='ANSI color mode')
    parser.add_argument('-n', '--limit', type=positive_int, default=DEFAULT_LIMIT,
                        help='Show the newest N jobs (default %d)' % DEFAULT_LIMIT)
    parser.add_argument('-a', '--all', action='store_true', help='Show full job history from the state directory')
    parser.add_argument('-b', '--brief', action='store_true', help='One line per job (handy with --all)')
    args = parser.parse_args()
    limit = None if args.all else args.limit
    color = args.color == 'always' or (args.color == 'auto' and sys.stdout.isatty() and
                                      'NO_COLOR' not in os.environ and os.environ.get('TERM') != 'dumb')
    try:
        while True:
            if not args.once and sys.stdout.isatty():
                print('\033[2J\033[H', end='')
            print(render(color=color, limit=limit, brief=args.brief, once=args.once), flush=True)
            if args.once:
                break
            time.sleep(1)
    except (KeyboardInterrupt, BrokenPipeError):
        pass


if __name__ == '__main__':
    main()
