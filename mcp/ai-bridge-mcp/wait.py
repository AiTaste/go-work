#!/usr/bin/env python3
"""ai-bridge-wait: read-only receipt polling without model/token calls."""
import sys

sys.dont_write_bytecode = True

import argparse
import json
import math
import re
import signal
import stat
import time

import platform_compat as pc
import runner

try:
    import jobs
except ModuleNotFoundError as exc:
    if not pc.IS_WINDOWS or exc.name != 'fcntl':
        raise

    class _ReceiptJobs:
        """Read-only subset for installations with a POSIX-only supervisor."""
        @staticmethod
        def max_task_timeout():
            return runner._operator_count('AI_BRIDGE_MAX_TIMEOUT_SEC', 60, 86400) or 7200

        @staticmethod
        def min_timeout_sec():
            return runner._operator_count('AI_BRIDGE_MIN_TIMEOUT_SEC', 1, 300)

        JOB_ID = re.compile(r'[a-f0-9]{32}\Z')
        TERMINAL = {'done', 'failed', 'timed_out', 'cancelled'}
        ACTIVE_OR_UNSETTLED = {'running', 'unsettled'}

        @staticmethod
        def _has_active_ownership(row):
            target = (row.get('mode') in ('ask', 'review') and isinstance(row.get('cwd'), str)
                      and pc.is_abs_path(row['cwd']))
            if row.get('mode') == 'ask' and not target:
                return False
            candidates = row.get('candidates')
            paths = [row.get('worktree_path')]
            if isinstance(candidates, list):
                paths.extend(c.get('worktree_path') for c in candidates if isinstance(c, dict))
            pids = [row[key] for key in ('worker_pid', 'cli_pid') if key in row]
            return bool((target or any(isinstance(p, str) and p for p in paths))
                        and pids and all(type(pid) is int and pid > 1 for pid in pids)
                        and isinstance(row.get('recent_events'), list))

        @staticmethod
        def worker_state(row):
            pid = row.get('worker_pid')
            return pc.process_identity(pid)[0] if pid else 'dead'

        @staticmethod
        def worker_group_state(row):
            # A missing leader alone cannot prove its descendants have exited.
            return 'unknown' if row.get('worker_pid') else 'none'

        @staticmethod
        def cli_group_state(row):
            return 'unknown' if row.get('cli_pid') else 'none'

    jobs = _ReceiptJobs()


MAX_RECEIPT_BYTES = 1024 * 1024


class WaitError(ValueError):
    """An allowlisted, public CLI error."""


class ArgumentParser(argparse.ArgumentParser):
    def __init__(self, *args, **kwargs):
        kwargs['allow_abbrev'] = False
        super().__init__(*args, **kwargs)

    def error(self, message):
        raise WaitError('invalid arguments')


def _number(value, minimum, maximum, exclusive_minimum=False):
    try:
        if isinstance(value, bool):
            raise ValueError
        number = float(value)
        if (not math.isfinite(number) or number > maximum or number < minimum
                or (exclusive_minimum and number == minimum)):
            raise ValueError
        return number
    except (ValueError, TypeError, OverflowError):
        raise WaitError('invalid arguments') from None


def parse_args(argv=None):
    parser = ArgumentParser(prog='ai-bridge-wait', description=__doc__)
    parser.add_argument('--job-id', action='append', nargs='+', required=True)
    parser.add_argument('--mode', choices=('any', 'all'), default='any')
    try:
        maximum = jobs.max_task_timeout()
        minimum = jobs.min_timeout_sec()
    except runner.BridgeError:
        raise WaitError('invalid timeout configuration') from None
    if minimum and minimum > maximum:
        raise WaitError('invalid timeout configuration')
    parser.add_argument('--timeout-sec', '--timeout', dest='timeout_sec', default=min(3600.0, maximum),
                        type=lambda value: _number(value, minimum or 0, maximum, minimum is None))
    parser.add_argument('--poll-interval', default=0.25,
                        type=lambda value: _number(value, 0.05, 0.5))
    args = parser.parse_args(argv)
    ids = []
    for group in args.job_id:
        for job_id in group:
            if not isinstance(job_id, str) or not jobs.JOB_ID.fullmatch(job_id):
                raise WaitError('invalid job_id')
            if job_id not in ids:
                ids.append(job_id)
            if len(ids) > 64:
                raise WaitError('invalid arguments')
    args.job_id = ids
    return args


