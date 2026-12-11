"""Stage/verify regression coverage. AsyncStageVerifyTests requires native process inspection.

Sandbox: python3 -m unittest -v test_stage_verify.StageVerifyTests
Host:    python3 -m unittest -v test_stage_verify.py
All subprocess engines below are owned Python fixtures; no model CLI is invoked.
"""
import json
import contextlib
import os
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

import jobs
import runner
import server
import watch
import worktree


class _Fixture(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='ai-bridge-stage-')
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        # Never inherit host credentials, operator passthroughs, or executable overrides.
        env = {'PATH': '/usr/bin:/bin:/usr/sbin:/sbin:/usr/local/bin',
               'HOME': str(self.root), 'TMPDIR': str(self.root), 'AI_BRIDGE_DEPTH': '0',
               'AI_BRIDGE_STATE_DIR': str(self.root / 'state'),
               'AI_BRIDGE_ALLOW_FULL_ACCESS': '1'}
        patch = mock.patch.dict(os.environ, env, clear=True)
        patch.start()
        self.addCleanup(patch.stop)
        for module in (runner, worktree):
            patch = mock.patch.object(module, 'STATE', self.root / 'state')
            patch.start()
            self.addCleanup(patch.stop)
        self.jid = 'a' * 32

    def repo(self):
        repo = self.root / 'repo'
        repo.mkdir()
        def git(*args):
            return subprocess.check_output(['git', '-C', str(repo), *args],
                                           stderr=subprocess.PIPE, env=worktree.safe_git_env()).decode().strip()
        git('init')
        git('checkout', '-b', 'main')
        git('config', 'user.email', 'fixture@localhost')
        git('config', 'user.name', 'Stage Fixture')
        (repo / 'tracked.txt').write_text('base\n')
        (repo / '.gitignore').write_text('local/\n')
        git('add', '.')
        git('commit', '-m', 'base')
        return repo, git

    def receipt(self, **extra):
        data = dict(job_id=self.jid, engine='codex', status='running', phase='thinking',
                    mode='verify', run_kind='verify', full_access=True, worktree_path=str(self.root),
                    repo_path=str(self.root), branch_name='main', changed_files_count=0,
                    model='fixture', reasoning_effort='high', timeout_sec=30,
                    started_epoch=time.time(), recent_events=[], worker_pid=999999,
                    worker_identity='fixture')
        data.update(extra)
        jobs.atomic(jobs.job_path(self.jid), data)
        return data


