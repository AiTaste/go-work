"""Portable dashboard tests: all terminal input and job storage are isolated mocks."""
import builtins
from contextlib import ExitStack
import io
import json
import os
from pathlib import Path
import re
import runpy
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

import platform_compat as pc
import watch
from test_wait import link_directory, windows_snapshot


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

    def test_brief_shows_model_and_effort_without_tz_or_job_id_prefix(self):
        with tempfile.TemporaryDirectory(prefix='ai-bridge-watch-layout-') as tmp:
            root = Path(tmp)
            directory = root / 'jobs'
            directory.mkdir()
            long_model = 'openrouter/anthropic/claude-opus-5-5-extended-reasoning-preview'
            rows = [
                dict(job_id='aa11bb22' + '0' * 24, engine='codex', mode='review', title='review-row',
                     status='done', phase='done', started_epoch=1700000150, finished_epoch=1700000213,
                     branch_name='ai-bridge/r', model='gpt-6.3-astra', reasoning_effort='xhigh',
                     changed_files_count=0, recent_events=[]),
                dict(job_id='cc33dd44' + '0' * 24, engine='claude', mode='task', title='task-row',
                     status='done', phase='done', started_epoch=1700000100, finished_epoch=1700000130,
                     branch_name='ai-bridge/t', model=None, reasoning_effort='high',
                     changed_files_count=2, recent_events=[]),
                dict(job_id='ee55ff66' + '0' * 24, engine='opencode', mode='ask', title='ask-row',
                     status='done', phase='done', started_epoch=1700000050, finished_epoch=1700000060,
                     model='provider/model', reasoning_effort='', recent_events=[]),
                dict(job_id='11223344' + '0' * 24, engine='opencode', mode='task', title='long-model-row',
                     status='done', phase='done', started_epoch=1700000000, finished_epoch=1700000025,
                     branch_name='ai-bridge/l', model=long_model, reasoning_effort='xhigh',
                     changed_files_count=1, recent_events=[]),
            ]
            for row in rows:
                (directory / (row['job_id'] + '.json')).write_text(json.dumps(row))

            brief_out = self.snapshot(root, brief=True, limit=None, color=False)
            data_lines = [ln for ln in brief_out.splitlines()[3:] if ln.strip()]
            self.assertEqual(len(data_lines), 4)
            for line in data_lines:
                self.assertRegex(line, r'^\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}  DONE')
                self.assertNotRegex(line, r'[+-]\d{4}\b')
            for prefix in ('aa11bb22', 'cc33dd44', 'ee55ff66', '11223344'):
                self.assertNotIn(prefix, brief_out)
            self.assertIn('codex     gpt-6.3-astra/xhigh                   [REVIEW] review-row', data_lines[0])
            self.assertIn('claude    cli-default/high                      [TASK] task-row', data_lines[1])
            self.assertIn('opencode  provider/model                        [ASK] ask-row', data_lines[2])
            self.assertIn('opencode  openrouter/anthropic/claude.../xhigh  [TASK] long-model-row', data_lines[3])
            subject_cols = {line.index('[') for line in data_lines}
            self.assertEqual(len(subject_cols), 1, data_lines)

            color_out = self.snapshot(root, brief=True, limit=None, color=True)
            self.assertIn('\033[35mgpt-6.3-astra/xhigh\033[0m', color_out)
            self.assertIn('\033[35mopenrouter/anthropic/claude.../xhigh\033[0m', color_out)

            detail_out = self.snapshot(root, brief=False, limit=None, color=False)
            self.assertNotRegex(detail_out, r'[+-]\d{4}\b')
            self.assertIn('aa11bb22' + '0' * 24, detail_out)
            self.assertIn('Model: gpt-6.3-astra/xhigh', detail_out)
            self.assertIn('Model: cli-default/high', detail_out)
            self.assertIn('Model: provider/model  Phase:', detail_out)
            self.assertIn(f'Model: {long_model}/xhigh', detail_out)


class TTYOutput(io.StringIO):
    def isatty(self):
        return True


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


