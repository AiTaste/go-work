"""Portable dashboard tests: all terminal input and job storage are isolated mocks."""
import builtins
from contextlib import ExitStack
import io
import json
import os
from pathlib import Path
import runpy
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

import platform_compat as pc
import watch
from test_wait import link_directory, windows_snapshot


class CLITests(unittest.TestCase):
    def test_read_only_implies_once(self):
        for args in (['--read-only'], ['--read-only', '--once', '-d']):
            with self.subTest(args=args), \
                 mock.patch.object(watch, 'render', return_value='snapshot') as render, \
                 mock.patch.object(sys, 'stdout', io.StringIO()) as output, \
                 mock.patch.object(watch, '_interactive_loop', side_effect=AssertionError('interactive')), \
                 mock.patch.object(watch.time, 'sleep', side_effect=AssertionError('slept')):
                watch.main(args + ['--color', 'never'])
                render.assert_called_once_with(color=False, brief='-d' not in args,
                                               limit=6 if '-d' in args else 20,
                                               once=True, read_only=True)
                self.assertEqual(output.getvalue(), 'snapshot\n')

    def assert_cli(self, argv, brief=True, limit=20):
        with mock.patch.object(watch, 'render', return_value='snapshot') as render, \
             mock.patch.object(sys, 'stdout', io.StringIO()) as output, \
             mock.patch.object(watch.time, 'sleep', side_effect=AssertionError('once slept')):
            watch.main(argv + ['--once', '--color', 'never'])
        render.assert_called_once_with(color=False, brief=brief, limit=limit, once=True)
        self.assertEqual(output.getvalue(), 'snapshot\n')

    def test_default_brief(self):
        self.assert_cli([])
        self.assertEqual(watch.DEFAULT_BRIEF_LIMIT, 20)
        self.assertEqual(watch.DEFAULT_DETAIL_LIMIT, 6)
        self.assertEqual(watch.DEFAULT_LIMIT, 6)

    def test_detail_aliases(self):
        for flag in ('-d', '--detail'):
            with self.subTest(flag=flag):
                self.assert_cli([flag], brief=False, limit=6)

    def test_brief_aliases(self):
        for flag in ('-b', '--brief'):
            with self.subTest(flag=flag):
                self.assert_cli([flag])

    def test_limit_overrides_both_modes_and_argument_orders(self):
        for flag in ('-n', '--limit'):
            for mode, brief in (([], True), (['-b'], True), (['-d'], False)):
                for args in (mode + [flag, '15'], [flag, '15'] + mode):
                    with self.subTest(args=args):
                        self.assert_cli(args, brief=brief, limit=15)

    def test_all_overrides_limit(self):
        for flag in ('-a', '--all'):
            for mode, brief in (([], True), (['--detail'], False)):
                with self.subTest(flag=flag, mode=mode):
                    self.assert_cli(mode + [flag], brief=brief, limit=None)
                    self.assert_cli(mode + [flag, '-n', '15'], brief=brief, limit=None)

    def test_modes_are_mutually_exclusive(self):
        for args in (['-b', '-d'], ['--detail', '--brief']):
            with self.subTest(args=args), mock.patch.object(sys, 'stderr', io.StringIO()):
                with self.assertRaises(SystemExit) as error:
                    watch.main(args)
                self.assertEqual(error.exception.code, 2)

    def test_rejects_nonpositive_and_invalid_limits(self):
        for value in ('0', '-1', '1.5', 'bad'):
            with self.subTest(value=value), mock.patch.object(sys, 'stderr', io.StringIO()):
                with self.assertRaises(SystemExit) as error:
                    watch.main(['--once', '-n', value])
                self.assertEqual(error.exception.code, 2)

    def test_color_always(self):
        with mock.patch.object(watch, 'render', return_value='frame') as render, \
             mock.patch.object(sys, 'stdout', io.StringIO()):
            watch.main(['--once', '--color', 'always'])
        self.assertTrue(render.call_args.kwargs['color'])