def open_jobs_dir():
    """Pin the existing directory without creating state or following user links."""
    try:
        # runner.STATE is the shared pc.default_state_dir() including any override.
        return pc.open_pinned_dir(runner.STATE / 'jobs')
    except (OSError, ValueError, TypeError):
        raise WaitError('missing or unreadable job file') from None


def classify(row, job_id):
    if (not isinstance(row, dict) or row.get('job_id') != job_id
            or not isinstance(row.get('status'), str)):
        return 'corrupt'
    status = row['status']
    if status in jobs.TERMINAL and row.get('landing_lock_tampered') is True:
        return status
    if status in jobs.TERMINAL and row.get('landing_lock_release_pending') is True:
        try:
            return 'needs_reconcile' if jobs.worker_state(row) == 'dead' else 'running'
        except (OSError, ValueError, TypeError, OverflowError):
            return 'running'
    if status in jobs.TERMINAL or status == 'unsettled':
        return status
    if status != 'running':
        return 'corrupt'
    try:
        if not jobs._has_active_ownership(row):
            return 'needs_reconcile'
        if jobs.worker_state(row) == 'dead':
            worker = jobs.worker_group_state(row)
            cli = jobs.cli_group_state(row)
            if worker in ('dead', 'none') and cli in ('dead', 'none'):
                return 'needs_reconcile'
    except (OSError, ValueError, TypeError, OverflowError):
        pass
    return 'running'


def read_status(directory, job_id):
    """Read only a bounded regular receipt relative to the pinned directory."""
    name = job_id + '.json'
    for attempt in range(3):
        try:
            if pc.IS_WINDOWS:
                st = directory.lstat(name)
                if (not stat.S_ISREG(st.st_mode)
                        or st.st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT):
                    return 'corrupt'
            raw = directory.read_regular_file(name, max_bytes=MAX_RECEIPT_BYTES)
        except (FileNotFoundError, PermissionError):
            raise WaitError('missing or unreadable job file') from None
        except (OSError, ValueError):
            return 'corrupt'
        try:
            row = json.loads(raw.decode('utf-8'))
        except (UnicodeDecodeError, ValueError, RecursionError):
            if attempt < 2:
                time.sleep(0.02)
                continue
            return 'corrupt'
        return classify(row, job_id)


def wait(args):
    started = time.monotonic()
    deadline = started + args.timeout_sec
    with open_jobs_dir() as directory:
        for job_id in args.job_id:
            try:
                directory.lstat(job_id + '.json')
            except (OSError, ValueError):
                raise WaitError('missing or unreadable job file') from None
        while True:
            statuses = {job_id: read_status(directory, job_id) for job_id in args.job_id}
            completed = [job_id for job_id in args.job_id if statuses[job_id] != 'running']
            running = [job_id for job_id in args.job_id if statuses[job_id] == 'running']
            satisfied = bool(completed) if args.mode == 'any' else not running
            now = time.monotonic()
            if satisfied or now >= deadline:
                return {
                    'ok': satisfied, 'timed_out': not satisfied, 'mode': args.mode,
                    'completed_job_ids': completed, 'running_job_ids': running,
                    'statuses': statuses, 'elapsed_sec': now - started,
                }
            time.sleep(min(args.poll_interval, deadline - now))


class _Interrupted(BaseException):
    def __init__(self, signum):
        self.code = 128 + signum


def _interrupt(signum, frame):
    raise _Interrupted(signum)


def main(argv=None):
    previous = {}
    try:
        for name in ('SIGINT', 'SIGTERM', 'SIGBREAK'):
            signum = getattr(signal, name, None)
            if signum is not None:
                try:
                    previous[signum] = signal.signal(signum, _interrupt)
                except (OSError, ValueError):
                    if not pc.IS_WINDOWS:
                        raise
        result = wait(parse_args(argv))
        print(json.dumps(result, separators=(',', ':'), allow_nan=False))
        return 124 if result['timed_out'] else 0
    except WaitError as exc:
        print(json.dumps({'ok': False, 'error': str(exc)}, separators=(',', ':'),
                         allow_nan=False), file=sys.stderr)
        return 2
    except _Interrupted as exc:
        return exc.code
    except KeyboardInterrupt:
        return 130
    finally:
        for signum, handler in previous.items():
            signal.signal(signum, handler if handler is not None else signal.SIG_DFL)


if __name__ == '__main__':
    sys.exit(main())
