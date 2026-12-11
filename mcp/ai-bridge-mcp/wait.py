#!/usr/bin/env python3
"""ai-bridge-wait: read-only receipt polling without model/token calls."""
import sys

sys.dont_write_bytecode = True

import argparse
import json
import math
import os
from pathlib import Path
import signal
import stat
import time

import jobs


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
    parser.add_argument('--timeout-sec', default=1800.0,
                        type=lambda value: _number(value, 0, 7200, True))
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
    """Pin the directory inode, allowing only the OS's top-level alias.

    Resolve just the first component once (e.g. /tmp on macOS), then walk
    every resulting component with O_NOFOLLOW. Never resolve the full path.
    """
    fd = None
    try:
        path = Path(jobs.runner.STATE) / 'jobs'
        if not path.is_absolute() or '..' in path.parts:
            raise ValueError
        parts = path.parts[1:]
        top = Path(os.path.realpath('/' + parts[0]))
        parts = top.parts[1:] + parts[1:]
        flags = os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC | os.O_NOFOLLOW
        fd = os.open('/', flags)
        for part in parts:
            next_fd = os.open(part, flags, dir_fd=fd)
            previous_fd, fd = fd, next_fd
            os.close(previous_fd)
        return fd
    except (OSError, ValueError, TypeError):
        if fd is not None:
            os.close(fd)
        raise WaitError('missing or unreadable job file') from None
    except BaseException:
        if fd is not None:
            os.close(fd)
        raise


def classify(row, job_id):
    if (not isinstance(row, dict) or row.get('job_id') != job_id
            or not isinstance(row.get('status'), str)):
        return 'corrupt'
    status = row['status']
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


def read_status(dir_fd, job_id):
    """Read only a bounded regular receipt relative to the pinned directory."""
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC
    for attempt in range(3):
        try:
            fd = os.open(job_id + '.json', flags, dir_fd=dir_fd)
            try:
                if not stat.S_ISREG(os.fstat(fd).st_mode):
                    return 'corrupt'
                # A single read may be short, including on ordinary files.
                with os.fdopen(fd, 'rb', closefd=False) as stream:
                    raw = stream.read(MAX_RECEIPT_BYTES + 1)
            finally:
                os.close(fd)
        except (FileNotFoundError, PermissionError):
            raise WaitError('missing or unreadable job file') from None
        except OSError:
            return 'corrupt'
        if len(raw) > MAX_RECEIPT_BYTES:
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
    dir_fd = open_jobs_dir()
    try:
        for job_id in args.job_id:
            try:
                os.lstat(job_id + '.json', dir_fd=dir_fd)
            except OSError:
                raise WaitError('missing or unreadable job file') from None
        while True:
            statuses = {job_id: read_status(dir_fd, job_id) for job_id in args.job_id}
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
    finally:
        os.close(dir_fd)


class _Interrupted(BaseException):
    def __init__(self, signum):
        self.code = 128 + signum


def _interrupt(signum, frame):
    raise _Interrupted(signum)


def main(argv=None):
    previous = {}
    try:
        for signum in (signal.SIGINT, signal.SIGTERM):
            previous[signum] = signal.signal(signum, _interrupt)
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
            signal.signal(signum, handler)


if __name__ == '__main__':
    sys.exit(main())