class ReadOnlyTests(unittest.TestCase):
    def snapshot(self, state, **kwargs):
        with ExitStack() as stack:
            stack.enter_context(mock.patch.object(watch.runner, 'STATE', state))
            for name in ('directory', 'load_recent_ids', 'load', 'reconcile', 'try_reconcile', 'locked', 'atomic'):
                stack.enter_context(mock.patch.object(watch.jobs, name, create=True,
                    side_effect=AssertionError('read-only called ' + name)))
            stack.enter_context(mock.patch.object(pc, 'open_lock_file', side_effect=AssertionError('lock')))
            stack.enter_context(mock.patch.object(Path, 'mkdir', side_effect=AssertionError('mkdir')))
            return watch.render(read_only=True, **kwargs)

    def test_missing_state_and_jobs_create_nothing(self):
        with tempfile.TemporaryDirectory(prefix='ai-bridge-watch-readonly-') as tmp:
            root = Path(tmp)
            for state in (root / 'missing', root):
                with self.subTest(state=state):
                    output = self.snapshot(state)
                    self.assertIn('No jobs found', output)
                    self.assertIn('Snapshot · ', output)
                    self.assertEqual(list(root.iterdir()), [])
            env = dict(os.environ, AI_BRIDGE_STATE_DIR=str(root / 'cli-missing'))
            result = subprocess.run([sys.executable, '-B', watch.__file__, '--read-only', '--color', 'never'],
                                    env=env, capture_output=True, text=True, timeout=10)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn('No jobs found', result.stdout)
            self.assertEqual(list(root.iterdir()), [])

    def test_existing_snapshot_never_writes_or_reconciles_and_skips_unsafe_files(self):
        with tempfile.TemporaryDirectory(prefix='ai-bridge-watch-readonly-') as tmp:
            root = Path(tmp)
            directory = root / 'jobs'
            directory.mkdir()
            for i in range(3):
                jid = '%032x' % i
                row = dict(job_id=jid, title='snapshot-%d' % i, status='running' if i == 2 else 'done',
                           phase='thinking', started_epoch=1700000000 + i, branch_name='ai-bridge/test',
                           reasoning_effort='high', changed_files_count=0, recent_events=[],
                           worker_pid=123, worktree_path=str(root))
                (directory / (jid + '.json')).write_text(json.dumps(row))
            (directory / ('a' * 32 + '.json')).write_text('{')
            target = root / 'linked-receipt'
            target.write_text(json.dumps(dict(row, job_id='b' * 32, title='unsafe-linked-row')))
            link = directory / ('b' * 32 + '.json')
            if pc.IS_WINDOWS:
                target_dir = root / 'junction-target'
                target_dir.mkdir()
                link_directory(link, target_dir)
            else:
                link.symlink_to(target)
            (directory / ('c' * 32 + '.json')).mkdir()
            if not pc.IS_WINDOWS:
                os.mkfifo(directory / ('d' * 32 + '.json'))
            (directory / ('e' * 32 + '.json')).write_text('[]')
            (directory / ('f' * 32 + '.json')).write_bytes(b'\xff')
            (directory / 'recent.json').write_text('["%s"]' % ('0' * 32))

            def disk_state():
                return {str(p.relative_to(root)): (p.lstat().st_mode, p.lstat().st_mtime_ns,
                        p.lstat().st_ctime_ns, p.read_bytes() if p.is_file() and not p.is_symlink() else None)
                        for p in (root, *root.iterdir(), *directory.iterdir())}

            before = disk_state()
            for brief in (True, False):
                with self.subTest(brief=brief):
                    output = self.snapshot(root, brief=brief, limit=None)
                    self.assertEqual(output.count('snapshot-'), 3)
                    self.assertNotIn('unsafe-linked-row', output)
                    self.assertLess(output.index('snapshot-2'), output.index('snapshot-1'))
                    self.assertLess(output.index('snapshot-1'), output.index('snapshot-0'))
                    limited = self.snapshot(root, brief=brief, limit=1)
                    self.assertIn('snapshot-2', limited)
                    self.assertNotIn('snapshot-1', limited)
            self.assertEqual(disk_state(), before)

    def test_read_only_skips_oversized_receipt(self):
        with tempfile.TemporaryDirectory(prefix='ai-bridge-watch-readonly-') as tmp:
            root = Path(tmp)
            directory = root / 'jobs'
            directory.mkdir()
            jid = 'a' * 32
            row = dict(job_id=jid, title='oversized-receipt', status='done', phase='done',
                       started_epoch=1700000000, branch_name='ai-bridge/test',
                       reasoning_effort='high', changed_files_count=0, recent_events=[],
                       padding='x' * (1024 * 1024))
            receipt = directory / (jid + '.json')
            receipt.write_text(json.dumps(row))
            self.assertGreater(receipt.stat().st_size, 1024 * 1024)
            before = receipt.read_bytes()
            with mock.patch.object(watch.runner, 'STATE', root), \
                 mock.patch.object(sys, 'stdout', io.StringIO()) as output:
                watch.main(['--read-only', '--color', 'never'])
            self.assertIn('No jobs found', output.getvalue())
            self.assertNotIn('oversized-receipt', output.getvalue())
            self.assertEqual(receipt.read_bytes(), before)

    def test_symlink_or_non_directory_jobs_are_ignored(self):
        with tempfile.TemporaryDirectory(prefix='ai-bridge-watch-readonly-') as tmp:
            root = Path(tmp)
            target = root / 'target'
            target.mkdir()
            jid = 'a' * 32
            (target / (jid + '.json')).write_text(json.dumps(dict(
                job_id=jid, title='unsafe-directory-row', status='done', phase='done',
                started_epoch=1700000000, branch_name='ai-bridge/test', reasoning_effort='high',
                changed_files_count=0, recent_events=[])))
            for kind in ('symlink', 'file'):
                state = root / kind
                state.mkdir()
                if kind == 'symlink':
                    link_directory(state / 'jobs', target)
                else:
                    (state / 'jobs').write_text('not a directory')
                self.assertIn('No jobs found', self.snapshot(state))

    def test_windows_read_only_handles(self):
        row = dict(job_id='a' * 32, status='done', title='windows-snapshot', phase='done',
                   started_epoch=1700000000, branch_name='ai-bridge/test', reasoning_effort='high',
                   changed_files_count=0, recent_events=[])
        with windows_snapshot(row) as pin, mock.patch.object(sys, 'stdout', io.StringIO()) as output, \
                mock.patch.object(watch.jobs, 'reconcile', create=True, side_effect=AssertionError):
            watch.main(['--read-only', '--color', 'never'])
            self.assertIn('windows-snapshot', output.getvalue())
            pin.assert_called_once_with(watch.runner.STATE / 'jobs')

    def test_windows_junction_refused_before_listing(self):
        with mock.patch.object(pc, 'IS_WINDOWS', True), \
                mock.patch.object(pc, '_long_path', side_effect=lambda p: p), \
                mock.patch.object(pc, 'is_reparse_point', side_effect=lambda p: p.name == 'jobs'), \
                mock.patch.object(pc, '_create_file', side_effect=AssertionError):
            self.assertIn('No jobs found', self.snapshot(Path('C:/Work/state')))

    def test_symlinked_state_dir_ancestor_is_ignored(self):
        with tempfile.TemporaryDirectory(prefix='ai-bridge-watch-readonly-') as tmp:
            root = Path(tmp)
            real_state = root / 'real-state'
            jobs_dir = real_state / 'jobs'
            jobs_dir.mkdir(parents=True)
            jid = 'b' * 32
            (jobs_dir / (jid + '.json')).write_text(json.dumps(dict(
                job_id=jid, title='redirected-state-row', status='done', phase='done',
                started_epoch=1700000000, branch_name='ai-bridge/test', reasoning_effort='high',
                changed_files_count=0, recent_events=[])))
            self.assertIn('redirected-state-row', self.snapshot(real_state))
            alias = root / 'state-alias'
            link_directory(alias, real_state)
            output = self.snapshot(alias)
            self.assertIn('No jobs found', output)
            self.assertNotIn('redirected-state-row', output)


