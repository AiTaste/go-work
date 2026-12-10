#!/usr/bin/env python3
"""Live local terminal dashboard for ai-bridge-mcp detached jobs (--once for snapshot)."""
import argparse
import datetime
import os
import sys
import time
import jobs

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


def render(color=False):
    recent_ids = jobs.load_recent_ids()
    if recent_ids is not None:
        job_ids = recent_ids
    else:
        candidates = []
        for path in jobs.directory().glob('*.json'):
            if not jobs.JOB_ID.fullmatch(path.stem):
                continue
            try:
                candidates.append((path.stat().st_mtime, path.stem))
            except OSError:
                continue
        candidates.sort(reverse=True)
        job_ids = [job_id for _, job_id in candidates[:jobs.RECENT_INDEX_LIMIT]]
    rows = []
    for job_id in job_ids:
        try:
            rows.append(jobs.load(job_id))
        except (ValueError, OSError):
            continue
    recent = sorted(rows, key=lambda r: (r.get('started_epoch', 0), r['job_id']), reverse=True)[:6]

    def tint(text, role):
        return paint(text, role, color)

    lines = [tint('◆ ai-bridge-mcp Live Task Dashboard', 'heading') + '  ' +
             tint(datetime.datetime.now().strftime('%Y-%m-%d %H:%M:%S'), 'muted'),
             tint('Refreshes every 1s · Ctrl+C to quit · Latest 6 jobs (newest first)', 'muted'), '']
    for row in recent:
        try:
            row = jobs.reconcile(row['job_id'])
        except Exception:
            pass
        elapsed = max(0, row.get('finished_epoch', time.time()) - row['started_epoch'])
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


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--once', action='store_true', help='Print once and exit')
    parser.add_argument('--color', choices=('auto', 'always', 'never'), default='auto', help='ANSI color mode')
    args = parser.parse_args()
    color = args.color == 'always' or (args.color == 'auto' and sys.stdout.isatty() and
                                      'NO_COLOR' not in os.environ and os.environ.get('TERM') != 'dumb')
    try:
        while True:
            if not args.once and sys.stdout.isatty():
                print('\033[2J\033[H', end='')
            print(render(color=color), flush=True)
            if args.once:
                break
            time.sleep(1)
    except (KeyboardInterrupt, BrokenPipeError):
        pass


if __name__ == '__main__':
    main()
