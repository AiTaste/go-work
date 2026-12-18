"""Detached read fixtures. No real engine, host process probes, or user state."""
import contextlib
import json
import os
from pathlib import Path
import subprocess
import tempfile
import threading
import time
import unittest
from unittest import mock

import jobs
import platform_compat as pc
import runner
import worktree


class ReadJobs(unittest.TestCase):
    def setUp(self):
        stack = contextlib.ExitStack()
        self.addCleanup(stack.close)
        self.root = Path(stack.enter_context(tempfile.TemporaryDirectory())).resolve()
        self.cwd = self.root / 'plain'
        self.cwd.mkdir()
        state = self.root / 'state'
        env = {key: os.environ[key] for key in ('PATH', 'SYSTEMROOT', 'WINDIR', 'TEMP', 'TMP', 'TMPDIR',
                                                'COMSPEC', 'PATHEXT') if key in os.environ}
        env.update(HOME=str(self.root), USERPROFILE=str(self.root))
        env.update(AI_BRIDGE_STATE_DIR=str(state), AI_BRIDGE_DEPTH='0')
        stack.enter_context(mock.patch.dict(os.environ, env, clear=True))
        for module in (runner, worktree):
            stack.enter_context(mock.patch.object(module, 'STATE', state))
        self.real_launch = jobs._launch_worker
        self.launch = stack.enter_context(mock.patch.object(jobs, '_launch_worker', side_effect=self.capture))
        self.worker_state = stack.enter_context(mock.patch.object(jobs, 'worker_state', return_value='alive'))
        self.cli = stack.enter_context(mock.patch.object(jobs, 'cli_group_state', return_value='dead'))
        stack.enter_context(mock.patch.object(jobs, 'worker_group_state', return_value='dead'))
        stack.enter_context(mock.patch.object(jobs, 'pid_alive', return_value=True))
        self.run = stack.enter_context(mock.patch.object(runner, 'run_engine'))
        self.real_digest = worktree.candidate_digest
        self.digest = stack.enter_context(mock.patch.object(worktree, 'candidate_digest', return_value={
            'candidate_digest': 'sha256:' + '1' * 64, 'content_digest': 'sha256:' + '2' * 64}))
        self.payloads = {}

    def capture(self, jid, data, payload, engine):
        jobs.atomic(jobs.job_path(jid), dict(data, worker_pid=12345, worker_identity='fixture'))
        jobs.record_recent(jid)
        self.payloads[jid] = payload

    def ask(self, **fields):
        args = dict(cwd=str(self.cwd), prompt='private-question')
        args.update(fields)
        return jobs.start_ask('codex', args, 'read only')

    def finish(self, jid):
        jobs.worker(jid, self.payloads[jid], threading.Event())
        return jobs.view(jobs.load(jid))

    def workspace(self, path):
        with mock.patch.object(worktree, 'repository', return_value=str(path)), \
                mock.patch.object(jobs, '_exact_bare_branch', return_value='main'), \
                mock.patch.object(jobs, '_landing_lock_status', return_value=(False, False)):
            return jobs.workspace_status(dict(repo_path=str(path)))

    def test_non_git_lifecycle_private_progress_and_public_identity(self):
        start = self.ask(reasoning_effort='medium')
        jid = start['job_id']
        self.assertIn('codex_status(wait_sec=0)', start['wait_hint'])
        self.assertIn('codex_cancel', start['wait_hint'])
        self.assertNotIn('_task_', start['wait_hint'])
        self.assertEqual(jobs.load(jid)['title'], 'codex-ask-' + jid[:8])
        self.assertEqual(start['timeout_sec'], 300)
        live = jobs.status(jid, engine='codex')
        self.assertNotIn('answer', live)
        observed = []
        def run(engine, prompt, cwd, timeout, **kw):
            kw['progress'](b'{"type":"item.started","item":{"type":"command_execution",'
                           b'"command":"pytest private-arg"}}\n{"type":"turn.failed","error":"private-raw"}\n')
            observed.append((engine, prompt, cwd, timeout, kw['write'], jobs.load(jid)))
            return dict(ok=True, answer='private-response', stdout='private-out', review='GO',
                        candidate_digest='untrusted')
        self.run.side_effect = run
        done = self.finish(jid)
        self.digest.assert_not_called()
        engine, prompt, cwd, timeout, write, row = observed[0]
        self.assertEqual((engine, prompt, cwd, write), ('codex', 'read only\nprivate-question', str(self.cwd), False))
        self.assertTrue(0 < timeout <= 300)
        self.assertTrue(row['launch_pending'])
        self.assertEqual(done['status'], 'done')
        for item in (start, live, done):
            self.assertNotIn('title', item)
            for key in ('engine', 'mode', 'job_id', 'model', 'reasoning_effort', 'timeout_sec', 'cwd'):
                self.assertEqual(item[key], start[key])
            for key in ('candidate_digest', 'summary', 'review', 'worktree_path', 'branch_name', 'changed_files_count'):
                self.assertNotIn(key, item)
        self.assertEqual(done['answer'], 'private-response')
        self.assertFalse(done['answer_truncated'])
        self.assertEqual(done['answer_full_chars'], len(done['answer']))
        for value in (row, start, live, jobs.load(jid), jobs.load_recent_ids()):
            self.assertNotIn('private-', repr(value))
        self.assertNotIn('private-out', repr(done))

    @unittest.skipIf(pc.IS_WINDOWS, 'POSIX launch publication check')
    def test_private_detached_handoff_requires_published_identity(self):
        # Execute the real supervisor entry point with the engine replaced before
        # loading jobs.py. Nothing is resolved via the host engine configuration.
        bootstrap = """
import runpy, sys
from pathlib import Path
sys.argv.pop(0)
sys.path.insert(0, str(Path(sys.argv[0]).parent))
import runner
def fixture(engine, prompt, cwd, timeout, **kw):
    assert prompt == 'read only\\nprivate-question' and not kw['write']
    return dict(ok=True, answer='private-detached-answer')
runner.run_engine = fixture
runpy.run_path(sys.argv[0], run_name='__main__')
"""
        launched = []
        popen = subprocess.Popen
        def spawn(argv, **kwargs):
            self.assertNotIn('private-question', repr(argv))
            self.assertNotIn('private-question', repr(kwargs['env']))
            self.assertTrue(kwargs['start_new_session'])
            proc = popen([argv[0], '-B', '-c', bootstrap, *argv[1:]], **kwargs)
            launched.append((proc, argv[-2]))
            return proc
        self.launch.side_effect = self.real_launch
        def wait_for_rejection(proc):
            # No signal: the real supervisor must refuse the unverified handoff itself.
            row = jobs.load(launched[-1][1])
            self.assertEqual((row['status'], row['worker_pid']), ('unsettled', proc.pid))
            self.assertFalse(row.get('worker_identity'))
            self.assertNotEqual(proc.wait(timeout=10), 0)

        with mock.patch.object(jobs.subprocess, 'Popen', side_effect=spawn), \
                mock.patch.object(jobs, 'identity', return_value='fixture'):
            jid = self.ask()['job_id']
            self.assertEqual(launched[0][0].wait(timeout=10), 0)
            self.assertEqual(jobs.status(jid, engine='codex')['answer'], 'private-detached-answer')
            self.assertNotIn('private-', repr(jobs.load(jid)))
        self.worker_state.return_value = 'dead'
        with mock.patch.object(jobs.subprocess, 'Popen', side_effect=spawn), \
                mock.patch.object(subprocess, 'run', side_effect=subprocess.TimeoutExpired('ps', 2)) as probe, \
                mock.patch.object(runner, 'stop_group', side_effect=wait_for_rejection) as stop, \
                mock.patch.object(jobs, '_pgroup_live_pids', return_value=[]):
            with self.assertRaisesRegex(runner.BridgeError, 'background read launch failed'):
                self.ask()
        child, rejected = launched[1]
        probe.assert_called_once()
        stop.assert_called_once_with(child)
        row = jobs.load(rejected)
        self.assertEqual((row['status'], row['phase'], row['worker_pid']), ('failed', 'failed', child.pid))
        self.assertTrue(jobs._job_meta_valid(row))
        self.assertFalse(jobs.job_path(rejected).with_suffix('.result.json').exists())
        self.assertNotIn('worker_ready', row)
        self.assertNotIn('cli_pid', row)
        self.assertNotIn('answer', jobs.status(rejected, engine='codex'))

    def test_task_land_and_verify_publish_common_fields(self):
        repo = str(self.cwd)
        record = dict(repo_path=repo, worktree_path=str(self.root / 'tree'),
                      branch_name='ai-bridge/test', base_sha='a' * 40)
        with mock.patch.object(worktree, 'create', return_value=record):
            task = jobs.start('codex', dict(repo_path=repo, prompt='private-task'), '')
        self.assertEqual(task['mode'], 'task')
        jobs.update(task['job_id'], status='failed')
        for kind, mode in (('landing', 'land'), ('verify', 'verify')):
            with mock.patch.object(runner, 'require_full_access'), \
                    mock.patch.object(worktree, 'repository', return_value=repo), \
                    mock.patch.object(worktree, 'git', return_value=record['base_sha']), \
                    mock.patch.object(jobs, '_exact_bare_branch', return_value='main'), \
                    mock.patch.object(jobs, '_lease_candidates', return_value=[]), \
                    mock.patch.object(jobs, '_verify_land_candidates', return_value=[]), \
                    mock.patch.object(jobs, 'tracked_tree_snapshot', return_value={}):
                start = jobs.start_land('codex', dict(repo_path=repo, run_kind=kind, prompt='private-host'), '')
            self.assertEqual(start['mode'], mode)
            jobs.update(start['job_id'], status='failed')
            for launched in (task, start):
                row = jobs.status(launched['job_id'], engine='codex')
                self.assertNotIn('title', launched)
                self.assertNotIn('title', row)
                for key in ('job_id', 'mode', 'engine', 'model', 'reasoning_effort', 'timeout_sec'):
                    self.assertEqual(row[key], launched[key])
                self.assertNotIn('private-', repr(row))
                self.assertIn('codex_status', launched['wait_hint'])

    def test_full_access_start_log_failure_keeps_launched_receipt(self):
        repo = str(self.cwd)
        for kind, mode in (('landing', 'land'), ('verify', 'verify')):
            with self.subTest(kind=kind), mock.patch.dict(os.environ, {runner.FULL_ACCESS_ENV: '1'}), \
                    mock.patch.object(worktree, 'repository', return_value=repo), \
                    mock.patch.object(worktree, 'git', return_value='a' * 40), \
                    mock.patch.object(jobs, '_exact_bare_branch', return_value='main'), \
                    mock.patch.object(jobs, '_lease_candidates', return_value=[]), \
                    mock.patch.object(jobs, '_verify_land_candidates', return_value=[]), \
                    mock.patch.object(jobs, 'tracked_tree_snapshot', return_value={}), \
                    mock.patch.object(runner, 'metadata', side_effect=OSError('private-log-path')) as log:
                start = jobs.start_land('codex', dict(repo_path=repo, run_kind=kind, prompt='private-host'), '')
                jid = start['job_id']
                log.assert_called_once_with('full-access-' + mode + '-start', mock.ANY)
                self.assertEqual(log.call_args.args[1]['job_id'], jid)
                self.assertEqual(self.payloads[jid]['mode'], mode)
                self.assertTrue(start['ok'])
                self.assertEqual(jobs.status(jid, engine='codex')['status'], 'running')
                self.assertIn('codex_status', start['wait_hint'])
                self.assertEqual(start['warning'], 'NO SANDBOX: this job can run arbitrary commands with your user privileges')
                self.assertIn('start', start['log_warning'])
                self.assertNotIn('private-', repr(start))
                jobs.update(jid, status='failed')

    def test_mismatched_worker_and_result_identity_fail_closed(self):
        jid = self.ask()['job_id']
        self.payloads[jid]['context']['engine'] = 'claude'
        self.assertEqual(self.finish(jid)['status'], 'failed')
        self.run.assert_not_called()
        row = dict(jobs.load(jid), status='done', phase='done')
        jobs.atomic(jobs.job_path(jid).with_suffix('.result.json'),
                    dict(ok=True, engine='claude', terminal_status='done', answer='wrong-answer'))
        bad = jobs.view(row)
        self.assertTrue(bad['result_unverified'])
        self.assertEqual(bad['engine'], 'codex')
        self.assertNotIn('answer', bad)

    def test_policy_and_timeout_before_launch(self):
        for engine, flag in [('opencode', 'AI_BRIDGE_ALLOW_OPENCODE_APP_POLICY'),
                             ('deepseek', 'AI_BRIDGE_DEEPSEEK_READONLY_PROFILE')]:
            for fn in (jobs.start_ask, jobs.start_review):
                with self.assertRaisesRegex(runner.BridgeError, flag):
                    fn(engine, dict(cwd=str(self.cwd), prompt='x') if fn == jobs.start_ask
                       else dict(cwd=str(self.cwd)), '')
        for timeout in (True, 0, 901, float('nan')):
            with self.assertRaises(runner.BridgeError):
                self.ask(timeout_sec=timeout)
        with self.assertRaises(runner.BridgeError):
            jobs.start_review('codex', dict(cwd=str(self.cwd), timeout_sec=1801), '')
        win = mock.Mock(wraps=pc, IS_WINDOWS=True)
        with mock.patch.object(jobs, 'pc', win), mock.patch.object(runner, 'pc', win), \
                mock.patch.dict(os.environ, dict(AI_BRIDGE_DEEPSEEK_READONLY_PROFILE='ro',
                                                 AI_BRIDGE_DEEPSEEK_WRITE_PROFILE='rw')), \
                mock.patch.object(worktree, 'create') as create:
            for text in ('x' * 29999, '\U0001f310' * 14999, '"' * 14999):
                with self.assertRaisesRegex(runner.BridgeError, 'Windows'):
                    jobs.start_ask('deepseek', dict(cwd=str(self.cwd), prompt=text), 'contract')
            for text in ('x' * 29980, '\U0001f310' * 14990, '"' * 14990):
                with self.assertRaisesRegex(runner.BridgeError, 'Windows'):
                    jobs.start('deepseek', dict(repo_path=str(self.root), worktree_root=str(self.cwd),
                                                prompt=text), '')
            create.assert_not_called()
        self.launch.assert_not_called()
        self.digest.assert_not_called()
        self.assertEqual(self.ask(timeout_sec=900)['timeout_sec'], 900)
        with mock.patch.dict(os.environ, {'AI_BRIDGE_MAX_CONCURRENT_JOBS': '1'}):
            with self.assertRaisesRegex(runner.BridgeError, 'concurrent'):
                self.ask()

    def test_windows_deepseek_review_scope_exceeds_limit_before_launch(self):
        with mock.patch.object(runner, 'pc', mock.Mock(wraps=pc, IS_WINDOWS=True)), \
                mock.patch.dict(os.environ, AI_BRIDGE_DEEPSEEK_READONLY_PROFILE='ro'):
            for text in ('\U0001f310' * 14990, '"' * 14990):
                with self.assertRaisesRegex(runner.BridgeError, 'Windows'):
                    jobs.start_review('deepseek', dict(cwd=str(self.cwd), instructions=text), '')
        self.assertEqual(self.digest.call_count, 2)
        self.launch.assert_not_called()

    def test_multiple_readers_and_blank_review_or_ask(self):
        ask = self.ask()
        review = jobs.start_review('codex', dict(cwd=str(self.cwd), instructions='private-review'), '')
        self.assertEqual(review['timeout_sec'], 1200)
        self.assertEqual(jobs.running_count(), 2)
        for start in (ask, review):
            self.run.return_value = dict(ok=True, answer=' \t\n')
            done = self.finish(start['job_id'])
            self.assertEqual(done['status'], 'failed')
            self.assertFalse(done['ok'])
            self.assertNotIn('result_unverified', done)
            self.assertIn('no final text', done['error'])
        self.assertEqual(jobs.running_count(), 0)

    def test_receipt_head_tail_character_and_serialized_byte_limits(self):
        for length in (65536, 65537, 100000):
            raw = 'HEAD' + '问' * (length - 8) + 'TAIL'
            result = jobs.compact_result(dict(ok=True, answer=raw))
            self.assertEqual(result['answer_full_chars'], length)
            self.assertEqual(result['answer_truncated'], length > 65536)
            self.assertLessEqual(len(result['answer']), 65536)
            self.assertEqual(result, jobs.compact_result(result))
            with mock.patch.object(jobs, 'MAX_RESULT_BYTES', 4096):
                capped = jobs.compact_result(result)
                self.assertLessEqual(len(json.dumps(capped, ensure_ascii=False).encode()), 4096)
                self.assertTrue(capped['answer'].startswith('HEAD'))
                self.assertTrue(capped['answer'].endswith('TAIL'))
                self.assertTrue(capped['answer_truncated'])
                self.assertEqual(capped['answer_full_chars'], length)

    def test_expiration_cancel_and_engine_ownership(self):
        jid = self.ask()['job_id']
        for fn in (jobs.cancel, jobs.status):
            with self.assertRaisesRegex(runner.BridgeError, 'ownership'):
                fn(jid, engine='claude')
        jobs.update(jid, started_epoch=time.time() - 400)
        done = self.finish(jid)
        self.assertEqual(done['status'], 'timed_out')
        self.assertTrue(done['timed_out'])
        self.assertEqual(done['error_kind'], 'timeout')
        jid = self.ask()['job_id']
        with mock.patch.object(jobs, 'status', return_value={}), \
                mock.patch.object(jobs, '_cancel_windows_worker', return_value={}), \
                mock.patch.object(jobs.os, 'kill') as signal:
            jobs.cancel(jid, engine='codex')
            signal.assert_not_called()
        self.assertTrue(jobs.load(jid)['cancel_requested'])
        self.assertEqual(self.finish(jid)['status'], 'cancelled')
        self.run.assert_not_called()

    def test_failure_and_late_cancel_clear_answers(self):
        for status in ('failed', 'timed_out', 'cancelled', 'unsettled'):
            jid = self.ask()['job_id']
            def run(*args, **kw):
                if status == 'cancelled':
                    jobs.update(jid, cancel_requested=True)
                return dict(ok=status == 'cancelled', timed_out=status == 'timed_out',
                            unsettled=status == 'unsettled', answer='private-partial')
            self.run.side_effect = run
            done = self.finish(jid)
            self.assertEqual(done['status'], status)
            self.assertFalse(done['ok'])
            self.assertNotIn('private-partial', repr(done))
            self.assertNotIn('private-partial', jobs.job_path(jid).with_suffix('.result.json').read_text())

    def test_reconciled_crash_hides_torn_success_never_releases_manifest(self):
        jid = self.ask()['job_id']
        jobs.atomic(jobs.job_path(jid).with_suffix('.result.json'),
                    dict(ok=True, answer='private-response', terminal_status='done'))
        self.worker_state.return_value = 'dead'
        with mock.patch.object(worktree, 'end_run') as end:
            result = jobs.status(jid, engine='codex')
            self.assertEqual(result['status'], 'failed')
            self.assertTrue(result['result_unverified'])
            self.assertNotIn('answer', result)
            end.assert_not_called()

    def test_root_ask_rejected_before_dispatch_leaves_workspace_idle(self):
        root = self.cwd.anchor
        with self.assertRaisesRegex(runner.BridgeError, 'filesystem root'):
            self.ask(cwd=root)
        self.launch.assert_not_called()
        self.assertFalse((runner.STATE / 'jobs').exists())
        self.assertEqual(self.workspace(self.cwd)['state'], 'idle')
        with self.assertRaisesRegex(runner.BridgeError, 'must not be root'):
            runner._resolve_top_os_alias(root)

    def test_parent_non_git_ask_and_explicit_candidate_ownership(self):
        repo = self.cwd / 'repo'
        repo.mkdir()
        jid = self.ask()['job_id']
        self.assertEqual(self.workspace(repo)['state'], 'idle')
        self.assertIsNone(jobs.active_job_for_worktree(str(repo)))
        self.assertIsNone(jobs._readonly_active_job_for_worktree(repo))
        jobs.update(jid, owned_worktrees=[str(repo)])
        self.assertEqual(self.workspace(repo)['active_jobs'], [jid])
        self.assertEqual(jobs.active_job_for_worktree(str(repo)), jid)
        self.assertEqual(jobs._readonly_active_job_for_worktree(repo), jid)
        jobs.update(jid, owned_worktrees=[], cwd=str(repo / 'sub'))
        self.assertEqual(self.workspace(repo)['active_jobs'], [jid])
        self.assertEqual(jobs.active_job_for_worktree(repo), jid)

    def test_queued_writer_rechecked_and_no_ownership_downgrade(self):
        jid = self.ask()['job_id']
        writer = 'a' * 32
        jobs.atomic(jobs.job_path(writer), dict(job_id=writer, status='running', mode='task',
                    worktree_path=str(self.cwd), recent_events=[], worker_pid=123))
        with self.assertRaisesRegex(runner.BridgeError, 'active or unsettled'):
            self.ask()
        self.assertEqual(self.finish(jid)['status'], 'failed')
        jobs.update(writer, status='failed')
        with mock.patch.object(worktree, 'owned_worktree_paths', return_value=[self.cwd]), \
                mock.patch.object(worktree, '_assert_owned_manifests_idle'):
            owned = self.ask()['job_id']
        self.assertEqual(self.finish(owned)['status'], 'failed')
        self.run.assert_not_called()

    def test_lease_through_publication(self):
        checks = []
        publish = jobs._finish
        def finish(*args):
            with self.assertRaisesRegex(runner.BridgeError, 'leased'):
                with worktree.hold_lease(self.cwd, exclusive=True):
                    pass
            checks.append(True)
            return publish(*args)
        self.run.return_value = dict(ok=True, answer='response')
        with mock.patch.object(worktree, 'owned_worktree_paths', return_value=[self.cwd]), \
                mock.patch.object(worktree, '_assert_owned_manifests_idle'), \
                mock.patch.object(jobs, '_finish', side_effect=finish):
            jid = self.ask()['job_id']
            self.assertEqual(self.finish(jid)['status'], 'done')
        self.assertEqual(checks, [True])

    def test_ask_inside_unowned_repository_checks_writer_at_root(self):
        (self.cwd / '.git').mkdir()
        child = self.cwd / 'sub'
        child.mkdir()
        jid = 'b' * 32
        jobs.atomic(jobs.job_path(jid), dict(job_id=jid, mode='verify', status='running', repo_path=str(self.cwd),
                    worktree_path=str(self.cwd), recent_events=[], worker_pid=123))
        with self.assertRaisesRegex(runner.BridgeError, 'active or unsettled'):
            self.ask(cwd=str(child))
        self.launch.assert_not_called()

    def test_live_cli_identity_uncertain_stays_unsettled(self):
        jid = self.ask()['job_id']
        self.cli.return_value = 'unknown'
        self.run.return_value = dict(ok=True, answer='private-unsettled')
        done = self.finish(jid)
        self.assertEqual(done['status'], 'unsettled')
        self.assertFalse(done['ok'])
        self.assertNotIn('private-unsettled', repr(done))
        self.worker_state.return_value = 'dead'
        self.assertEqual(jobs.active_job_for_worktree(self.cwd), jid)
        self.cli.return_value = 'dead'
        self.assertEqual(jobs.status(jid, engine='codex')['status'], 'failed')
        self.assertIsNone(jobs.active_job_for_worktree(self.cwd))

    def test_graceful_ask_cancel_drain_has_no_payload_leak(self):
        jid = self.ask()['job_id']
        def finish_drain(*args, **kwargs):
            self.assertTrue(jobs.pause_path(jid).is_file())
            jobs._finish(jid, dict(ok=True, answer='final'), 'done', threading.Event())
            return jobs.load(jid)
        with mock.patch.object(jobs, 'reconcile', side_effect=finish_drain):
            done = jobs.cancel(jid, engine='codex', graceful=True)
        self.assertTrue(done['graceful_drained'])
        self.assertEqual(done['answer'], 'final')
        self.assertFalse(jobs.pause_path(jid).exists())
        self.assertNotIn('final', repr(jobs.load(jid)))

    def test_workspace_unknown_diagnostics_are_static(self):
        jid = self.ask()['job_id']
        jobs.update(jid, status='done', phase='done', title='private-title')
        status = self.workspace(self.cwd)
        self.assertEqual(status['state'], 'unknown')
        self.assertEqual(status['job_state_errors'], ['missing_result'])
        self.assertEqual(status['job_diagnostics'], [dict(job_id=jid, cause='missing_result',
                                                         status_tool='codex_status')])
        self.assertEqual(status['blocking_items'], ['job:' + jid])
        self.assertIn('status', status['recovery_hint'])
        self.assertNotIn('private-', repr(status))

    def approval_fixture(self):
        self.digest.side_effect = self.real_digest
        os.environ[runner.FULL_ACCESS_ENV] = '1'
        repo = str(self.cwd)
        worktree.git(repo, 'init')
        worktree.git(repo, 'config', 'user.name', 'Fixture')
        worktree.git(repo, 'config', 'user.email', 'fixture@localhost')
        tree = worktree.git(repo, 'write-tree')
        worktree.git(repo, 'update-ref', 'HEAD', worktree.git(repo, 'commit-tree', tree, '-m', 'base'))
        with mock.patch.object(worktree, 'uid_tmp_root', return_value=self.root):
            record = worktree.create(repo, worktree_root=str(self.root / 'trees'))
        path = record['worktree_path']
        digest = jobs._candidate_snapshot(path, record)
        args = dict(repo_path=repo, worktree_path=path, expected_digest=digest['candidate_digest'], note='GO')
        return args, record, digest

    def test_approval_namespace_and_explicit_zero_generation(self):
        args, record, digest = self.approval_fixture()
        repo, path = args['repo_path'], args['worktree_path']
        ap = jobs._approval_path(path)
        legacy = runner.private_dir(runner.STATE / 'approvals') / ap.name
        old = dict(repo_path=repo, worktree_path=path, branch_name=record['branch_name'],
                   base_sha=record['base_sha'], head_sha=digest['candidate_head_sha'],
                   candidate_digest=digest['candidate_digest'], content_digest=digest['content_digest'],
                   consumed_by=None, approved_epoch=time.time())
        jobs.atomic(legacy, old)
        with self.assertRaisesRegex(runner.BridgeError, 'missing Step 4'):
            jobs._check_approval(repo, path, record, digest)
        jobs.approve_candidate(args)
        self.assertEqual(json.loads(legacy.read_bytes()), old)
        receipt = json.loads(ap.read_bytes())
        self.assertEqual(receipt['resume_count'], 0)
        self.assertIsNone(receipt['latest_snapshot_oid'])
        jobs._check_approval(repo, path, record, digest)
        for key in ('resume_count', 'latest_snapshot_oid'):
            with self.subTest(missing=key):
                jobs.atomic(ap, {k: v for k, v in receipt.items() if k != key})
                with self.assertRaisesRegex(runner.BridgeError, 're-approve'):
                    jobs._check_approval(repo, path, record, digest)
        jobs.atomic(ap, dict(receipt, resume_count=False))
        with self.assertRaisesRegex(runner.BridgeError, 're-approve'):
            jobs._check_approval(repo, path, record, digest)

    def test_approval_blocks_deferred_recovery_and_preserves_prior_generation(self):
        args, _, digest = self.approval_fixture()
        repo, path = args['repo_path'], args['worktree_path']
        first = worktree.prepare_resume(repo, path, args['expected_digest'])
        jobs.approve_candidate(args)
        ap = jobs._approval_path(path)
        prior = ap.read_bytes()
        resume = dict(repo_path=repo, resume_worktree=path, expected_digest=args['expected_digest'], prompt='resume')
        jid = jobs.start('codex', resume, '')['job_id']
        self.worker_state.return_value = 'dead'
        # Approval itself discovers the dead prelaunch worker under the candidate lease.
        with self.assertRaisesRegex(runner.BridgeError, 'pending'):
            jobs.approve_candidate(args)
        pending = jobs.load(jid)
        with self.assertRaisesRegex(runner.BridgeError, 'pending'):
            jobs.start_land('codex', dict(repo_path=repo, prompt='land', candidate_worktrees=[path],
                                         expected_digests=[args['expected_digest']]), '')
        for flag in ('manifest_release_pending', 'resume_rollback_pending'):
            self.assertTrue(pending[flag])
            jobs.atomic(jobs.job_path(jid), {k: v for k, v in pending.items() if k != flag})
            with self.assertRaisesRegex(runner.BridgeError, 'pending'):
                jobs.approve_candidate(args)
        self.assertEqual(ap.read_bytes(), prior)
        jobs.atomic(jobs.job_path(jid), pending)
        self.assertFalse(jobs._pending_recovery(jobs.reconcile(jid)))
        restored = worktree.owned_manifest(repo, path)
        self.assertEqual(restored['resume_count'], first['resume_count'])
        self.assertEqual(restored['snapshot_oids'], first['snapshot_oids'])
        jobs._check_approval(repo, path, restored, digest)
        with mock.patch.object(jobs, '_launch_worker', side_effect=runner.BridgeError('rejected')):
            with self.assertRaisesRegex(runner.BridgeError, 'rejected'):
                jobs.start('codex', resume, '')
        self.assertEqual(ap.read_bytes(), prior)
        jobs._check_approval(repo, path, worktree.owned_manifest(repo, path), digest)

    def test_approval_rejects_reused_snapshot_number_with_identical_content(self):
        args, _, digest = self.approval_fixture()
        repo, path = args['repo_path'], args['worktree_path']
        first = worktree.prepare_resume(repo, path, args['expected_digest'])
        jobs.approve_candidate(args)
        jobs._check_approval(repo, path, first, digest)
        worktree.rollback_resume_snapshot(repo, path, first['snapshot_ref'])
        second = worktree.prepare_resume(repo, path, args['expected_digest'])
        self.assertEqual(first['resume_count'], second['resume_count'])
        self.assertEqual(first['snapshot_ref'], second['snapshot_ref'])
        self.assertNotEqual(first['snapshot_sha'], second['snapshot_sha'])
        with self.assertRaisesRegex(runner.BridgeError, 're-approve'):
            jobs._verify_land_candidates(repo, [path], [args['expected_digest']])
        jobs.approve_candidate(args)
        jobs._check_approval(repo, path, second, digest)

    def test_approval_bound_to_retained_resume_even_with_same_digest(self):
        path = str(self.cwd)
        repo = str(self.root)
        record = dict(branch_name='ai-bridge/test', base_sha='a' * 40)
        digest = dict(self.digest.return_value, candidate_head_sha='b' * 40)
        with mock.patch.object(runner, 'full_access_enabled', return_value=True), \
                mock.patch.object(worktree, 'repository', return_value=repo), \
                mock.patch.object(jobs, '_load_owned_candidate', return_value=(path, record)), \
                mock.patch.object(jobs, '_candidate_snapshot', return_value=digest):
            jobs.approve_candidate(dict(repo_path=repo, worktree_path=path, note='GO',
                                        expected_digest=digest['candidate_digest']))
        jobs._check_approval(repo, path, record, digest)
        with mock.patch.object(worktree, 'prepare_resume', side_effect=runner.BridgeError('rejected')):
            with self.assertRaisesRegex(runner.BridgeError, 'rejected'):
                jobs.start('codex', dict(prompt='resume', repo_path=repo, resume_worktree=path,
                                        expected_digest=digest['candidate_digest']), '')
        jobs._check_approval(repo, path, record, digest)
        resumed = dict(record, repo_path=repo, worktree_path=path, resumed=True, resume_count=1,
                       snapshot_ref='fixture', snapshot_sha='c' * 40)
        with mock.patch.object(worktree, 'prepare_resume', return_value=resumed):
            started = jobs.start('codex', dict(prompt='resume', repo_path=repo, resume_worktree=path,
                                              expected_digest=digest['candidate_digest']), '')
        self.assertEqual(started['resume_count'], 1)
        with self.assertRaisesRegex(runner.BridgeError, 're-approve'):
            jobs._check_approval(repo, path, resumed, digest)


if __name__ == '__main__':
    unittest.main()