class StageVerifyTests(_Fixture):
    def setUp(self):
        super().setUp()
        # Catch accidental ps dependencies in this entire sandbox-safe class.
        patch = mock.patch.object(jobs, 'identity', side_effect=AssertionError('ps forbidden in StageVerifyTests'))
        patch.start()
        self.addCleanup(patch.stop)

    def test_progress_paths_and_valid_fields(self):
        self.assertEqual(jobs.progress_path(self.jid).name, self.jid + '.progress.json')
        self.assertEqual(jobs.pause_path(self.jid).name, self.jid + '.pause')
        path = jobs.progress_path(self.jid)
        for progress in (0, 50, 100):
            path.write_text(json.dumps(dict(stage='test:unit_1-a', progress=progress, secret='ignored')))
            self.assertEqual(jobs.read_progress_file(self.jid), dict(stage='test:unit_1-a', stage_progress=progress))
        path.write_text('{"stage":"build"}')
        self.assertEqual(jobs.read_progress_file(self.jid), {'stage': 'build'})

    def test_progress_rejects_invalid_stage_and_progress(self):
        path = jobs.progress_path(self.jid)
        for stage in ('', 'a' * 41, 'UPPER', 'bad\n', '/private/path', 'two words', True, 1, None):
            with self.subTest(stage=stage):
                path.write_text(json.dumps({'stage': stage}))
                self.assertEqual(jobs.read_progress_file(self.jid), {})
        for progress in (True, False, 1.0, '50', -1, 101, None):
            with self.subTest(progress=progress):
                path.write_text(json.dumps(dict(stage='test', progress=progress)))
                self.assertEqual(jobs.read_progress_file(self.jid), {})

    def test_progress_rejects_malformed_and_oversized_receipts(self):
        path = jobs.progress_path(self.jid)
        self.assertEqual(jobs.read_progress_file(self.jid), {})
        for raw in (b'[]', b'null', b'{', b'{}', b'\xff', b'x' * 4097, b'[' * 1500 + b']' * 1500):
            path.write_bytes(raw)
            self.assertEqual(jobs.read_progress_file(self.jid), {})
        raw = b'{"stage":"test"}'
        path.write_bytes(raw + b' ' * (4096 - len(raw)))
        self.assertEqual(jobs.read_progress_file(self.jid), {'stage': 'test'})
        path.write_bytes(raw + b' ' * (4097 - len(raw)))
        self.assertEqual(jobs.read_progress_file(self.jid), {})

    def test_progress_rejects_symlink_fifo_and_directory_without_blocking(self):
        path = jobs.progress_path(self.jid)
        target = self.root / 'target.json'
        target.write_text('{"stage":"secret"}')
        path.symlink_to(target)
        self.assertEqual(jobs.read_progress_file(self.jid), {})
        self.assertEqual(target.read_text(), '{"stage":"secret"}')
        # Use distinct job IDs so no removal is needed to exercise file kinds.
        fifo = jobs.progress_path('b' * 32)
        os.mkfifo(str(fifo))
        started = time.monotonic()
        self.assertEqual(jobs.read_progress_file('b' * 32), {})
        self.assertLess(time.monotonic() - started, .5)
        jobs.progress_path('c' * 32).mkdir()
        self.assertEqual(jobs.read_progress_file('c' * 32), {})

    def test_progress_reader_open_flags_and_bound(self):
        path = jobs.progress_path(self.jid)
        path.write_text('{"stage":"test"}')
        real_open = os.open
        with mock.patch.object(jobs.os, 'open', wraps=real_open) as opened:
            self.assertEqual(jobs.read_progress_file(self.jid), {'stage': 'test'})
        flags = next(call.args[1] for call in opened.call_args_list if call.args[0] == str(path))
        self.assertEqual(flags, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)

    def test_command_categories_all_allowlisted_basenames(self):
        for executable, category in jobs.COMMAND_CATEGORIES.items():
            with self.subTest(executable=executable):
                command = 'TOKEN=private env KEY=value /fixture/bin/' + executable + ' --secret /private/path'
                self.assertEqual(jobs.classify_command_category(command), category)

    def test_command_category_never_inspects_arguments_or_shell_contents(self):
        for command, expected in (
                ('unknown pytest', 'other'), ('python -m pytest', 'python'),
                ('bash -c "git status"', 'shell'), ('env X=y "/bin/make" target', 'build'),
                ('TOKEN=secret', 'other'), ('', 'other'), (None, 'other'),
                ('"unterminated', 'other'), ('$(git status)', 'other'),
                ('./custom-git status', 'other'), ('git; pytest', 'git')):
            self.assertEqual(jobs.classify_command_category(command), expected, command)

    def test_progress_command_start_update_end_and_noncommand_clear(self):
        events, fields = [], {}
        parser = jobs.Progress(lambda *event: events.append(event), lambda **patch: fields.update(patch))
        start = dict(type='item.started', item=dict(type='command_execution', command='TOKEN=SECRET /bin/make /PRIVATE'))
        parser((json.dumps(start) + '\n').encode())
        self.assertEqual(fields['command_category'], 'build')
        epoch = fields['command_started_epoch']
        parser.event(dict(type='item.updated', item=start['item']))
        self.assertEqual(fields['command_started_epoch'], epoch)
        parser.event(dict(type='item.completed', item=start['item']))
        self.assertIsNone(fields['command_category'])
        self.assertIsNone(fields['command_started_epoch'])
        parser.event(start)
        parser.event(dict(type='item.started', item={'type': 'agent_message', 'text': 'SECRET'}))
        self.assertIsNone(fields['command_category'])
        self.assertNotIn('SECRET', repr(events) + repr(fields))
        self.assertNotIn('/PRIVATE', repr(events) + repr(fields))

    def test_live_view_stage_command_elapsed_and_pause(self):
        data = self.receipt(command_category='test', command_started_epoch=time.time() - 2, pause_requested=True)
        jobs.progress_path(self.jid).write_text('{"stage":"native_tests","progress":42}')
        row = jobs.view(data)
        self.assertEqual((row['stage'], row['stage_progress']), ('native_tests', 42))
        self.assertEqual(row['command_category'], 'test')
        self.assertGreaterEqual(row['command_elapsed_sec'], 2)
        self.assertTrue(row['pause_requested'])
        self.assertEqual((row['mode'], row['run_kind'], row['full_access']), ('verify', 'verify', True))
        jobs.sync_stage(self.jid)
        self.assertEqual(jobs.load(self.jid)['stage_progress'], 42)

    def test_live_view_rejects_unallowlisted_command_metadata(self):
        for category, epoch in (('/private/command SECRET', 1), ('test', True), ('test', float('nan'))):
            data = self.receipt()
            data.update(command_category=category, command_started_epoch=epoch)
            row = jobs.view(data)
            self.assertIsNone(row['command_category'])
            self.assertIsNone(row['command_elapsed_sec'])

    def test_worker_environment_and_both_runner_environments(self):
        env = jobs.worker_env('codex', self.jid)
        for key, path in (('AI_BRIDGE_PROGRESS_FILE', jobs.progress_path(self.jid)),
                          ('AI_BRIDGE_PAUSE_FILE', jobs.pause_path(self.jid))):
            self.assertEqual(env[key], str(path))
        with mock.patch.dict(os.environ, env, clear=True):
            for forwarded in (runner.minimal_env(1, engine='codex'), runner.full_access_env_extra()):
                for key in ('AI_BRIDGE_PROGRESS_FILE', 'AI_BRIDGE_PAUSE_FILE'):
                    self.assertEqual(forwarded[key], env[key])
        with mock.patch.dict(os.environ, {'AI_BRIDGE_PROGRESS_FILE': '/wrong', 'AI_BRIDGE_PAUSE_FILE': '/wrong'}):
            self.assertEqual(jobs.worker_env('codex', self.jid)['AI_BRIDGE_PAUSE_FILE'], str(jobs.pause_path(self.jid)))

    def test_finish_persists_final_stage_and_cleans_flags(self):
        self.receipt()
        jobs.progress_path(self.jid).write_text('{"stage":"finished","progress":100}')
        jobs.pause_path(self.jid).touch()
        jobs._finish(self.jid, dict(ok=True, summary='done'), 'done', threading.Event())
        row = jobs.view(jobs.load(self.jid))
        self.assertEqual((row['stage'], row['stage_progress']), ('finished', 100))
        self.assertFalse(jobs.progress_path(self.jid).exists())
        self.assertFalse(jobs.pause_path(self.jid).exists())

    def test_reconcile_cleans_orphaned_flags(self):
        self.receipt()
        jobs.progress_path(self.jid).write_text('{"stage":"test"}')
        jobs.pause_path(self.jid).touch()
        with mock.patch.object(jobs, 'worker_state', return_value='dead'), \
             mock.patch.object(jobs, 'worker_group_state', return_value='dead'), \
             mock.patch.object(jobs, 'cli_group_state', return_value='dead'):
            self.assertEqual(jobs.reconcile(self.jid)['status'], 'failed')
        self.assertFalse(jobs.progress_path(self.jid).exists())
        self.assertFalse(jobs.pause_path(self.jid).exists())

    def test_cancel_schema_validation_and_route(self):
        for engine in runner.ENGINES:
            spec = next(t for t in server.TOOLS if t['name'] == engine + '_task_cancel')
            props = spec['inputSchema']['properties']
            self.assertFalse(props['graceful']['default'])
            self.assertEqual(props['drain_sec']['default'], 30)
            for value in (0, .3, 30, 120):
                server.validate(spec, dict(job_id=self.jid, graceful=True, drain_sec=value))
            for value in (True, False, -1, 121, float('nan'), float('inf'), '30'):
                with self.assertRaises(runner.BridgeError):
                    server.validate(spec, dict(job_id=self.jid, drain_sec=value))
            with mock.patch.object(jobs, 'cancel', return_value={}) as cancel:
                server.execute(engine + '_task_cancel', dict(job_id=self.jid, graceful=True, drain_sec=.3))
                cancel.assert_called_once_with(self.jid, engine, graceful=True, drain_sec=.3)

    def test_cancel_direct_validation_and_terminal_idempotence(self):
        for value in (True, -1, 121, float('nan'), float('inf'), '30'):
            with self.assertRaises(runner.BridgeError):
                jobs.cancel(self.jid, graceful=True, drain_sec=value)
        self.receipt(status='done', phase='done', finished_epoch=time.time())
        row = jobs.cancel(self.jid, 'codex', graceful=True, drain_sec=0)
        self.assertEqual(row['status'], 'done')
        self.assertFalse(jobs.pause_path(self.jid).exists())
        self.assertNotIn('graceful_cancel', jobs.load(self.jid))

    def test_graceful_cancel_rejects_wrong_engine_and_incomplete_ownership(self):
        self.receipt()
        with self.assertRaises(runner.BridgeError):
            jobs.cancel(self.jid, 'claude', graceful=True)
        self.receipt(worker_pid=True)
        with self.assertRaisesRegex(runner.BridgeError, 'manual reconciliation'):
            jobs.cancel(self.jid, 'codex', graceful=True)
        self.assertFalse(jobs.pause_path(self.jid).exists())

    def test_graceful_cancel_drains_without_cancel_requested_or_signal(self):
        self.receipt()
        def finish(*args):
            current = jobs.load(self.jid)
            self.assertTrue(current['pause_requested'])
            self.assertNotIn('cancel_requested', current)
            self.assertEqual(jobs.pause_path(self.jid).stat().st_mode & 0o777, 0o600)
            jobs._finish(self.jid, {'ok': True, 'summary': 'paused safely'}, 'done', threading.Event())
            return jobs.load(self.jid)
        with mock.patch.object(jobs, 'reconcile', side_effect=finish), \
             mock.patch.object(jobs.os, 'kill') as kill:
            row = jobs.cancel(self.jid, 'codex', graceful=True, drain_sec=1)
        self.assertTrue(row['graceful_cancel'])
        self.assertTrue(row['graceful_drained'])
        kill.assert_not_called()
        self.assertFalse(jobs.pause_path(self.jid).exists())

    def test_graceful_cancel_fallback_preserves_hard_cancel(self):
        self.receipt(worker_ready=True)
        with mock.patch.object(jobs, 'reconcile', side_effect=lambda *a: jobs.load(self.jid)), \
             mock.patch.object(jobs, 'worker_state', return_value='alive'), \
             mock.patch.object(jobs, 'status', side_effect=lambda *a: jobs.view(jobs.load(self.jid))), \
             mock.patch.object(jobs.os, 'kill') as kill:
            row = jobs.cancel(self.jid, 'codex', graceful=True, drain_sec=0)
        self.assertTrue(jobs.load(self.jid)['cancel_requested'])
        kill.assert_called_once_with(999999, signal.SIGTERM)
        self.assertTrue(row['graceful_cancel'])
        self.assertFalse(row['graceful_drained'])

    def test_immediate_cancel_never_writes_pause(self):
        self.receipt(worker_ready=True)
        with mock.patch.object(jobs, 'worker_state', return_value='alive'), \
             mock.patch.object(jobs, 'status', return_value={}), mock.patch.object(jobs.os, 'kill'):
            jobs.cancel(self.jid, 'codex')
        self.assertTrue(jobs.load(self.jid)['cancel_requested'])
        self.assertFalse(jobs.pause_path(self.jid).exists())

    def test_graceful_pause_refuses_symlink(self):
        self.receipt()
        target = self.root / 'do-not-touch'
        target.write_text('unchanged')
        jobs.pause_path(self.jid).symlink_to(target)
        with self.assertRaises((OSError, runner.BridgeError)):
            jobs.cancel(self.jid, 'codex', graceful=True, drain_sec=0)
        self.assertEqual(target.read_text(), 'unchanged')
        self.assertNotIn('pause_requested', jobs.load(self.jid))

    def test_verify_schema_and_tool_counts_unchanged(self):
        self.assertEqual(len(server.tools_for('codex')), 12)
        self.assertEqual(len(server.tools_for('all')), 41)
        for engine in runner.FULL_ACCESS_ENGINES:
            spec = next(t for t in server.TOOLS if t['name'] == engine + '_land_full_access')
            self.assertEqual(spec['inputSchema']['required'], ['prompt', 'repo_path'])
            for key in ('candidate_worktrees', 'expected_digests'):
                self.assertEqual(spec['inputSchema']['properties'][key]['minItems'], 0)
            server.validate(spec, dict(prompt='verify', repo_path=str(self.root), run_kind='verify'))
            with mock.patch.object(jobs, 'start_land', return_value={}) as start:
                server.execute(engine + '_land_full_access', dict(prompt='verify', repo_path=str(self.root), run_kind='verify'))
                self.assertEqual(start.call_args.args[2], server.VERIFY_CONTRACT)

    def test_verify_zero_candidates_zero_approvals_and_state(self):
        repo, _ = self.repo()
        captured = {}
        def launch(jid, data, payload, engine):
            captured.update(data=data, payload=payload)
            data.update(worker_pid=999999)
            jobs.atomic(jobs.job_path(jid), data)
        with mock.patch.object(jobs, '_launch_worker', side_effect=launch), \
             mock.patch.object(jobs, '_check_approval') as approval, \
             mock.patch.object(jobs, '_lease_candidates') as leases:
            row = server.execute('codex_land_full_access', dict(prompt='verify fixture', repo_path=str(repo), run_kind='verify'))
        self.assertEqual((row['mode'], row['run_kind'], row['full_access']), ('verify', 'verify', True))
        self.assertEqual(row['candidates'], [])
        approval.assert_not_called()
        leases.assert_not_called()
        data = captured['data']
        self.assertTrue(jobs._has_active_ownership(data))
        self.assertTrue(watch._valid_row(data, row['job_id']))
        self.assertEqual(captured['payload']['mode'], 'verify')
        self.assertIn('VERIFY-ONLY', captured['payload']['prompt'])
        self.assertNotIn('Land exactly', captured['payload']['prompt'])

    def test_verify_rejects_nonempty_candidates_and_landing_still_requires_them(self):
        repo, _ = self.repo()
        with mock.patch.object(jobs, '_launch_worker') as launch:
            for extra in (dict(run_kind='verify', candidate_worktrees=[str(repo)]),
                          dict(run_kind='verify', expected_digests=['sha256:' + '0' * 64]),
                          dict(run_kind='verify', candidate_worktrees=None),
                          dict(run_kind='invalid'), {}, dict(run_kind='landing', candidate_worktrees=[], expected_digests=[])):
                with self.subTest(extra=extra), self.assertRaises(runner.BridgeError):
                    jobs.start_land('codex', dict(prompt='q', repo_path=str(repo), **extra), server.VERIFY_CONTRACT)
            launch.assert_not_called()

    def test_land_and_verify_share_repository_mutex(self):
        repo, _ = self.repo()
        for mode in ('land', 'verify'):
            for status in ('running', 'unsettled'):
                data = self.receipt(mode=mode, status=status, repo_path=str(repo), worktree_path=str(repo))
                with self.subTest(mode=mode, status=status), \
                     mock.patch.object(jobs, '_reconcile_for_dispatch', return_value=data), \
                     mock.patch.object(jobs, '_launch_worker') as launch:
                    for kind in ('landing', 'verify'):
                        with self.assertRaisesRegex(runner.BridgeError, 'already targets'):
                            jobs.start_land('codex', dict(prompt='q', repo_path=str(repo), run_kind=kind), 'contract')
                    launch.assert_not_called()

    def test_review_cwd_blocks_cleanup_for_running_and_unsettled_jobs(self):
        for status in ('running', 'unsettled', 'done', 'failed'):
            data = self.receipt(mode='review', status=status, cwd=str(self.root), worktree_path='')
            with mock.patch.object(jobs, '_reconcile_for_dispatch', return_value=data):
                expected = self.jid if status in jobs.ACTIVE_OR_UNSETTLED else None
                self.assertEqual(jobs.active_job_for_worktree(str(self.root)), expected)
                self.assertIsNone(jobs.active_job_for_worktree(str(self.root / 'different')))

    def test_snapshot_excludes_untracked_and_ignored_artifacts(self):
        repo, _ = self.repo()
        before = jobs.tracked_tree_snapshot(repo)
        (repo / 'untracked.txt').write_text('artifact')
        (repo / 'local').mkdir()
        (repo / 'local' / 'test.log').write_text('ignored artifact')
        self.assertEqual(jobs.tracked_tree_snapshot(repo), before)

    def test_snapshot_detects_working_tree_index_head_branch_and_filemode(self):
        repo, git = self.repo()
        before = jobs.tracked_tree_snapshot(repo)
        (repo / 'tracked.txt').write_text('edited\n')
        unstaged = jobs.tracked_tree_snapshot(repo)
        self.assertNotEqual(unstaged, before)
        git('add', 'tracked.txt')
        staged = jobs.tracked_tree_snapshot(repo)
        self.assertNotEqual(staged, unstaged)
        git('commit', '-m', 'fixture change')
        committed = jobs.tracked_tree_snapshot(repo)
        self.assertNotEqual(committed['head_sha'], before['head_sha'])
        git('checkout', '-b', 'other')
        self.assertNotEqual(jobs.tracked_tree_snapshot(repo), committed)
        git('config', 'core.fileMode', 'false')
        before_mode = jobs.tracked_tree_snapshot(repo)
        (repo / 'tracked.txt').chmod(0o755)
        self.assertNotEqual(jobs.tracked_tree_snapshot(repo), before_mode)

    def test_snapshot_rejects_assume_unchanged_and_skip_worktree(self):
        repo, git = self.repo()
        for flag, clear in (('--assume-unchanged', '--no-assume-unchanged'),
                            ('--skip-worktree', '--no-skip-worktree')):
            git('update-index', flag, 'tracked.txt')
            with self.assertRaises(runner.BridgeError):
                jobs.tracked_tree_snapshot(repo)
            git('update-index', clear, 'tracked.txt')

    def test_snapshot_hashes_stage_flags_and_all_four_diffs(self):
        repo, _ = self.repo()
        real = worktree._git_bytes
        with mock.patch.object(worktree, '_assert_clean_index_flags', wraps=worktree._assert_clean_index_flags) as check, \
             mock.patch.object(worktree, '_git_bytes', wraps=real) as read:
            before = jobs.tracked_tree_snapshot(repo)
        check.assert_called_once_with(repo)
        calls = [call.args[1] for call in read.call_args_list]
        self.assertIn(['ls-files', '--stage', '-z'], calls)
        self.assertIn(['ls-files', '-v', '-z'], calls)
        diffs = [args for args in calls if 'diff' in args]
        self.assertEqual(len(diffs), 4)
        for args in diffs:
            for option in ('core.fileMode=true', '--ignore-submodules=none', '--no-ext-diff', '--no-textconv'):
                self.assertIn(option, args)
        def altered(root, args, **kw):
            data = real(root, args, **kw)
            if args == ['ls-files', '--stage', '-z']:
                # Valid but different index identity must change the snapshot hash on its own.
                return data.replace(b'100644 ', b'100755 ', 1)
            return data
        with mock.patch.object(worktree, '_git_bytes', side_effect=altered):
            self.assertNotEqual(jobs.tracked_tree_snapshot(repo), before)

    def test_snapshot_rejects_unmerged_index(self):
        repo, git = self.repo()
        sha = git('rev-parse', 'HEAD:tracked.txt')
        subprocess.run(['git', '-C', str(repo), 'update-index', '--index-info'],
                       input=('0 ' + '0' * 40 + '\ttracked.txt\n100644 ' + sha + ' 1\ttracked.txt\n').encode(),
                       check=True, env=worktree.safe_git_env())
        with self.assertRaises(runner.BridgeError):
            jobs.tracked_tree_snapshot(repo)

    def test_task_and_review_monitors_sync_stage_without_honoring_pause_as_cancel(self):
        for mode in ('task', 'review'):
            with self.subTest(mode=mode):
                data = self.receipt(mode=mode, pause_requested=True, cwd=str(self.root))
                jobs.progress_path(self.jid).write_text('{"stage":"monitor_test","progress":75}')
                jobs.pause_path(self.jid).touch()
                def run(*args, **kwargs):
                    deadline = time.monotonic() + 3
                    while jobs.load(self.jid).get('stage') != 'monitor_test' and time.monotonic() < deadline:
                        time.sleep(.02)
                    self.assertEqual(jobs.load(self.jid)['stage_progress'], 75)
                    self.assertFalse(kwargs['cancel'].is_set())
                    return dict(ok=True, answer='done', review='done')
                record = dict(worktree_path=str(self.root), repo_path=str(self.root),
                              branch_name='main', base_sha='0' * 40)
                context = dict(timeout_sec=30)
                with mock.patch.object(jobs, 'run_review', side_effect=run), \
                     mock.patch.object(runner, 'run_engine', side_effect=run), \
                     mock.patch.object(runner, '_execute', return_value=({'ok': True}, {})), \
                     mock.patch.object(jobs, 'cli_group_state', return_value='dead'), \
                     mock.patch.object(worktree, 'hold_lease', side_effect=lambda *a: contextlib.ExitStack()), \
                     mock.patch.object(worktree, 'begin_run'), mock.patch.object(worktree, 'end_run'), \
                     mock.patch.object(worktree, 'stats', return_value={}), \
                     mock.patch.object(jobs, 'changed_count', return_value=0), \
                     mock.patch.object(worktree, 'delta_files', return_value={}):
                    jobs.worker(self.jid, dict(mode=mode, context=context, contract='contract', record=record,
                                              prompt='fixture', keep_worktree=True), threading.Event())
                self.assertEqual(jobs.load(self.jid)['status'], 'done')
                self.assertFalse(jobs.pause_path(self.jid).exists())

    def test_verify_monitor_syncs_stage_without_honoring_pause_as_cancel(self):
        def wait_for_monitor(repo, git):
            jobs.progress_path(self.jid).write_text('{"stage":"verify_monitor","progress":60}')
            jobs.pause_path(self.jid).touch()
            jobs.update(self.jid, pause_requested=True)
            deadline = time.monotonic() + 3
            while jobs.load(self.jid).get('stage') != 'verify_monitor' and time.monotonic() < deadline:
                time.sleep(.02)
            self.assertEqual(jobs.load(self.jid)['stage_progress'], 60)
        row = self.run_verify(wait_for_monitor)
        self.assertEqual(row['status'], 'done')
        self.assertTrue(row['pause_requested'])
        self.assertFalse(jobs.pause_path(self.jid).exists())

    def run_verify(self, mutate=None, runner_result=None, post_error=False):
        repo, git = self.repo()
        before = jobs.tracked_tree_snapshot(repo)
        self.receipt(repo_path=str(repo), worktree_path=str(repo), pre_verify_snapshot=before)
        def fake(*args, **kwargs):
            if mutate:
                mutate(repo, git)
            return runner_result or dict(ok=True, answer='verified', exit_code=0)
        real_snapshot = jobs.tracked_tree_snapshot
        with mock.patch.object(runner, 'run_engine', side_effect=fake), \
             mock.patch.object(jobs, 'cli_group_state', return_value='dead'), \
             mock.patch.object(jobs, 'tracked_tree_snapshot', side_effect=
                               runner.BridgeError('index flags') if post_error else real_snapshot):
            jobs.worker(self.jid, dict(mode='verify', repo_path=str(repo), prompt='verify fixture'), threading.Event())
        row = jobs.view(jobs.load(self.jid))
        receipt = json.loads(jobs.job_path(self.jid).with_suffix('.result.json').read_text())
        audit = json.loads(Path(receipt['log_path']).read_text())
        for key in jobs.VERIFY_FIELDS:
            self.assertEqual(row[key], audit[key])
        return row

    def assert_violation(self, row):
        self.assertFalse(row['ok'])
        self.assertEqual(row['status'], 'failed')
        self.assertTrue(row['verify_mutation_detected'])
        self.assertTrue(row['tracked_tree_mutated'])
        self.assertEqual(row['error'], 'verify-only run mutated target HEAD or tracked working tree; violation flagged')

    def test_verify_clean_run_and_audit_receipt(self):
        row = self.run_verify()
        self.assertTrue(row['ok'])
        self.assertEqual(row['status'], 'done')
        self.assertFalse(row['verify_mutation_detected'])
        self.assertFalse(row['head_mutated'])
        self.assertFalse(row['tracked_tree_mutated'])
        self.assertEqual(row['pre_verify_head'], row['post_verify_head'])

    def test_verify_working_tree_mutation_fails_closed(self):
        row = self.run_verify(lambda repo, git: (repo / 'tracked.txt').write_text('changed'))
        self.assert_violation(row)
        self.assertFalse(row['head_mutated'])

    def test_verify_assume_unchanged_plus_edit_is_explicitly_flagged(self):
        def tamper(repo, git):
            git('update-index', '--assume-unchanged', 'tracked.txt')
            (repo / 'tracked.txt').write_text('hidden mutation')
            self.assertEqual(git('diff'), '')  # Prove the naive diff check is bypassed.
        self.assert_violation(self.run_verify(tamper))

    def test_verify_skip_worktree_plus_edit_is_explicitly_flagged(self):
        def tamper(repo, git):
            git('update-index', '--skip-worktree', 'tracked.txt')
            (repo / 'tracked.txt').write_text('hidden mutation')
        self.assert_violation(self.run_verify(tamper))

    def test_verify_post_snapshot_error_always_flags_mutation(self):
        self.assert_violation(self.run_verify(post_error=True))

    def test_verify_head_mutation_and_audit_fails_closed(self):
        row = self.run_verify(lambda repo, git: git('commit', '--allow-empty', '-m', 'forbidden'))
        self.assert_violation(row)
        self.assertTrue(row['head_mutated'])
        self.assertNotEqual(row['pre_verify_head'], row['post_verify_head'])

    def test_verify_untracked_artifacts_do_not_fail(self):
        def artifacts(repo, git):
            (repo / 'local').mkdir()
            (repo / 'local' / 'tests.log').write_text('output')
            (repo / 'untracked.log').write_text('output')
        self.assertTrue(self.run_verify(artifacts)['ok'])

    def test_verify_unsettled_mutation_keeps_unsettled_status(self):
        row = self.run_verify(lambda repo, git: (repo / 'tracked.txt').write_text('changed'),
                              runner_result=dict(ok=False, answer='', unsettled=True))
        self.assertEqual(row['status'], 'unsettled')
        receipt = json.loads(jobs.job_path(self.jid).with_suffix('.result.json').read_text())
        self.assertTrue(receipt['verify_mutation_detected'])
        self.assertFalse(receipt['ok'])