class StateTests(unittest.TestCase):
    def setUp(self):
        self.state = watch.DashboardState()

    def keys(self, text):
        for ch in text:
            self.state.handle_key(ch)

    def test_initial_state(self):
        self.assertTrue(self.state.brief)
        self.assertEqual(self.state.effective_limit, 20)
        self.assertFalse(self.state.all_jobs)
        self.assertFalse(self.state.prompt_active)
        self.assertEqual(self.state.prompt_buf, '')
        self.assertEqual(self.state.notice, '')
        self.assertFalse(self.state.quit_requested)
        self.assertIsNone(self.state.prompt_text)

    def test_mode_keys_reset_limit_all_and_notice(self):
        for key, brief, limit in (('b', True, 20), ('B', True, 20),
                                  ('d', False, 6), ('D', False, 6)):
            with self.subTest(key=key):
                self.state.all_jobs = True
                self.state.limit = 35
                self.state.notice = 'old notice'
                self.state.handle_key(key)
                self.assertEqual((self.state.brief, self.state.effective_limit), (brief, limit))
                self.assertFalse(self.state.all_jobs)
                self.assertEqual(self.state.notice, '')

    def test_tab_and_space_toggle_and_reset(self):
        for key in ('\t', ' '):
            self.state = watch.DashboardState()
            with self.subTest(key=key):
                self.keys('a' + key)
                self.assertEqual((self.state.brief, self.state.effective_limit), (False, 6))
                self.assertFalse(self.state.all_jobs)
                self.keys(key)
                self.assertEqual((self.state.brief, self.state.effective_limit), (True, 20))

    def test_all_toggle_restores_current_mode_default(self):
        for mode, limit in (('b', 20), ('d', 6)):
            with self.subTest(mode=mode):
                self.keys(mode + 'n15\na')
                self.assertTrue(self.state.all_jobs)
                self.assertIsNone(self.state.limit)
                self.assertIsNone(self.state.effective_limit)
                self.keys('A')
                self.assertFalse(self.state.all_jobs)
                self.assertEqual(self.state.effective_limit, limit)

    def test_numeric_prompt_applies_immediately(self):
        self.keys('aN30')
        self.assertTrue(self.state.prompt_active)
        self.assertIn('Rows: 30_', self.state.prompt_text)
        self.assertIsNone(self.state.effective_limit)
        self.keys('\r')
        self.assertEqual(self.state.limit, 30)
        self.assertFalse(self.state.all_jobs)
        self.assertFalse(self.state.prompt_active)

    def test_backspace_variants(self):
        for key in ('\x7f', '\b'):
            with self.subTest(key=key):
                self.keys('n' + key + '12' + key + '5\n')
                self.assertEqual(self.state.effective_limit, 15)

    def test_escape_cancels_without_changing_limit_or_all(self):
        for all_jobs in (False, True):
            with self.subTest(all_jobs=all_jobs):
                self.state = watch.DashboardState(limit=17, all_jobs=all_jobs)
                self.keys('n99\x1b')
                self.assertFalse(self.state.prompt_active)
                self.assertEqual(self.state.limit, 17)
                self.assertEqual(self.state.all_jobs, all_jobs)

    def test_empty_and_zero_leave_limit_unchanged_with_notice(self):
        for value in ('', '0', '00000'):
            with self.subTest(value=value):
                self.state = watch.DashboardState(limit=17, all_jobs=True)
                self.keys('n' + value + '\n')
                self.assertFalse(self.state.prompt_active)
                self.assertEqual(self.state.limit, 17)
                self.assertTrue(self.state.all_jobs)
                self.assertIn('must be >= 1', self.state.notice)
                self.assertEqual(self.state.prompt_text, self.state.notice)
                self.keys('n')
                self.assertEqual(self.state.notice, '')
                self.assertEqual(self.state.prompt_buf, '')

    def test_prompt_caps_at_five_digits(self):
        self.keys('n999999999999')
        self.assertEqual(self.state.prompt_buf, '99999')
        self.keys('\n')
        self.assertEqual(self.state.limit, 99999)

    def test_escape_sequences_and_unknown_controls_do_not_change_state(self):
        for prompt in (False, True):
            self.state = watch.DashboardState(prompt_active=prompt, prompt_buf='12')
            before = vars(self.state).copy()
            for key in ('\x1b[A', '\x1bOA', '\x1b[1;5B', '\x00', '\x04', 'z', ''):
                with self.subTest(prompt=prompt, key=repr(key)):
                    self.state.handle_key(key)
                    self.assertEqual(vars(self.state), before)

    def test_quit_keys_and_prompt_ctrl_c(self):
        for key in ('q', 'Q', '\x03'):
            with self.subTest(key=repr(key)):
                state = watch.DashboardState()
                state.handle_key(key)
                self.assertTrue(state.quit_requested)
        self.keys('n\x03')
        self.assertTrue(self.state.quit_requested)

    def test_prompt_ignores_commands_until_completed(self):
        self.keys('nqQabdN')
        self.assertTrue(self.state.prompt_active)
        self.assertFalse(self.state.quit_requested)
        self.assertEqual(self.state.prompt_buf, '')
        self.assertTrue(self.state.brief)


class KeyboardInputTests(unittest.TestCase):
    def test_arrow_sequences_can_span_reads(self):
        for arrow in (b'\x1b[A', b'\x1bOA', b'\x1b[1;5B', b'\x1b[15~'):
            with self.subTest(arrow=arrow):
                keyboard = watch._KeyboardInput()
                result = []
                for byte in arrow:
                    result += keyboard.feed(bytes([byte]), 0.0)
                self.assertEqual(result, [])
                self.assertIsNone(keyboard.deadline)
                self.assertEqual(keyboard.feed(b'n30\rq', 0.0), list('n30\rq'))

    def test_lone_escape_has_short_deadline(self):
        keyboard = watch._KeyboardInput()
        self.assertEqual(keyboard.feed(b'\x1b', 1.0), [])
        self.assertEqual(keyboard.expire(1.01), [])
        self.assertEqual(keyboard.expire(1.04), ['\x1b'])
        self.assertIsNone(keyboard.deadline)

    def test_incomplete_escape_expires_without_becoming_a_command(self):
        keyboard = watch._KeyboardInput()
        keyboard.feed(b'\x1b[1;', 0.0)
        self.assertEqual(keyboard.expire(0.04), [])
        self.assertEqual(keyboard.feed(b'd', 0.05), ['d'])

    def test_ctrl_c_is_never_swallowed(self):
        keyboard = watch._KeyboardInput()
        self.assertEqual(keyboard.feed(b'\x1b[\x03', 0.0), ['\x03'])
        self.assertIsNone(keyboard.deadline)


class TTYOutput(io.StringIO):
    def isatty(self):
        return True


class StopTests(unittest.TestCase):
    def test_stop_raises_immediately_and_records_request(self):
        self.addCleanup(watch._reset_stop)
        with self.assertRaises(KeyboardInterrupt):
            watch._stop_dashboard(watch.signal.SIGINT, None)
        self.assertTrue(watch._stop_requested)

    @unittest.skipUnless(os.name == 'posix', 'requires POSIX pipe signals')
    def test_sigterm_interrupts_full_stdout_pipe(self):
        script = """
import os, watch

os.set_blocking(1, False)
try:
    while True:
        os.write(1, b'x' * 4096)
except BlockingIOError:
    os.set_blocking(1, True)

def render(**kwargs):
    os.write(2, b'R')
    return 'frame'

watch.render = render
watch.main([])
"""
        with subprocess.Popen([sys.executable, '-B', '-c', script], cwd=Path(watch.__file__).parent,
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE) as child:
            try:
                # Wait for the first live frame, keeping stdout full through interpreter shutdown.
                self.assertTrue(watch.select.select([child.stderr], [], [], 5)[0])
                self.assertEqual(child.stderr.read(1), b'R')
                with self.assertRaises(subprocess.TimeoutExpired):
                    child.wait(timeout=0.1)
                child.terminate()
                self.assertEqual(child.wait(timeout=3), 0)
            finally:
                if child.poll() is None:
                    child.kill()

    def test_nested_deferral_delivers_stop_on_outer_exit(self):
        self.addCleanup(watch._reset_stop)
        completed = False
        with self.assertRaises(KeyboardInterrupt):
            with watch._defer_interrupt():
                with watch._defer_interrupt():
                    watch._stop_dashboard(watch.signal.SIGINT, None)
                self.assertTrue(watch._stop_requested)
                completed = True
        self.assertTrue(completed)