class PosixTerminalTests(LiveTests):
    def test_key_batch_draws_only_the_final_view(self):
        self.read.side_effect = [b'd\tna', b'12\r', b'q']
        self.run_main()
        self.assertEqual(self.render.call_count, 3)
        initial, prompt, final = [call.kwargs for call in self.render.call_args_list]
        self.assertTrue(initial['brief'])
        self.assertTrue(prompt['brief'])
        self.assertIn('Rows:', prompt['prompt_text'])
        self.assertTrue(final['brief'])
        self.assertEqual(final['limit'], 12)
        self.assert_restored()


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

    def test_view_change_aborts_stale_draw_before_printing(self):
        self.events = [[self.key('d')], [self.key('q')]]
        draw_times = []

        def render(**kwargs):
            draw_times.append((kwargs['brief'], self.now))
            if kwargs['brief']:
                self.now += 0.06
                kwargs['check_stop']()
                self.fail('continued stale brief draw after view change')
            return 'detail frame'

        self.render.side_effect = render
        self.run_main()
        self.assertEqual(draw_times, [(True, 0.0), (False, 0.06)])
        self.assertEqual(self.output.getvalue(), '\033[2J\033[Hdetail frame\n')
        self.assert_console_restored()

    def test_full_non_key_batch_drains_key_without_another_tick(self):
        self.events = [[self.key(event=2) for _ in range(32)], [self.key('d')], [self.key('q')]]
        draw_times = []

        def render(**kwargs):
            draw_times.append((kwargs['brief'], self.now))
            return 'brief frame' if kwargs['brief'] else 'detail frame'

        self.render.side_effect = render
        self.run_main()
        self.assertEqual(draw_times, [(True, 0.0), (False, 0.05)])
        self.assertEqual(self.api.PeekConsoleInputW.call_count, 3)
        self.assertEqual(self.api.ReadConsoleInputW.call_count, 3)
        self.assert_console_restored()

    def test_event_drain_is_bounded_and_preserves_poll_interval(self):
        self.events = [[self.key(event=2) for _ in range(32)] for _ in range(17)]
        self.events += [[self.key('q')]]
        poll_times = []

        def peek(*args):
            poll_times.append(self.now)
            return self.peek(*args)

        self.api.PeekConsoleInputW.side_effect = peek
        self.run_main()
        self.assertEqual(poll_times, [0.05] * 16 + [0.1] * 2)
        self.assert_console_restored()