class AsyncStageVerifyTests(_Fixture):
    """Always discovered on Host; no opt-in environment variable or ps-based skip."""
    def launch(self, behavior='pause'):
        repo, _ = self.repo()
        fixture = self.root / 'fixture-cli'
        fixture.write_text('#!' + sys.executable + '\n' + '''
import json, os, signal, sys, time
from pathlib import Path
args = sys.argv[1:]
out = Path(args[args.index('-o') + 1])
behavior = BEHAVIOR
if behavior == 'resist':
    signal.signal(signal.SIGTERM, signal.SIG_IGN)
elif behavior == 'term':
    signal.signal(signal.SIGTERM, lambda *_: (Path('local/term').touch(), sys.exit(0)))
Path('local').mkdir(exist_ok=True)
Path('local/pid').write_text(str(os.getpid()))
Path(os.environ['AI_BRIDGE_PROGRESS_FILE']).write_text(json.dumps({'stage':'native_tests','progress':50}))
print(json.dumps({'type':'item.started','item':{'type':'command_execution','command':'env TOKEN=SECRET pytest /PRIVATE'}}), flush=True)
if behavior == 'mutate':
    Path('tracked.txt').write_text('forbidden mutation')
    out.write_text('verified fixture')
elif behavior == 'pause':
    while not Path(os.environ['AI_BRIDGE_PAUSE_FILE']).exists():
        time.sleep(.02)
    Path('local/observed_pause').touch()
    time.sleep(.25)
    out.write_text('drained fixture')
else:
    while True:
        time.sleep(.05)
'''.replace('BEHAVIOR', repr(behavior)))
        fixture.chmod(0o700)
        os.environ['AI_BRIDGE_CODEX_BIN'] = str(fixture)
        row = server.execute('codex_land_full_access', dict(prompt='fixture only', repo_path=str(repo),
                                                          run_kind='verify', timeout_sec=45))
        self.jid = row['job_id']
        self.addCleanup(self.settle)
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            if (repo / 'local' / 'pid').exists() and (behavior == 'mutate' or jobs.progress_path(self.jid).exists()):
                return repo, int((repo / 'local' / 'pid').read_text())
            time.sleep(.05)
        self.fail('detached fixture did not become ready: ' + repr(jobs.status(self.jid)))

    def settle(self):
        row = jobs.cancel(self.jid, 'codex')
        self.assertIn(row['status'], jobs.TERMINAL, row)

    def test_detached_graceful_drain_live_stage_and_command_privacy(self):
        repo, pid = self.launch()
        deadline = time.monotonic() + 3
        row = jobs.status(self.jid)
        while row['command_category'] is None and time.monotonic() < deadline:
            time.sleep(.05)
            row = jobs.status(self.jid)
        self.assertEqual((row['stage'], row['stage_progress']), ('native_tests', 50))
        self.assertEqual(row['command_category'], 'test')
        self.assertNotIn('SECRET', jobs.job_path(self.jid).read_text())
        self.assertNotIn('/PRIVATE', jobs.job_path(self.jid).read_text())
        row = jobs.cancel(self.jid, 'codex', graceful=True, drain_sec=5)
        self.assertEqual(row['status'], 'done', row)
        self.assertTrue(row['graceful_cancel'])
        self.assertTrue(row['graceful_drained'])
        self.assertFalse(row['verify_mutation_detected'])
        self.assertTrue((repo / 'local' / 'observed_pause').exists())
        self.assertFalse(jobs.pid_alive(pid))
        self.assertFalse(jobs.progress_path(self.jid).exists())
        self.assertFalse(jobs.pause_path(self.jid).exists())

    def test_detached_graceful_fallback_term_cooperative(self):
        repo, pid = self.launch('term')
        row = jobs.cancel(self.jid, 'codex', graceful=True, drain_sec=.3)
        self.assertEqual(row['status'], 'cancelled', row)
        self.assertTrue(row['graceful_cancel'])
        self.assertFalse(row['graceful_drained'])
        self.assertTrue((repo / 'local' / 'term').exists())
        self.assertFalse(jobs.pid_alive(pid))

    def test_detached_graceful_fallback_ignores_sigterm_until_sigkill(self):
        _, pid = self.launch('resist')
        started = time.monotonic()
        row = jobs.cancel(self.jid, 'codex', graceful=True, drain_sec=.3)
        elapsed = time.monotonic() - started
        self.assertGreaterEqual(elapsed, 3.3)
        self.assertLess(elapsed, 12)
        self.assertEqual(row['status'], 'cancelled', row)
        self.assertTrue(row['graceful_cancel'])
        self.assertFalse(row['graceful_drained'])
        self.assertEqual(row['exit_code'], -signal.SIGKILL)
        self.assertFalse(jobs.pid_alive(pid))
        self.assertFalse(jobs.pause_path(self.jid).exists())

    def test_detached_immediate_cancel_retains_semantics(self):
        repo, pid = self.launch()
        row = jobs.cancel(self.jid, 'codex')
        self.assertEqual(row['status'], 'cancelled', row)
        self.assertFalse((repo / 'local' / 'observed_pause').exists())
        self.assertFalse(jobs.pid_alive(pid))

    def test_detached_verify_mutation_is_flagged(self):
        self.launch('mutate')
        row = jobs.status(self.jid, 10, 'codex')
        self.assertEqual(row['status'], 'failed', row)
        self.assertFalse(row['ok'])
        self.assertTrue(row['verify_mutation_detected'])
        self.assertTrue(row['tracked_tree_mutated'])


if __name__ == '__main__':
    unittest.main()