class LiveTests(unittest.TestCase):
    windows = False

    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        stack.enter_context(mock.patch.object(pc, 'IS_WINDOWS', self.windows))
        stack.enter_context(mock.patch.object(watch.signal, 'SIGBREAK', 21, create=True))
        self.signals = (watch.signal.SIGINT, watch.signal.SIGTERM, watch.signal.SIGBREAK)
        self.stdin = mock.Mock()
        self.stdin.isatty.return_value = True
        self.stdin.fileno.return_value = 7
        stack.enter_context(mock.patch.object(sys, 'stdin', self.stdin))
        self.output = stack.enter_context(mock.patch.object(sys, 'stdout', TTYOutput()))
        self.termios = stack.enter_context(mock.patch.object(watch, 'termios', mock.Mock()))
        self.tty = stack.enter_context(mock.patch.object(watch, 'tty', mock.Mock()))
        self.old = ['saved settings']
        self.termios.tcgetattr.return_value = self.old
        self.select = stack.enter_context(mock.patch.object(watch.select, 'select', return_value=([7], [], [])))
        self.read = stack.enter_context(mock.patch.object(watch.os, 'read', side_effect=[b'q']))
        self.render = stack.enter_context(mock.patch.object(watch, 'render', return_value='frame'))
        self.clock = stack.enter_context(mock.patch.object(watch.time, 'monotonic', return_value=0.0))
        self.sleep = stack.enter_context(mock.patch.object(watch.time, 'sleep', side_effect=KeyboardInterrupt))
        self.getsignal = stack.enter_context(mock.patch.object(watch.signal, 'getsignal', side_effect=lambda sig: ('old', sig)))
        self.signal = stack.enter_context(mock.patch.object(watch.signal, 'signal'))

    def run_main(self, *args):
        watch.main(list(args) + ['--color', 'never'])

    def assert_signals_restored(self):
        installed = [mock.call(sig, watch._stop_dashboard) for sig in self.signals]
        restored = [mock.call(sig, ('old', sig)) for sig in reversed(self.signals)]
        self.assertEqual(self.signal.call_args_list, installed + restored)
        self.assertFalse(watch._stop_requested)
        self.signal.reset_mock()

    def assert_restored(self):
        self.termios.tcsetattr.assert_called_once_with(7, self.termios.TCSADRAIN, self.old)
        self.assert_signals_restored()

    def assert_no_terminal_input(self):
        self.termios.tcgetattr.assert_not_called()
        self.termios.tcsetattr.assert_not_called()
        self.tty.setcbreak.assert_not_called()
        self.select.assert_not_called()
        self.read.assert_not_called()


class TerminalTests(LiveTests):
    def test_partial_signal_setup_restores_installed_handler(self):
        self.signal.side_effect = [None, KeyboardInterrupt, None]
        self.run_main()
        self.assertEqual(self.signal.call_args_list, [
            mock.call(watch.signal.SIGINT, watch._stop_dashboard),
            mock.call(watch.signal.SIGTERM, watch._stop_dashboard),
            mock.call(watch.signal.SIGINT, ('old', watch.signal.SIGINT))])
        self.assert_no_terminal_input()

    def test_cbreak_and_immediate_redraw_for_each_key(self):
        self.read.side_effect = [b'n30\r', b'd', b'q']
        self.run_main()
        self.tty.setcbreak.assert_called_once_with(7)
        self.assertEqual(self.render.call_count, 6)
        frames = [call.kwargs for call in self.render.call_args_list]
        self.assertEqual((frames[0]['brief'], frames[0]['limit']), (True, 20))
        self.assertIn('Rows: _', frames[1]['prompt_text'])
        self.assertIn('Rows: 3_', frames[2]['prompt_text'])
        self.assertIn('Rows: 30_', frames[3]['prompt_text'])
        self.assertEqual(frames[4]['limit'], 30)
        self.assertIsNone(frames[4]['prompt_text'])
        self.assertEqual((frames[5]['brief'], frames[5]['limit']), (False, 6))
        self.assertTrue(all(frame['interactive'] and not frame['once'] for frame in frames))
        self.sleep.assert_not_called()
        self.assertEqual(self.output.getvalue().count('\033[2J\033[H'), 6)
        self.assert_restored()

    def test_all_initialization_and_toggle(self):
        self.read.side_effect = [b'a', b'q']
        self.run_main('--detail', '--all')
        self.assertIsNone(self.render.call_args_list[0].kwargs['limit'])
        self.assertEqual(self.render.call_args_list[1].kwargs['limit'], 6)
        self.assert_restored()

    def test_runtime_render_exception_restores_terminal(self):
        self.render.side_effect = RuntimeError('render failed')
        with self.assertRaisesRegex(RuntimeError, 'render failed'):
            self.run_main()
        self.assert_restored()

    def test_signal_during_restore_preserves_render_error(self):
        restored = []

        def restore(fd, when, old):
            watch._stop_dashboard(watch.signal.SIGTERM, None)
            restored.append(old)

        self.termios.tcsetattr.side_effect = restore
        self.render.side_effect = RuntimeError('render failed')
        with self.assertRaisesRegex(RuntimeError, 'render failed'):
            self.run_main()
        self.assertEqual(restored, [self.old])
        self.assert_restored()

    def test_runtime_input_exception_restores_terminal(self):
        self.select.side_effect = OSError('select failed')
        with self.assertRaisesRegex(OSError, 'select failed'):
            self.run_main()
        self.assert_restored()

    def test_cbreak_exception_still_restores_terminal(self):
        self.tty.setcbreak.side_effect = OSError('cbreak failed')
        with self.assertRaisesRegex(OSError, 'cbreak failed'):
            self.run_main()
        self.assert_restored()

    def test_sigterm_handler_interrupts_and_restores(self):
        def terminate(*args):
            handler = dict(call.args for call in self.signal.call_args_list)[watch.signal.SIGTERM]
            handler(watch.signal.SIGTERM, None)
            self.fail('select would retry after a normal handler return')
        self.select.side_effect = terminate
        self.run_main()
        self.assert_restored()

    def test_ctrl_c_and_broken_pipe_restore(self):
        for error in (KeyboardInterrupt, BrokenPipeError):
            with self.subTest(error=error):
                self.termios.tcsetattr.reset_mock()
                self.render.side_effect = error
                self.run_main()
                self.assert_restored()

    def test_eof_exits_without_spinning(self):
        self.read.side_effect = [b'']
        self.run_main()
        self.assertEqual(self.select.call_count, 1)
        self.assert_restored()

    def test_timeout_refreshes_without_keys(self):
        now = [0.0]
        self.clock.side_effect = lambda: now[0]
        def select_once(read, write, error, timeout):
            self.assertGreaterEqual(timeout, 0.0)
            if now[0] < 1.0:
                self.assertGreater(timeout, 0)
                self.assertLessEqual(timeout, 0.1)
                now[0] += timeout
                return [], [], []
            return [7], [], []
        self.select.side_effect = select_once
        self.run_main()
        self.assertEqual(self.render.call_count, 2)
        self.assert_restored()

    def test_split_arrows_are_ignored_and_lone_escape_cancels_prompt(self):
        now = [0.0]
        self.clock.side_effect = lambda: now[0]
        self.read.side_effect = [b'n99', b'\x1b', b'[', b'A', b'\x1b', b'q']
        calls = [0]
        def input_or_escape_timeout(read, write, error, timeout):
            calls[0] += 1
            if calls[0] == 6:
                self.assertAlmostEqual(timeout, 0.03)
                now[0] += timeout
                return [], [], []
            return [7], [], []
        self.select.side_effect = input_or_escape_timeout
        self.run_main()
        frames = [call.kwargs for call in self.render.call_args_list]
        self.assertEqual(len(frames), 5)  # Initial, n, 9, 9, Esc cancellation.
        self.assertIn('Rows: 99_', frames[-2]['prompt_text'])
        self.assertIsNone(frames[-1]['prompt_text'])
        self.assertTrue(all(frame['limit'] == 20 for frame in frames))
        self.assert_restored()

    def test_non_tty_stdin_uses_sleep_fallback(self):
        self.stdin.isatty.return_value = False
        self.run_main()
        self.assert_signals_restored()
        self.assertLessEqual(self.sleep.call_args.args[0], 0.1)
        self.render.assert_called_once()
        self.assert_no_terminal_input()

    def test_non_tty_stdout_uses_sleep_fallback(self):
        with mock.patch.object(sys, 'stdout', io.StringIO()):
            self.run_main()
        self.assert_no_terminal_input()
        self.assert_signals_restored()
        self.assertLessEqual(self.sleep.call_args.args[0], 0.1)
        self.render.assert_called_once()

    def test_once_never_touches_terminal_even_on_tty(self):
        self.run_main('--once')
        self.assert_no_terminal_input()
        self.getsignal.assert_not_called()
        self.signal.assert_not_called()
        self.sleep.assert_not_called()
        self.assertNotIn('\033[2J', self.output.getvalue())
        self.render.assert_called_once_with(color=False, brief=True, limit=20, once=True)

    def test_unavailable_posix_modules_use_fallback(self):
        for missing in ('termios', 'tty'):
            with self.subTest(missing=missing), mock.patch.object(watch, missing, None):
                self.run_main()
                self.assert_signals_restored()
        self.assert_no_terminal_input()