@unittest.skipUnless(watch.HAS_SUPERVISOR, 'requires job reconciliation')
class LiveReconcileTests(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.root = Path(stack.enter_context(tempfile.TemporaryDirectory(prefix='watch-live-')))
        self.directory = stack.enter_context(mock.patch.object(watch.jobs, 'directory', return_value=self.root))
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

    def test_terminal_batch_skips_real_reconciliation_but_active_row_reconciles(self):
        ids = []
        for i in range(24):
            jid = '%032x' % i
            ids.append(jid)
            status = 'done' if i % 2 == 0 else 'failed'
            row = dict(self.row, job_id=jid, status=status, phase=status,
                       title='terminal fixture %d' % i, finished_epoch=1700000060)
            (self.root / (jid + '.json')).write_text(json.dumps(row))
        index = self.root / 'recent.json'
        index.write_text(json.dumps(ids))
        with mock.patch.object(watch.jobs, '_reconcile_locked',
                               wraps=watch.jobs._reconcile_locked) as reconciled, \
                mock.patch.object(watch.jobs, 'worker_state', return_value='alive') as probe:
            self.directory.reset_mock()
            frame = watch.render(interactive=True, brief=True, limit=len(ids))
            self.assertEqual(frame.count('terminal fixture '), len(ids))
            self.directory.assert_called_once_with()
            reconciled.assert_not_called()
            probe.assert_not_called()

            index.write_text(json.dumps(ids + [self.jid]))
            frame = watch.render(interactive=True, brief=True, limit=len(ids) + 1)
            reconciled.assert_called_once_with(self.jid)
            probe.assert_called_once_with(self.row)
            self.assertEqual(frame.count('terminal fixture '), len(ids))
            self.assertIn('RUNNING', frame)
            self.assertIn('active fixture', frame)
            self.assertNotIn('[stale]', frame)

    def test_live_storage_initialization_error_propagates(self):
        self.directory.side_effect = watch.BridgeError('storage initialization failed')
        with self.assertRaisesRegex(watch.BridgeError, 'storage initialization failed'):
            watch.render(interactive=True)

    def test_recent_ids_are_deduplicated_before_index_limit(self):
        other = 'b' * 32
        for jid, title in ((self.jid, 'first fixture'), (other, 'second fixture')):
            row = dict(self.row, job_id=jid, status='done', title=title)
            (self.root / (jid + '.json')).write_text(json.dumps(row))
        (self.root / 'recent.json').write_text(json.dumps(
            [self.jid] * watch.jobs.RECENT_INDEX_LIMIT + [other]))
        frame = watch.render(interactive=True, brief=True, limit=2)
        self.assertEqual(frame.count('first fixture'), 1)
        self.assertEqual(frame.count('second fixture'), 1)

    def test_batch_read_reconciles_only_active_rows(self):
        ids = [self.jid]
        for i, status in enumerate(('done', 'failed'), 1):
            jid = '%032x' % i
            ids.append(jid)
            row = dict(self.row, job_id=jid, status=status, title=status + ' fixture',
                       landing_lock_release_pending=True, approval_release_pending=True)
            (self.root / (jid + '.json')).write_text(json.dumps(row))
        (self.root / 'recent.json').write_text(json.dumps(ids + [None, '../escape', 12]))
        unindexed = dict(self.row, job_id='b' * 32, status='done', title='unindexed fixture')
        (self.root / (unindexed['job_id'] + '.json')).write_text(json.dumps(unindexed))
        for once in (False, True):
            with self.subTest(once=once), \
                    mock.patch.object(watch.jobs, 'load', side_effect=AssertionError('per-row load')) as load, \
                    mock.patch.object(watch.jobs, 'load_recent_ids', side_effect=AssertionError('index helper')), \
                    mock.patch.object(watch.jobs, 'try_reconcile', return_value=self.row) as live, \
                    mock.patch.object(watch.jobs, 'reconcile', return_value=self.row) as reconcile, \
                    mock.patch.object(pc, 'open_pinned_dir', wraps=pc.open_pinned_dir) as pinned:
                self.directory.reset_mock()
                frame = watch.render(interactive=True, once=once, brief=not once, limit=20)
                self.directory.assert_called_once_with()
                pinned.assert_called_once_with(self.root)
                load.assert_not_called()
                if once:
                    reconcile.assert_called_once_with(self.jid, _rollback=False)
                    live.assert_not_called()
                else:
                    live.assert_called_once_with(self.jid)
                    reconcile.assert_not_called()
                for text in ('active fixture', 'done fixture', 'failed fixture',
                             '[landing lock recovery pending]', '[approval recovery pending]'):
                    self.assertIn(text, frame)
                self.assertNotIn('unindexed fixture', frame)

    def test_batch_scan_falls_back_safely_when_index_is_unavailable(self):
        for kind in ('missing', 'corrupt', 'non-list', 'link', 'all', 'large-limit'):
            with self.subTest(kind=kind):
                directory = self.root / kind
                directory.mkdir()
                row = dict(self.row, status='done', title='safe fixture')
                (directory / (self.jid + '.json')).write_text(json.dumps(row))
                (directory / ('b' * 32 + '.json')).write_text('{')
                (directory / ('c' * 32 + '.json')).write_text(json.dumps(dict(row, job_id=self.jid)))
                outside = self.root / (kind + '-outside')
                outside.write_text(json.dumps(dict(row, job_id='d' * 32, title='unsafe fixture')))
                unsafe = directory / ('d' * 32 + '.json')
                if pc.IS_WINDOWS:
                    target = self.root / (kind + '-target')
                    target.mkdir()
                    link_directory(unsafe, target)
                else:
                    unsafe.symlink_to(outside)
                index = directory / 'recent.json'
                if kind == 'corrupt':
                    index.write_text('{')
                elif kind == 'non-list':
                    index.write_text('{}')
                elif kind == 'link':
                    if pc.IS_WINDOWS:
                        link_directory(index, target)
                    else:
                        outside_index = self.root / (kind + '-index')
                        outside_index.write_text('[]')
                        index.symlink_to(outside_index)
                elif kind in ('all', 'large-limit'):
                    index.write_text('[]')
                limit = 20
                if kind == 'all':
                    limit = None
                elif kind == 'large-limit':
                    limit = watch.jobs.RECENT_INDEX_LIMIT + 1
                self.directory.return_value = directory
                self.directory.reset_mock()
                with mock.patch.object(pc, 'open_pinned_dir', wraps=pc.open_pinned_dir) as pinned, \
                        mock.patch.object(watch.jobs, 'load', side_effect=AssertionError('per-row load')):
                    frame = watch.render(interactive=True, limit=limit)
                self.directory.assert_called_once_with()
                pinned.assert_called_once_with(directory)
                self.assertEqual(frame.count('safe fixture'), 1)
                self.assertNotIn('unsafe fixture', frame)

    def test_once_leaves_recovery_to_cancel(self):
        data = dict(self.row, status='failed', mode='land', landing_lock_release_pending=True)
        self.receipt.write_text(json.dumps(data))
        with mock.patch.object(watch.jobs, '_finish_reconcile_rollback', side_effect=AssertionError), \
                mock.patch.object(pc, 'release_landing_lock', side_effect=AssertionError):
            self.assertIn('landing lock recovery pending', watch.render(once=True))
            data.update(landing_lock_tampered=True, landing_lock_state='held', landing_lock_release_pending=False)
            self.receipt.write_text(json.dumps(data))
            self.assertIn('landing lock tampered', watch.render(once=True))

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


if __name__ == '__main__':
    unittest.main()
