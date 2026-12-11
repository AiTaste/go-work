"""Local, stdlib-only tests; process liveness probes are always mocked."""
import sys

sys.dont_write_bytecode = True

import contextlib
import io
import itertools
import json
import os
from pathlib import Path
import select
import signal
import stat
import subprocess
import tempfile
import threading
import time
import unittest
from unittest import mock

import wait


SCRIPT = Path(__file__).resolve().with_name('wait.py')
REPO = SCRIPT.parents[2]
JID = 'a' * 32
OTHER = 'b' * 32
SECRET = 'PRIVATE-PROMPT-secret-token-/sensitive/worktree'
OUTPUT_KEYS = {'ok', 'timed_out', 'mode', 'completed_job_ids',
               'running_job_ids', 'statuses', 'elapsed_sec'}


class WaitTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='ai-bridge-wait-tests-')
        self.addCleanup(self.temp.cleanup)
        self.root = Path(os.path.realpath(self.temp.name))
        self.state = self.root / 'state'
        self.receipts = self.state / 'jobs'
        self.receipts.mkdir(parents=True)
        self.addCleanup(mock.patch.stopall)
        mock.patch.object(wait.jobs.runner, 'STATE', self.state).start()
        self.worker = mock.patch.object(wait.jobs, 'worker_state', return_value='alive').start()
        self.worker_group = mock.patch.object(
            wait.jobs, 'worker_group_state', return_value='unknown').start()
        self.cli_group = mock.patch.object(
            wait.jobs, 'cli_group_state', return_value='unknown').start()

    def row(self, job_id=JID, status='running', **extra):
        row = dict(job_id=job_id, status=status, worktree_path=SECRET,
                   worker_pid=12345, worker_identity='test-identity', recent_events=[])
        row.update(extra)
        return row

    def receipt(self, job_id=JID, status='running', **extra):
        path = self.receipts / (job_id + '.json')
        path.write_text(json.dumps(self.row(job_id, status, **extra)), encoding='utf-8')
        return path

    def args(self, *extra):
        return wait.parse_args(['--job-id', JID, *extra])

    def invoke(self, argv):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = wait.main(argv)
        return code, out.getvalue(), err.getvalue()

    def status(self, job_id=JID):
        fd = wait.open_jobs_dir()
        try:
            return wait.read_status(fd, job_id)
        finally:
            os.close(fd)

    def child_env(self, state=None):
        # Do not pass ambient credentials or unrelated service settings to children.
        return {'PATH': str(Path(sys.executable).parent) + os.pathsep + os.defpath,
                'AI_BRIDGE_STATE_DIR': str(state or self.state), 'LC_ALL': 'C'}

    def child(self, *argv, state=None):
        return subprocess.run([str(SCRIPT), *argv], cwd=str(self.root),
                              env=self.child_env(state), capture_output=True,
                              text=True, timeout=5)

    def test_defaults_and_repeated_ids_preserve_order(self):
        args = wait.parse_args(['--job-id', JID, OTHER, '--job-id', JID])
        self.assertEqual(args.job_id, [JID, OTHER])
        self.assertEqual((args.mode, args.timeout_sec, args.poll_interval), ('any', 1800.0, 0.25))

    def test_strict_job_ids(self):
        for value in ('a' * 31, 'a' * 33, 'A' * 32, 'g' * 32, '../' + JID,
                      JID + '\n', '', SECRET):
            with self.subTest(value=value), self.assertRaises(wait.WaitError):
                wait.parse_args(['--job-id', JID, '--job-id', value])

    def test_id_cap(self):
        ids = [format(i, '032x') for i in range(65)]
        self.assertEqual(len(wait.parse_args(['--job-id', *ids[:64]]).job_id), 64)
        with self.assertRaises(wait.WaitError):
            wait.parse_args(['--job-id', *ids])

    def test_numeric_bounds(self):
        for flag, invalid, valid in (
                ('--timeout-sec', ('nan', 'inf', '-inf', '0', '-1', '7200.01', 'True'),
                 ('0.001', '7200')),
                ('--poll-interval', ('nan', 'inf', '-inf', '0', '-1', '0.049', '0.501', '1', 'True'),
                 ('0.05', '0.5'))):
            for value in invalid:
                with self.subTest(flag=flag, value=value), self.assertRaises(wait.WaitError):
                    self.args(flag + '=' + value)
            for value in valid:
                with self.subTest(flag=flag, value=value):
                    self.args(flag, value)
        for value in (True, False, float('nan'), float('inf'), None, 10 ** 400):
            with self.subTest(value=str(value)), self.assertRaises(wait.WaitError):
                wait._number(value, 0.05, 0.5)

    def test_parser_errors_are_sanitized_and_no_abbreviation(self):
        for argv in ([], ['--job', JID], ['--job-id'], ['--job-id', JID, '--mode', SECRET],
                     ['--job-id', JID, '--unknown=' + SECRET],
                     ['--job-id', JID, '--timeout-sec', SECRET]):
            with self.subTest(argv=argv):
                code, out, err = self.invoke(argv)
                self.assertEqual((code, out), (2, ''))
                self.assertEqual(err, '{"ok":false,"error":"invalid arguments"}\n')

    def test_invalid_id_error_is_sanitized(self):
        code, out, err = self.invoke(['--job-id', SECRET])
        self.assertEqual((code, out, err),
                         (2, '', '{"ok":false,"error":"invalid job_id"}\n'))

    def test_missing_state_not_created_and_fails_fast(self):
        missing = self.root / 'absent' / 'state'
        with mock.patch.object(wait.jobs.runner, 'STATE', missing):
            started = time.monotonic()
            code, out, err = self.invoke(['--job-id', JID])
            self.assertLess(time.monotonic() - started, 1)
        self.assertEqual((code, out), (2, ''))
        self.assertEqual(json.loads(err)['error'], 'missing or unreadable job file')
        self.assertFalse(missing.parent.exists())

    def test_missing_receipt_preflights_every_id_before_waiting(self):
        self.receipt(status='done')
        with mock.patch.object(wait, 'read_status') as read:
            started = time.monotonic()
            code, out, err = self.invoke(['--job-id', JID, OTHER])
            self.assertLess(time.monotonic() - started, 1)
        self.assertEqual((code, out), (2, ''))
        self.assertEqual(json.loads(err)['error'], 'missing or unreadable job file')
        read.assert_not_called()

    def test_relative_state_rejected(self):
        with mock.patch.object(wait.jobs.runner, 'STATE', Path('relative')):
            with self.assertRaises(wait.WaitError):
                wait.open_jobs_dir()

    def test_dotdot_state_rejected(self):
        with mock.patch.object(wait.jobs.runner, 'STATE', self.root / '..' / 'elsewhere'):
            with self.assertRaises(wait.WaitError):
                wait.open_jobs_dir()

    def test_terminal_and_unsettled_skip_liveness(self):
        for status in ('done', 'failed', 'timed_out', 'cancelled', 'unsettled'):
            with self.subTest(status=status):
                self.receipt(status=status)
                self.assertEqual(self.status(), status)
        self.worker.assert_not_called()
        self.worker_group.assert_not_called()
        self.cli_group.assert_not_called()

    def test_default_poll_completion_wakeup_under_one_second(self):
        for status in ('done', 'failed', 'timed_out', 'cancelled', 'unsettled'):
            with self.subTest(status=status):
                self.receipt()
                changed = []
                errors = []

                def transition():
                    try:
                        incoming = self.receipts / 'incoming'
                        incoming.write_text(json.dumps(self.row(status=status)), encoding='utf-8')
                        incoming.replace(self.receipts / (JID + '.json'))
                        changed.append(time.monotonic())
                    except BaseException as exc:
                        errors.append(exc)

                timer = threading.Timer(0.08, transition)
                timer.start()
                try:
                    args = self.args('--timeout-sec', '2')
                    self.assertEqual(args.poll_interval, 0.25)
                    result = wait.wait(args)
                    finished = time.monotonic()
                finally:
                    timer.join()
                self.assertEqual(errors, [])
                self.assertTrue(result['ok'])
                self.assertEqual(result['statuses'][JID], status)
                self.assertLess(finished - changed[0], 1)

    def test_any_and_all_and_timeout_contract(self):
        self.receipt(status='done')
        self.receipt(OTHER)
        for mode, expected in (('any', 0), ('all', 124)):
            with self.subTest(mode=mode):
                code, out, err = self.invoke(['--job-id', JID, OTHER, '--mode', mode,
                                              '--timeout-sec', '0.07'])
                result = json.loads(out)
                self.assertEqual((code, err), (expected, ''))
                self.assertEqual(set(result), OUTPUT_KEYS)
                self.assertEqual(result['mode'], mode)
                self.assertEqual(result['completed_job_ids'], [JID])
                self.assertEqual(result['running_job_ids'], [OTHER])
                self.assertEqual(result['ok'], mode == 'any')
                self.assertEqual(result['timed_out'], mode == 'all')
                self.assertEqual(out, json.dumps(result, separators=(',', ':'), allow_nan=False) + '\n')

    def test_all_satisfied(self):
        self.receipt(status='done')
        self.receipt(OTHER, 'unsettled')
        result = wait.wait(self.args(OTHER, '--mode', 'all'))
        self.assertTrue(result['ok'])
        self.assertEqual(result['completed_job_ids'], [JID, OTHER])

    def test_timeout_sleep_is_bounded_by_remaining_time(self):
        self.receipt()
        sleeps = []
        clock = [0.0]

        def sleep(seconds):
            sleeps.append(seconds)
            clock[0] += seconds

        with mock.patch.object(wait.time, 'monotonic', side_effect=lambda: clock[0]), \
                mock.patch.object(wait.time, 'sleep', side_effect=sleep):
            result = wait.wait(self.args('--timeout-sec', '0.07'))
        self.assertEqual(sleeps, [0.07])
        self.assertTrue(result['timed_out'])
        self.assertEqual(result['elapsed_sec'], 0.07)

    def test_real_timeout_is_prompt(self):
        self.receipt()
        started = time.monotonic()
        code, out, err = self.invoke(['--job-id', JID, '--timeout-sec', '0.06'])
        elapsed = time.monotonic() - started
        self.assertEqual((code, err), (124, ''))
        self.assertTrue(json.loads(out)['timed_out'])
        self.assertGreaterEqual(elapsed, 0.06)
        self.assertLess(elapsed, 0.5)

    def test_missing_active_ownership_settles_without_process_probe(self):
        self.receipt(worktree_path='')
        started = time.monotonic()
        result = wait.wait(self.args())
        self.assertLess(time.monotonic() - started, 1)
        self.assertEqual(result['statuses'][JID], 'needs_reconcile')
        self.worker.assert_not_called()

    def test_dead_process_truth_table_is_read_only(self):
        path = self.receipt()
        before = (path.read_bytes(), path.stat().st_mtime_ns)
        values = ('alive', 'unknown', 'dead', 'owned', 'none')
        for worker, group, cli in itertools.product(values, repeat=3):
            with self.subTest(worker=worker, group=group, cli=cli):
                self.worker.return_value = worker
                self.worker_group.return_value = group
                self.cli_group.return_value = cli
                expected = ('needs_reconcile' if worker == 'dead' and group in ('dead', 'none')
                            and cli in ('dead', 'none') else 'running')
                self.assertEqual(self.status(), expected)
        self.worker.return_value = self.worker_group.return_value = self.cli_group.return_value = 'dead'
        started = time.monotonic()
        result = wait.wait(self.args())
        self.assertLess(time.monotonic() - started, 1)
        self.assertEqual(result['statuses'][JID], 'needs_reconcile')
        self.assertEqual((path.read_bytes(), path.stat().st_mtime_ns), before)

    def test_liveness_errors_conservatively_remain_running(self):
        self.receipt()
        for probe in (self.worker, self.worker_group, self.cli_group):
            for error in (OSError, ValueError, TypeError, OverflowError):
                with self.subTest(probe=probe, error=error):
                    self.worker.return_value = 'dead'
                    self.worker_group.return_value = 'dead'
                    self.cli_group.return_value = 'dead'
                    probe.side_effect = error(SECRET)
                    try:
                        self.assertEqual(self.status(), 'running')
                    finally:
                        probe.side_effect = None

    def test_shape_and_status_allowlist(self):
        path = self.receipts / (JID + '.json')
        rows = ([], None, 'text', {}, {'job_id': OTHER, 'status': 'done'},
                {'job_id': JID, 'status': []}, {'job_id': JID, 'status': None},
                self.row(status=SECRET), self.row(status='needs_reconcile'),
                self.row(status='corrupt'))
        for row in rows:
            with self.subTest(row=row):
                path.write_text(json.dumps(row), encoding='utf-8')
                self.assertEqual(self.status(), 'corrupt')

    def test_deep_symlink_parent_rejected(self):
        self.receipt(status='done')
        link = self.root / 'linked-state'
        link.symlink_to(self.state, target_is_directory=True)
        with mock.patch.object(wait.jobs.runner, 'STATE', link):
            with self.assertRaises(wait.WaitError):
                wait.open_jobs_dir()
        linked_jobs = self.root / 'other-state'
        linked_jobs.mkdir()
        (linked_jobs / 'jobs').symlink_to(self.receipts, target_is_directory=True)
        with mock.patch.object(wait.jobs.runner, 'STATE', linked_jobs):
            with self.assertRaises(wait.WaitError):
                wait.open_jobs_dir()

    def test_parent_swap_after_open_cannot_redirect_wait(self):
        original = self.receipt()
        outside = self.root / 'outside'
        (outside / 'jobs').mkdir(parents=True)
        (outside / 'jobs' / original.name).write_text(
            json.dumps(self.row(status='failed')), encoding='utf-8')
        pinned = self.root / 'pinned-state'
        real_open = wait.open_jobs_dir

        def open_and_swap():
            fd = real_open()
            self.state.rename(pinned)
            self.state.symlink_to(outside, target_is_directory=True)
            return fd

        def transition(seconds):
            (pinned / 'jobs' / original.name).write_text(
                json.dumps(self.row(status='done')), encoding='utf-8')

        with mock.patch.object(wait, 'open_jobs_dir', side_effect=open_and_swap), \
                mock.patch.object(wait.time, 'sleep', side_effect=transition):
            result = wait.wait(self.args('--timeout-sec', '1'))
        self.assertEqual(result['statuses'][JID], 'done')
        self.assertEqual(json.loads((outside / 'jobs' / original.name).read_text())['status'], 'failed')

    def test_parent_swap_during_component_walk_cannot_redirect(self):
        self.receipt(status='done')
        outside = self.root / 'outside'
        (outside / 'jobs').mkdir(parents=True)
        (outside / 'jobs' / (JID + '.json')).write_text(
            json.dumps(self.row(status='failed')), encoding='utf-8')
        real_open = os.open
        swapped = []

        def open_and_swap(path, flags, *args, **kwargs):
            fd = real_open(path, flags, *args, **kwargs)
            if path == 'state' and kwargs.get('dir_fd') is not None and not swapped:
                self.state.rename(self.root / 'pinned')
                self.state.symlink_to(outside, target_is_directory=True)
                swapped.append(True)
            return fd

        with mock.patch.object(wait.os, 'open', side_effect=open_and_swap):
            self.assertEqual(self.status(), 'done')
        self.assertEqual(swapped, [True])

    def test_macos_top_level_tmp_symlink(self):
        if not Path('/tmp').is_symlink():
            self.skipTest('OS has no top-level /tmp symlink')
        alias_target = Path(os.path.realpath('/tmp'))
        try:
            suffix = self.state.relative_to(alias_target)
        except ValueError:
            self.skipTest('temporary directory is outside the /tmp alias target')
        self.receipt(status='done')
        with mock.patch.object(wait.jobs.runner, 'STATE', Path('/tmp') / suffix):
            self.assertEqual(self.status(), 'done')

    def test_only_first_component_is_resolved(self):
        self.receipt(status='done')
        realpath = os.path.realpath
        with mock.patch.object(wait.os.path, 'realpath', wraps=realpath) as resolve:
            self.assertEqual(self.status(), 'done')
        resolve.assert_called_once_with('/' + self.state.parts[1])

    def test_oversized_receipt_is_bounded_and_corrupt(self):
        path = self.receipts / (JID + '.json')
        path.write_bytes(b' ' * (wait.MAX_RECEIPT_BYTES + 100))
        real_fdopen = os.fdopen
        reads = []

        class ObservedStream:
            def __init__(self, stream):
                self.stream = stream

            def __enter__(self):
                self.stream.__enter__()
                return self

            def __exit__(self, *args):
                return self.stream.__exit__(*args)

            def read(self, count):
                reads.append(count)
                return self.stream.read(count)

        with mock.patch.object(wait.os, 'fdopen', side_effect=lambda *a, **kw:
                               ObservedStream(real_fdopen(*a, **kw))):
            self.assertEqual(self.status(), 'corrupt')
        self.assertEqual(reads, [wait.MAX_RECEIPT_BYTES + 1])

    def test_receipt_symlink_directory_and_fifo_are_promptly_corrupt(self):
        target = self.root / 'secret.json'
        target.write_text(json.dumps(self.row(status='done')), encoding='utf-8')
        for index, kind in enumerate(('symlink', 'directory', 'fifo')):
            job_id = format(index, '032x')
            path = self.receipts / (job_id + '.json')
            if kind == 'symlink':
                path.symlink_to(target)
            elif kind == 'directory':
                path.mkdir()
            else:
                os.mkfifo(path)
            with self.subTest(kind=kind):
                started = time.monotonic()
                result = wait.wait(wait.parse_args(['--job-id', job_id]))
                self.assertEqual(result['statuses'][job_id], 'corrupt')
                self.assertLess(time.monotonic() - started, 1)

    def test_transient_json_and_utf8_errors_retry_and_recover(self):
        path = self.receipts / (JID + '.json')
        for initial in (b'{', b'\xff'):
            path.write_bytes(initial)
            attempts = []

            def recover(seconds):
                attempts.append(seconds)
                if len(attempts) == 2:
                    path.write_text(json.dumps(self.row(status='done')), encoding='utf-8')

            with self.subTest(initial=initial), mock.patch.object(wait.time, 'sleep', side_effect=recover):
                self.assertEqual(self.status(), 'done')
            self.assertEqual(attempts, [0.02, 0.02])

    def test_permanent_decode_errors_and_deep_json_are_corrupt(self):
        path = self.receipts / (JID + '.json')
        for raw in (b'{', b'\xff', b'[' * 2000 + b']' * 2000):
            path.write_bytes(raw)
            with self.subTest(raw=raw[:4]), mock.patch.object(wait.time, 'sleep') as sleep:
                self.assertEqual(self.status(), 'corrupt')
                self.assertEqual(sleep.call_args_list, [mock.call(0.02), mock.call(0.02)])

    def test_no_mutating_helpers_or_write_opens(self):
        self.receipt(status='done')
        real_open = os.open
        receipt_opens = []
        directory_opens = []

        def checked_open(path, flags, *args, **kwargs):
            self.assertEqual(flags & os.O_ACCMODE, os.O_RDONLY)
            self.assertFalse(flags & (os.O_CREAT | os.O_TRUNC | os.O_APPEND))
            self.assertTrue(flags & os.O_NOFOLLOW)
            self.assertTrue(flags & os.O_CLOEXEC)
            if str(path).endswith('.json'):
                self.assertIsNotNone(kwargs.get('dir_fd'))
                self.assertEqual(path, JID + '.json')
                self.assertTrue(flags & os.O_NONBLOCK)
                receipt_opens.append(path)
            else:
                self.assertTrue(flags & os.O_DIRECTORY)
                directory_opens.append(path)
            return real_open(path, flags, *args, **kwargs)

        with contextlib.ExitStack() as stack:
            for name in ('directory', 'job_path', 'load', 'reconcile', 'update', 'locked', 'atomic'):
                stack.enter_context(mock.patch.object(wait.jobs, name, side_effect=AssertionError(name)))
            stack.enter_context(mock.patch.object(wait.jobs.runner, 'private_dir', side_effect=AssertionError))
            for name in ('mkdir', 'chmod', 'fchmod', 'truncate', 'ftruncate', 'rename', 'replace', 'write'):
                stack.enter_context(mock.patch.object(wait.os, name, side_effect=AssertionError(name)))
            stack.enter_context(mock.patch.object(wait.jobs.fcntl, 'flock', side_effect=AssertionError))
            stack.enter_context(mock.patch('builtins.open', side_effect=AssertionError))
            stack.enter_context(mock.patch.object(wait.os, 'open', side_effect=checked_open))
            result = wait.wait(self.args())
        self.assertTrue(result['ok'])
        self.assertEqual(receipt_opens, [JID + '.json'])
        self.assertTrue(directory_opens)

    def test_no_secret_prompt_or_path_leakage(self):
        self.receipt(status=SECRET, prompt=SECRET, summary=SECRET, error=SECRET,
                     branch=SECRET, logs=[SECRET], env={'TOKEN': SECRET})
        code, out, err = self.invoke(['--job-id', JID])
        self.assertEqual((code, err), (0, ''))
        result = json.loads(out)
        self.assertEqual(set(result), OUTPUT_KEYS)
        self.assertEqual(result['statuses'], {JID: 'corrupt'})
        for value in (SECRET, str(self.root), 'prompt', 'summary', 'branch', 'TOKEN'):
            self.assertNotIn(value, out + err)

    @staticmethod
    def inventory(root):
        entries = {}
        for parent, directories, files in os.walk(root, followlinks=False):
            directories[:] = [name for name in directories
                              if name not in ('.git', '.aws', '.agents', '.codex')]
            for name in directories + files:
                path = Path(parent) / name
                info = path.lstat()
                entries[str(path.relative_to(root))] = (
                    info.st_mode, info.st_size, info.st_mtime_ns, info.st_ctime_ns)
        return entries

    def test_subprocess_direct_invocation_zero_mutation_and_executable_mode(self):
        self.receipt(status='done', prompt=SECRET)
        worktree = self.root / 'worktree'
        worktree.mkdir()
        (worktree / 'sentinel').write_text('untouched', encoding='utf-8')
        before_repo = self.inventory(REPO)
        before_fixtures = self.inventory(self.root)
        result = self.child('--job-id', JID)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stderr, '')
        self.assertEqual(json.loads(result.stdout)['statuses'], {JID: 'done'})
        self.assertEqual(self.inventory(REPO), before_repo)
        self.assertEqual(self.inventory(self.root), before_fixtures)
        self.assertTrue(os.access(SCRIPT, os.X_OK))
        self.assertEqual(stat.S_IMODE(SCRIPT.stat().st_mode) & stat.S_IXUSR, stat.S_IXUSR)
        if (REPO / '.git').exists():
            staged = subprocess.run(
                ['git', 'ls-files', '--stage', '--', 'mcp/ai-bridge-mcp/wait.py'],
                cwd=str(REPO), env=self.child_env(), capture_output=True,
                text=True, timeout=5, check=True)
            entries = staged.stdout.splitlines()
            self.assertEqual(len(entries), 1, staged.stdout)
            metadata, path = entries[0].split('\t', 1)
            self.assertEqual(metadata.split()[0], '100755')
            self.assertEqual(path, 'mcp/ai-bridge-mcp/wait.py')
        self.assertTrue(SCRIPT.read_bytes().startswith(b'#!/usr/bin/env python3\n'))

    def test_subprocess_umask_077_copy_zero_mutation(self):
        self.receipt(status='done', prompt=SECRET)
        previous_umask = os.umask(0o077)
        try:
            copied = self.root / 'private-copy'
            copied.mkdir()
            for name in ('wait.py', 'jobs.py', 'runner.py', 'worktree.py'):
                target = copied / name
                target.write_bytes(SCRIPT.with_name(name).read_bytes())
                if name == 'wait.py':
                    target.chmod(0o700)
                self.assertEqual(stat.S_IMODE(target.stat().st_mode),
                                 0o700 if name == 'wait.py' else 0o600)
            before_repo = self.inventory(REPO)
            before_fixtures = self.inventory(self.root)
            result = subprocess.run(
                [str(copied / 'wait.py'), '--job-id', JID], cwd=str(self.root),
                env=self.child_env(), capture_output=True, text=True, timeout=5)
        finally:
            os.umask(previous_umask)
        self.assertEqual((result.returncode, result.stderr), (0, ''))
        self.assertEqual(len(result.stdout.splitlines()), 1)
        payload = json.loads(result.stdout)
        self.assertEqual(set(payload), OUTPUT_KEYS)
        self.assertTrue(payload['ok'])
        self.assertEqual(payload['statuses'], {JID: 'done'})
        self.assertEqual(result.stdout, json.dumps(payload, separators=(',', ':'),
                                                 allow_nan=False) + '\n')
        self.assertEqual(self.inventory(REPO), before_repo)
        self.assertEqual(self.inventory(self.root), before_fixtures)

    def test_subprocess_missing_state_and_invalid_arguments_do_not_leak(self):
        missing = self.root / 'missing-state'
        for argv in (['--job-id', JID], ['--job-id', SECRET],
                     ['--job-id', JID, '--poll-interval', SECRET]):
            with self.subTest(argv=argv):
                result = self.child(*argv, state=missing)
                self.assertEqual(result.returncode, 2)
                self.assertEqual(result.stdout, '')
                self.assertEqual(set(json.loads(result.stderr)), {'ok', 'error'})
                self.assertNotIn(SECRET, result.stderr)
                self.assertNotIn(str(missing), result.stderr)
                self.assertFalse(missing.exists())

    def test_signals_clean_exit_without_traceback(self):
        self.receipt()
        # Only the subprocess's probes are replaced; no ps, process-env reads,
        # models, network listeners, or additional fixture files are needed.
        harness = (
            "import sys; sys.dont_write_bytecode=True; "
            "sys.path.insert(0, sys.argv.pop(1)); import wait; "
            "wait.jobs.worker_state=lambda row: "
            "(sys.stderr.write('ready\\n'),sys.stderr.flush(),'alive')[-1]; "
            "wait.jobs.worker_group_state=lambda row:'unknown'; "
            "wait.jobs.cli_group_state=lambda row:'unknown'; sys.exit(wait.main())"
        )
        for signum in (signal.SIGINT, signal.SIGTERM):
            with self.subTest(signum=signum):
                process = subprocess.Popen(
                    [sys.executable, '-c', harness, str(SCRIPT.parent), '--job-id', JID],
                    cwd=str(self.root), env=self.child_env(), stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE, text=True)
                try:
                    readable, _, _ = select.select([process.stderr], [], [], 4)
                    self.assertTrue(readable, 'child did not reach the polling loop')
                    self.assertEqual(process.stderr.readline(), 'ready\n')
                    process.send_signal(signum)
                    out, err = process.communicate(timeout=4)
                    self.assertEqual(process.returncode, 128 + signum)
                    self.assertEqual((out, err), ('', ''))
                finally:
                    if process.poll() is None:
                        process.kill()
                    process.communicate(timeout=4)

    def test_pinned_fd_closed_and_signal_handlers_restored(self):
        self.receipt(status='done')
        opened = []
        real_open = wait.open_jobs_dir

        def record_open():
            fd = real_open()
            opened.append(fd)
            return fd

        previous = {sig: signal.getsignal(sig) for sig in (signal.SIGINT, signal.SIGTERM)}
        with mock.patch.object(wait, 'open_jobs_dir', side_effect=record_open):
            self.assertEqual(self.invoke(['--job-id', JID])[0], 0)
        for fd in opened:
            with self.assertRaises(OSError):
                os.fstat(fd)
        for sig, handler in previous.items():
            self.assertEqual(signal.getsignal(sig), handler)

    def test_pinned_fd_closed_on_preflight_error_and_interruption(self):
        for failure in ('missing', 'signal'):
            self.receipt()
            opened = []
            real_open = wait.open_jobs_dir

            def record_open():
                fd = real_open()
                opened.append(fd)
                return fd

            with self.subTest(failure=failure), \
                    mock.patch.object(wait, 'open_jobs_dir', side_effect=record_open):
                if failure == 'missing':
                    with self.assertRaises(wait.WaitError):
                        wait.wait(self.args(OTHER))
                else:
                    with mock.patch.object(wait, 'read_status', side_effect=wait._Interrupted(signal.SIGTERM)):
                        with self.assertRaises(wait._Interrupted):
                            wait.wait(self.args())
            for fd in opened:
                with self.assertRaises(OSError):
                    os.fstat(fd)


if __name__ == '__main__':
    unittest.main()