class WindowsTerminalTests(LiveTests):
    windows = True
    source, target = 0x100000007, 0x100000009

    def setUp(self):
        super().setUp()
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.output.fileno = lambda: 9
        self.crt = mock.Mock()
        self.crt.get_osfhandle.side_effect = {7: self.source, 9: self.target}.__getitem__
        stack.enter_context(mock.patch.dict(sys.modules, msvcrt=self.crt))
        self.api = mock.Mock()
        stack.enter_context(mock.patch.object(watch.ct, 'WinDLL', return_value=self.api, create=True))
        self.close = stack.enter_context(mock.patch.object(pc, 'close_handle'))
        self.modes = {self.source: 0x02FF, self.target: 0x10}
        self.api.GetConsoleMode.side_effect = self.get_mode
        self.api.SetConsoleMode.return_value = True
        self.api.PeekConsoleInputW.side_effect = self.peek
        self.api.ReadConsoleInputW.side_effect = self.read_events
        self.events = [[self.key('q')]]
        self.now = 0.0
        self.clock.side_effect = lambda: self.now
        self.sleep.side_effect = self.advance

    def tearDown(self):
        self.api.CloseHandle.assert_not_called()
        self.close.assert_not_called()
        self.assertFalse(self.stdin.close.called)
        self.assertFalse(self.output.closed)

    def advance(self, delay):
        self.assertGreater(delay, 0)
        self.assertLessEqual(delay, 0.050001)
        self.now += delay
        self.assertLess(self.now, 2, 'loop did not stop')

    def get_mode(self, handle, mode):
        if handle not in self.modes:
            return False
        mode._obj.value = self.modes[handle]
        return True

    @staticmethod
    def key(ch='\0', vk=0, ctrl=0, down=True, event=1):
        unit = ch if watch._WCHAR is watch.ct.c_wchar else ord(ch)
        return watch._INPUT_RECORD(event, watch._KEY_EVENT_RECORD(down, 1, vk, 0, unit, ctrl))

    def peek(self, handle, records, capacity, count):
        self.assertEqual(handle, self.source)
        count._obj.value = len(self.events[0])
        if not count._obj.value:
            self.events.pop(0)
        return True

    def read_events(self, handle, records, capacity, count):
        self.assertEqual(handle, self.source)
        batch = self.events.pop(0)
        self.assertGreaterEqual(capacity, len(batch))
        for i, record in enumerate(batch):
            records[i] = record
        count._obj.value = len(batch)
        return True

    def assert_console_restored(self):
        self.assertEqual(self.api.SetConsoleMode.call_args_list, [
            mock.call(self.source, 0xF8), mock.call(self.target, 0x15),
            mock.call(self.target, 0x10), mock.call(self.source, 0x02FF)])
        self.api.SetConsoleMode.reset_mock()
        self.assert_signals_restored()

    def test_stream_handles_and_native_layout(self):
        watch.main(['--color', 'always'])
        self.assertEqual(self.crt.get_osfhandle.call_args_list, [mock.call(7), mock.call(9)])
        self.assertEqual(watch.ct.sizeof(watch._INPUT_RECORD), 20)
        self.assertEqual(watch._KEY_EVENT_RECORD.uChar.offset, 10)
        for name in ('GetConsoleMode', 'SetConsoleMode', 'PeekConsoleInputW', 'ReadConsoleInputW'):
            self.assertIs(getattr(self.api, name).argtypes[0], watch.ct.c_void_p)
        self.assertTrue(self.render.call_args.kwargs['color'])
        self.assertIn('\033[2J\033[H', self.output.getvalue())
        self.assert_console_restored()
        self.assert_no_terminal_input()

    def test_once_and_read_only_never_activate(self):
        for flag in ('--once', '--read-only'):
            self.run_main(flag)
        self.crt.get_osfhandle.assert_not_called()
        self.api.GetConsoleMode.assert_not_called()
        self.getsignal.assert_not_called()
        self.signal.assert_not_called()
        self.sleep.assert_not_called()

    def test_redirected_streams_stop_after_one_slice_on_signal(self):
        for stream in (self.stdin, self.output):
            for sig in self.signals:
                with self.subTest(stream=stream, sig=sig), mock.patch.object(stream, 'isatty', return_value=False):
                    def stop(delay):
                        self.assertGreater(delay, 0)
                        self.assertLessEqual(delay, 0.1)
                        self.assertEqual(self.sleep.call_count, 1)
                        dict(call.args for call in self.signal.call_args_list)[sig](sig, None)
                        self.fail('sleep would resume after a normal handler return')
                    self.sleep.side_effect = stop
                    self.run_main()
                    self.render.assert_called_once()
                    self.render.reset_mock()
                    self.sleep.reset_mock()
                    self.assert_signals_restored()
        self.crt.get_osfhandle.assert_not_called()
        self.assertNotIn('\033', self.output.getvalue())

    def test_invalid_fd_and_unavailable_input_fall_back(self):
        self.sleep.side_effect = KeyboardInterrupt
        for failure in ('fd', 'handle', 'get', 'set'):
            with self.subTest(failure=failure), ExitStack() as stack:
                if failure == 'fd':
                    stack.enter_context(mock.patch.object(self.stdin, 'fileno', side_effect=io.UnsupportedOperation))
                elif failure == 'handle':
                    stack.enter_context(mock.patch.object(self.crt, 'get_osfhandle', side_effect=OSError))
                elif failure == 'get':
                    stack.enter_context(mock.patch.dict(self.modes, {}, clear=True))
                else:
                    self.api.SetConsoleMode.return_value = False
                watch.main(['--color', 'always'])
                self.assertFalse(self.render.call_args.kwargs.get('interactive'))
                self.assertFalse(self.render.call_args.kwargs['color'])
                self.api.PeekConsoleInputW.assert_not_called()
                self.assert_signals_restored()
        self.api.SetConsoleMode.assert_called_once_with(self.source, 0xF8)
        self.assertNotIn('\033', self.output.getvalue())

    def test_non_vt_output_stays_interactive_and_restores_only_input(self):
        for failure in ('set', 'get'):
            with self.subTest(failure=failure):
                self.events = [[self.key('q')]]
                if failure == 'get':
                    self.modes.pop(self.target)
                self.api.SetConsoleMode.side_effect = lambda handle, mode: handle == self.source
                self.render.side_effect = lambda **kw: watch.paint('frame', 'heading', kw['color'])
                watch.main(['--color', 'always'])
                self.assertTrue(self.render.call_args.kwargs['interactive'])
                self.assertNotIn('\033', self.output.getvalue())
                calls = [mock.call(self.source, 0xF8)]
                if failure == 'set':
                    calls.append(mock.call(self.target, 0x15))
                self.assertEqual(self.api.SetConsoleMode.call_args_list, calls + [mock.call(self.source, 0x02FF)])
                self.api.SetConsoleMode.reset_mock()
                self.assert_signals_restored()

    def test_unchanged_modes_never_set(self):
        self.modes = {self.source: 0xF8, self.target: 0x15}
        self.run_main()
        self.api.SetConsoleMode.assert_not_called()
        self.assert_signals_restored()

    def test_restores_on_partial_setup_exception(self):
        # Seed a nonzero input mode before the output probe fails.
        def fail_output(handle, mode):
            if handle == self.target:
                raise KeyboardInterrupt
            return self.get_mode(handle, mode)
        self.api.GetConsoleMode.side_effect = fail_output
        self.run_main()
        self.render.assert_not_called()
        self.assertEqual(self.api.SetConsoleMode.call_args_list,
                         [mock.call(self.source, 0xF8), mock.call(self.source, 0x02FF)])
        self.assert_signals_restored()

    def test_restores_on_render_exception_interrupt_and_break(self):
        for error in (KeyboardInterrupt, RuntimeError, BrokenPipeError):
            with self.subTest(error=error):
                self.render.side_effect = error
                if error is RuntimeError:
                    with self.assertRaises(RuntimeError):
                        self.run_main()
                else:
                    self.run_main()
                self.assert_console_restored()
        self.render.side_effect = None
        self.sleep.side_effect = lambda delay: watch._stop_dashboard(watch.signal.SIGBREAK, None)
        self.run_main()
        self.api.PeekConsoleInputW.assert_not_called()
        self.assert_console_restored()

    def test_key_events_and_ignored_records(self):
        k = self.key
        ignored = [k('q', down=False), k(vk=0x26), k(vk=0x70), k('\xe0', vk=0x28),
                   k('q', event=2), k('q', event=4), k('q', event=16)]
        self.events = [ignored, [k('D')], [k('b')], [k(vk=9)], [k(' ')], [k('A')],
                       [k('n'), k('2'), k('9'), k(vk=8)], [k('7'), k(vk=13)],
                       [k('N')], [k(vk=27)], [k('Q')]]
        with mock.patch.object(watch._KeyboardInput, 'feed', side_effect=AssertionError):
            self.run_main()
        frames = [call.kwargs for call in self.render.call_args_list]
        self.assertEqual([f['brief'] for f in frames[:5]], [True, False, True, False, True])
        self.assertIsNone(frames[5]['limit'])
        self.assertIn('Rows: 2_', frames[6]['prompt_text'])
        self.assertEqual(frames[7]['limit'], 27)
        self.assertIn('Rows: _', frames[8]['prompt_text'])
        self.assertIsNone(frames[9]['prompt_text'])
        self.assertEqual(len(frames), 10)
        self.assert_console_restored()
        for ch in 'qQbBdD\t aAnN0123456789\b\x1b\r':
            self.assertEqual(watch._windows_key(k(ch)), ch)

    def test_physical_ctrl_c_during_prompt_and_long_draw(self):
        for event in (self.key('\x03'), self.key('C', 0x43, 4), self.key(vk=0x43, ctrl=8)):
            with self.subTest(event=event):
                self.events = [[self.key('n'), event]]
                def draw(**kwargs):
                    self.now += 0.06
                    kwargs['check_stop']()
                    self.fail('continued drawing after Ctrl+C')
                self.render.side_effect = draw
                self.run_main()
                self.assert_console_restored()

    def test_idle_refresh_and_no_read_without_peek(self):
        self.events = [[] for _ in range(21)] + [[self.key('q')]]
        self.run_main()
        self.assertEqual(self.render.call_count, 2)
        self.api.ReadConsoleInputW.assert_called_once()
        self.assert_console_restored()


@unittest.skipUnless(watch.HAS_SUPERVISOR, 'requires job reconciliation')
class LiveReconcileTests(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.root = Path(stack.enter_context(tempfile.TemporaryDirectory(prefix='watch-live-')))
        stack.enter_context(mock.patch.object(watch.jobs, 'directory', return_value=self.root))
        stack.enter_context(mock.patch.object(watch, '_stop_requested', False))
        self.output = stack.enter_context(mock.patch.object(sys, 'stdout', io.StringIO()))
        self.sleep = stack.enter_context(mock.patch.object(watch.time, 'sleep', side_effect=KeyboardInterrupt))
        self.recovery = stack.enter_context(mock.patch.object(watch.jobs, '_finish_reconcile_rollback',
                                                              side_effect=AssertionError('lease recovery')))
        self.jid = 'a' * 32
        self.row = dict(job_id=self.jid, title='active fixture', status='running', phase='thinking',
                        started_epoch=1700000000, branch_name='ai-bridge/test', worker_pid=123,
                        worktree_path=str(self.root), reasoning_effort='high', changed_files_count=0,
                        recent_events=[])
        self.receipt = watch.jobs.job_path(self.jid)
        self.receipt.write_text(json.dumps(self.row))

    def test_busy_lock_keeps_receipt_and_retries(self):
        original = self.receipt.read_bytes()
        lock = pc.lock_file

        def nonblocking(fd, **kwargs):
            self.assertTrue(kwargs.get('nonblocking'), 'blocking lock would hang the dashboard')
            lock(fd, **kwargs)

        with watch.jobs.locked(self.jid), mock.patch.object(pc, 'lock_file', side_effect=nonblocking), \
                mock.patch.object(pc, 'unlock_file') as unlock, \
                mock.patch.object(watch.jobs, '_reconcile_locked', side_effect=AssertionError), \
                mock.patch.object(os, 'close', wraps=os.close) as close:
            for flag in ('--brief', '--detail'):
                watch.main([flag, '--color', 'never'])
            unlock.assert_not_called()
            self.assertGreaterEqual(close.call_count, 2)
        output = self.output.getvalue()
        for text in ('RUNNING', 'active fixture', '[stale]'):
            self.assertEqual(output.count(text), 2)
        self.assertNotIn('FAILED', output)
        self.assertEqual(self.receipt.read_bytes(), original)
        with mock.patch.object(watch.jobs, 'worker_state', return_value='alive') as probe:
            frame = watch.render(interactive=True)
            probe.assert_called_once()
            self.assertNotIn('[stale]', frame)
            self.assertIn('RUNNING', frame)

    def test_pending_recovery_never_takes_lease(self):
        self.receipt.write_text(json.dumps(dict(self.row, status='failed', phase='failed',
                                                manifest_release_pending=True)))
        with mock.patch.object(watch.jobs, '_clear_signals'), \
                mock.patch.object(pc, 'lock_file', wraps=pc.lock_file) as lock, \
                mock.patch.object(pc, 'unlock_file', wraps=pc.unlock_file) as unlock:
            watch.main([])
            self.assertIn('FAILED', self.output.getvalue())
            self.assertTrue(lock.call_args.kwargs['nonblocking'])
            unlock.assert_called_once_with(lock.call_args.args[0])
            self.recovery.assert_not_called()
        self.assertTrue(json.loads(self.receipt.read_text())['manifest_release_pending'])

    def test_interrupt_releases_acquired_lock(self):
        with mock.patch.object(watch.jobs, '_reconcile_locked', side_effect=KeyboardInterrupt), \
                mock.patch.object(pc, 'unlock_file', wraps=pc.unlock_file) as unlock:
            watch.main([])
            unlock.assert_called_once()
            with self.assertRaises(OSError):
                os.fstat(unlock.call_args.args[0])
        self.sleep.assert_not_called()

    def test_signal_during_unlock_finishes_before_render_stops(self):
        unlock = pc.unlock_file
        released = []

        def interrupt(fd):
            watch._stop_dashboard(watch.signal.SIGTERM, None)
            unlock(fd)
            released.append(fd)

        with mock.patch.object(watch.jobs, '_reconcile_locked', return_value=self.row), \
                mock.patch.object(pc, 'unlock_file', side_effect=interrupt), \
                self.assertRaises(KeyboardInterrupt):
            watch.render(interactive=True)
        self.assertEqual(len(released), 1)
        with self.assertRaises(OSError):
            os.fstat(released[0])

    def test_all_stops_between_jobs_in_both_passes(self):
        ids = [self.jid, 'b' * 32, 'c' * 32]
        for phase in ('load', 'try_reconcile'):
            with self.subTest(phase=phase), \
                    mock.patch.object(watch, 'scan_job_ids', return_value=ids), \
                    mock.patch.object(watch.jobs, 'load', side_effect=lambda jid: dict(self.row, job_id=jid)), \
                    mock.patch.object(watch.jobs, phase) as step:
                def interrupt(jid):
                    watch._stop_dashboard(watch.signal.SIGINT, None)
                    return dict(self.row, job_id=jid)
                step.side_effect = interrupt
                watch.main(['--all'])
                step.assert_called_once()
                self.sleep.assert_not_called()
                self.assertEqual(self.output.getvalue(), '')

    def test_once_keeps_authoritative_reconciliation(self):
        with mock.patch.object(watch.jobs, 'reconcile', return_value=self.row) as reconcile, \
                mock.patch.object(watch.jobs, 'try_reconcile', side_effect=AssertionError):
            watch.main(['--once'])
            reconcile.assert_called_once_with(self.jid)


class DisplayTests(unittest.TestCase):
    def render_row(self, brief=False, **fields):
        row = dict(job_id='a' * 32, title='dashboard task', status='running', phase='thinking',
                   started_epoch=1700000000, branch_name='ai-bridge/fixture',
                   reasoning_effort='high', changed_files_count=0, recent_events=[],
                   worktree_path=str(Path(__file__).parent), worker_pid=123)
        row.update(fields)
        if not watch.HAS_SUPERVISOR:
            with mock.patch.object(watch, '_snapshot_rows', return_value=[row]):
                return watch.render(brief=brief)
        with mock.patch.object(watch.jobs, 'load_recent_ids', return_value=[row['job_id']]), \
             mock.patch.object(watch.jobs, 'load', return_value=row), \
             mock.patch.object(watch.jobs, 'reconcile', return_value=row):
            return watch.render(brief=brief)

    def detail_block(self, output):
        block = output.split('\n\n')[1].splitlines()
        self.assertEqual(len(block), 4)
        return block

    def test_stage_command_pause_both_modes(self):
        for brief in (False, True):
            with self.subTest(brief=brief):
                output = self.render_row(brief=brief, stage='testing', stage_progress=30,
                                         command_category='test', pause_requested=True)
                for text in ('[testing 30%]', '[cmd:test]', '[pausing]'):
                    self.assertIn(text, output)
                    if not brief:
                        self.assertIn(text, self.detail_block(output)[2])
                if brief:
                    self.assertEqual(len(output.split('\n\n')[1].splitlines()), 1)

    def test_absent_optional_fields_preserve_four_lines(self):
        block = self.detail_block(self.render_row())
        self.assertIn('  Branch: ', block[2])
        self.assertIn('  Phase: THINKING  Files: 0', block[2])
        self.assertNotIn('[cmd:', block[2])

    def test_stage_without_progress_and_progress_bounds(self):
        for brief in (False, True):
            for progress, expected in ((None, '[testing]'), (0, '[testing 0%]'),
                                       (100, '[testing 100%]'), (-1, '[testing]'),
                                       (101, '[testing]'), (True, '[testing]'),
                                       (30.0, '[testing]'), ('30', '[testing]')):
                with self.subTest(brief=brief, progress=progress):
                    self.assertIn(expected, self.render_row(brief=brief, stage='testing', stage_progress=progress))

    def test_malformed_optional_fields_do_not_reject_row(self):
        for value in (None, '', [], 42, True, '\n\x1b'):
            for brief in (False, True):
                with self.subTest(value=value, brief=brief):
                    output = self.render_row(brief=brief, stage=value, command_category=value,
                                             stage_progress=50, pause_requested='true')
                    self.assertIn('dashboard task', output)
                    self.assertNotIn('[cmd:', output)
                    self.assertNotIn('[pausing]', output)
                    self.assertNotIn('50%', output)

    def test_optional_fields_sanitize_controls_and_bound_length(self):
        for brief in (False, True):
            with self.subTest(brief=brief):
                output = self.render_row(brief=brief, stage='build\n\x1b[31m\tstep',
                                         command_category='test\r\x00run')
                self.assertIn('[build  [31m step]', output)
                self.assertNotIn('[cmd:', output)
                self.assertNotIn('\x1b', output)
                self.assertNotIn('\x00', output)
                if not brief:
                    self.detail_block(output)
                output = self.render_row(brief=brief, stage='x' * 500, command_category='y' * 500)
                self.assertNotIn('x' * 201, output)
                self.assertNotIn('y' * 201, output)

    def test_mode_markers_both_modes(self):
        for brief in (False, True):
            for fields, marker in (({'mode': 'land'}, '[FULL-ACCESS]'),
                                   ({'mode': 'review'}, '[REVIEW]'),
                                   ({'mode': 'ask', 'cwd': str(Path.cwd())}, '[ASK]'),
                                   ({'mode': 'task'}, '[TASK]'),
                                   ({'mode': 'verify'}, '[VERIFY]'),
                                   ({'run_kind': 'verify'}, '[VERIFY]')):
                with self.subTest(brief=brief, fields=fields):
                    output = self.render_row(brief=brief, **fields)
                    self.assertIn(marker + ' dashboard task', output)
                    if not brief:
                        self.detail_block(output)

    def test_ask_without_worktree_fields_exposes_only_public_progress(self):
        for brief in (False, True):
            output = self.render_row(brief=brief, mode='ask', engine='claude', model='model-one',
                                     branch_name=None, changed_files_count=None, cwd=str(Path.cwd()),
                                     worktree_path='', prompt='PRIVATE-in', answer='PRIVATE-out',
                                     recent_events=['PRIVATE-raw', 'thinking'])
            for label in ('[ASK] dashboard task', 'claude', 'RUNNING'):
                self.assertIn(label, output)
            self.assertNotIn('PRIVATE', output)
            if not brief:
                self.assertIn('model-one/high', self.detail_block(output)[2])
                self.assertIn('Events: thinking', output)

    def test_brief_heartbeat_only_for_running_jobs(self):
        for status in ('done', 'failed', 'cancelled'):
            with self.subTest(status=status):
                fields = dict(status=status, stage='finished', command_category='test', pause_requested=True)
                brief = self.render_row(brief=True, **fields)
                self.assertNotIn('[finished]', brief)
                self.assertNotIn('[cmd:', brief)
                self.assertNotIn('[pausing]', brief)
                self.assertIn('[finished]', self.detail_block(self.render_row(**fields))[2])

    def test_heartbeat_ignores_non_string_command_category(self):
        for category in (['git'], {}, 1, True, None):
            with self.subTest(category=category):
                row = dict(command_category=category, stage='testing', stage_progress=30)
                self.assertEqual(watch.heartbeat(row), '  [testing 30%]')

    def test_command_category_exact_allowlist(self):
        allowed = {'test', 'build', 'lint', 'git', 'python', 'node', 'go', 'rust', 'shell', 'other'}
        self.assertEqual(allowed, watch.COMMAND_CATEGORIES)
        for brief in (False, True):
            for category in sorted(allowed):
                with self.subTest(brief=brief, category=category):
                    self.assertIn('[cmd:' + category + ']',
                                  self.render_row(brief=brief, command_category=category))
            for category in ('secret_arg', 'pytest', ' test', 'test ', 'TEST', 'test\n', [], {}, None):
                with self.subTest(brief=brief, category=category):
                    output = self.render_row(brief=brief, command_category=category)
                    self.assertNotIn('[cmd:', output)
                    self.assertNotIn('secret_arg', output)

    def test_detail_terminal_rows_never_show_pausing(self):
        for status in ('done', 'cancelled', 'failed', 'timed_out', 'unsettled'):
            with self.subTest(status=status):
                output = self.render_row(status=status, pause_requested=True)
                self.detail_block(output)
                self.assertNotIn('[pausing]', output)
        for value in (False, 'true', 1, None):
            with self.subTest(pause_requested=value):
                self.assertNotIn('[pausing]', self.render_row(pause_requested=value))

    def test_interactive_legend_prompt_and_notice(self):
        with mock.patch.object(watch.jobs, 'load_recent_ids', return_value=[], create=True), \
             mock.patch.object(watch, '_snapshot_rows', return_value=[]):
            for prompt in ('Rows: 30_', 'Limit unchanged (must be >= 1)'):
                with self.subTest(prompt=prompt):
                    output = watch.render(interactive=True, prompt_text=prompt)
                    for key in ('[b]', '[d]', '[Tab]', '[n]', '[a]', '[q]'):
                        self.assertIn(key, output.splitlines()[1])
                    self.assertEqual(output.splitlines()[2], prompt)
            self.assertIn('Snapshot · ', watch.render(once=True))
            self.assertIn('Refreshes every 1s · Ctrl+C to quit · ', watch.render())

    def test_windows_snapshot_refresh_without_supervisor_or_tty(self):
        now = [0.0]

        def sleep(delay):
            self.assertGreater(delay, 0)
            self.assertLessEqual(delay, 0.1)
            if now[0] >= 1:
                raise KeyboardInterrupt
            now[0] += delay

        with mock.patch.object(watch, 'HAS_SUPERVISOR', False), \
                mock.patch.object(pc, 'IS_WINDOWS', True), \
                mock.patch.object(watch.time, 'monotonic', side_effect=lambda: now[0]), \
                mock.patch.object(watch, '_snapshot_rows', return_value=[]) as snapshots, \
                mock.patch.object(watch.time, 'sleep', side_effect=sleep), \
                mock.patch.object(sys, 'stdout', io.StringIO()) as output:
            watch.main(['--color', 'never'])
            self.assertAlmostEqual(now[0], 1.0)
            self.assertEqual(snapshots.call_count, 2)
            self.assertEqual(output.getvalue().count('No jobs found'), 2)

    def test_windows_import_with_posix_only_supervisor(self):
        original_import = builtins.__import__

        def without_supervisor(name, *args, **kwargs):
            if name == 'jobs':
                raise ModuleNotFoundError('no fcntl', name='fcntl')
            if name in ('termios', 'tty'):
                raise ImportError('non-POSIX fixture')
            return original_import(name, *args, **kwargs)

        with mock.patch.dict(sys.modules), mock.patch.object(pc, 'IS_WINDOWS', True), \
                mock.patch.object(builtins, '__import__', side_effect=without_supervisor):
            sys.modules.pop('wait', None)
            module = runpy.run_path(watch.__file__, run_name='watch_windows')
            self.assertFalse(module['HAS_SUPERVISOR'])
            poller = sys.modules['wait']
            row = dict(job_id='c' * 32, status='running', title='portable', phase='thinking',
                       started_epoch=1700000000, branch_name='ai-bridge/test', reasoning_effort='high',
                       changed_files_count=0, recent_events=[], worker_pid=123, worktree_path=r'C:\Work')
            with mock.patch.object(pc, 'process_identity', return_value=('dead', None)):
                self.assertEqual(poller.classify(row, row['job_id']), 'running')
                ask = dict(row, mode='ask', cwd=r'C:\Work', worktree_path='')
                self.assertEqual(poller.classify(ask, row['job_id']), 'running')
            with windows_snapshot(row):
                self.assertIn('portable', module['render'](once=True))

    def test_import_without_posix_modules(self):
        original_import = builtins.__import__
        def without_posix(name, *args, **kwargs):
            if name in ('termios', 'tty'):
                raise ImportError('non-POSIX fixture')
            return original_import(name, *args, **kwargs)
        with mock.patch.object(builtins, '__import__', side_effect=without_posix):
            module = runpy.run_path(watch.__file__, run_name='watch_portable')
        self.assertIsNone(module['termios'])
        self.assertIsNone(module['tty'])


if __name__ == '__main__':
    unittest.main()
