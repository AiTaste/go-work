"""C4/C5 local fixtures. AsyncReviewTests require Host process inspection."""
import json
import os
from pathlib import Path
import subprocess
import threading
import time
import unittest
from unittest import mock

import jobs
import runner
import server
import worktree
import test_bridge


class Fixture(unittest.TestCase):
    def setUp(self):
        test_bridge.BridgeTests.setUp(self)
        self.root = self.root.resolve()

    tearDown = test_bridge.BridgeTests.tearDown
    repo = test_bridge.BridgeTests.repo

    def candidate(self, allowed=None):
        repo, git = self.repo()
        with mock.patch.object(worktree, 'uid_tmp_root', return_value=self.root), \
                mock.patch.object(worktree, 'default_worktree_root', return_value=self.root / 'trees'):
            record = worktree.create(str(repo), allowed_paths=allowed)
        return repo, git, record, Path(record['worktree_path'])

    def digest(self, record):
        return worktree.candidate_digest(record['worktree_path'], 'base', record['base_sha'])['candidate_digest']

    def resumed(self, record, **kwargs):
        return worktree.prepare_resume(record['repo_path'], record['worktree_path'], self.digest(record), **kwargs)


class ResumeTests(Fixture):
    def test_resume_keeps_index_head_and_dirty_content(self):
        repo, git, rec, path = self.candidate()
        (path / 'original.txt').write_text('staged\n')
        worktree.git(path, 'add', '.')
        (path / 'original.txt').write_text('unstaged\n')
        (path / 'new.txt').write_text('new\n')
        idx = Path(worktree.git(path, 'rev-parse', '--git-path', 'index'))
        before = idx.read_bytes(), worktree.git(path, 'rev-parse', 'HEAD')
        resumed = self.resumed(rec)
        self.assertTrue(resumed['resumed'])
        self.assertEqual((idx.read_bytes(), worktree.git(path, 'rev-parse', 'HEAD')), before)
        self.assertEqual(worktree.git(repo, 'show', resumed['snapshot_ref'] + ':original.txt'), 'unstaged')
        self.assertEqual(worktree.delta_files(path, resumed['snapshot_ref'])['delta_files_count'], 0)
        (path / 'new.txt').write_text('updated\n')
        (path / 'original.txt').unlink()
        self.assertEqual(worktree.delta_files(path, resumed['snapshot_ref'])['delta_files'], ['new.txt', 'original.txt'])
        worktree.rollback_resume_snapshot(str(repo), str(path), resumed['snapshot_ref'])
        self.assertTrue(path.exists())
        worktree.remove_snapshot_ref(str(repo), resumed['snapshot_ref'])
        self.assertFalse(json.loads(worktree.manifest_path(path).read_text())['snapshot_refs'])

    def test_resume_digest_mismatch_and_argument_pairs(self):
        repo, _, rec, path = self.candidate()
        with self.assertRaises(runner.BridgeError):
            worktree.prepare_resume(str(repo), str(path), 'sha256:' + '0' * 64)
        for args in ({'resume_worktree': str(path)}, {'expected_digest': self.digest(rec)},
                     {'resume_worktree': str(path), 'expected_digest': self.digest(rec), 'base_ref': 'HEAD'},
                     {'resume_worktree': str(path), 'expected_digest': self.digest(rec), 'keep_worktree': False}):
            with self.assertRaises(runner.BridgeError):
                worktree.validate_resume_args(args)

    def test_allowed_paths_cannot_widen(self):
        _, _, rec, _ = self.candidate(['src'])
        with self.assertRaises(runner.BridgeError):
            self.resumed(rec, allowed_paths=['src', 'other'])
        self.assertEqual(self.resumed(rec)['allowed_paths'], ['src'])
        self.assertEqual(self.resumed(rec, allowed_paths=['src/a'])['allowed_paths'], ['src/a'])

    def test_resume_rejects_busy_detached_symlink_and_exclusive_lease(self):
        repo, _, rec, path = self.candidate()
        with worktree.hold_lease(path):
            with self.assertRaises(runner.BridgeError):
                with worktree.hold_lease(path, exclusive=True):
                    pass
        worktree.begin_run(path)
        with self.assertRaises(runner.BridgeError):
            self.resumed(rec)
        worktree.end_run(path)
        self.assertEqual(json.loads(worktree.manifest_path(path).read_text())['status'], 'idle')
        alias = self.root / 'alias'
        alias.symlink_to(path, target_is_directory=True)
        with self.assertRaises(runner.BridgeError):
            worktree.owned_manifest(str(repo), str(alias))
        worktree.git(path, 'checkout', '--detach')
        with self.assertRaises(runner.BridgeError):
            self.resumed(rec)

    def test_manifest_failure_rolls_back_snapshot(self):
        repo, _, rec, path = self.candidate()
        with mock.patch.object(worktree, '_write_manifest', side_effect=OSError('fixture')):
            with self.assertRaises(OSError):
                self.resumed(rec)
        self.assertEqual(worktree.git(repo, 'for-each-ref', '--format=%(refname)', 'refs/ai-bridge-snap/'), '')
        self.assertTrue(path.exists())

    def test_cleanup_removes_all_snapshots(self):
        repo, _, rec, path = self.candidate()
        self.resumed(rec)
        self.resumed(rec)
        with mock.patch.object(jobs, 'active_job_for_worktree', return_value=None):
            worktree.cleanup(str(repo), str(path), rec['branch_name'])
        self.assertEqual(worktree.git(repo, 'for-each-ref', '--format=%(refname)', 'refs/ai-bridge-snap/'), '')
        self.assertFalse(path.exists())

    def test_snapshot_ignored_tracked_modes_and_safety(self):
        repo, _, rec, path = self.candidate()
        (path / 'ignored').mkdir()
        tracked = path / 'ignored' / 'tracked'
        tracked.write_text('staged ignored')
        worktree.git(path, 'add', '-f', 'ignored/tracked')
        tracked.write_text('current ignored')
        snap = self.resumed(rec)
        self.assertEqual(worktree.git(repo, 'show', snap['snapshot_ref'] + ':ignored/tracked'), 'current ignored')
        nested = path / 'ignored' / 'nested'
        nested.mkdir()
        (nested / '.git').write_text('gitdir: nowhere')
        with self.assertRaises(runner.BridgeError):
            worktree.capture_snapshot(str(repo), str(path), 'safe', 1)
        (nested / '.git').unlink()
        worktree.git(path, 'update-index', '--assume-unchanged', 'original.txt')
        with self.assertRaises(runner.BridgeError):
            worktree.capture_snapshot(str(repo), str(path), 'safe', 1)

    def test_sync_resume_and_pre_spawn_failure_preserve_worktree(self):
        repo, _, rec, path = self.candidate()
        (path / 'original.txt').write_text('prior edits')
        def run(*args, **kwargs):
            self.assertEqual((path / 'original.txt').read_text(), 'prior edits')
            (path / 'new').write_text('rework')
            kwargs['on_spawn'](987654)
            return {'ok': True, 'answer': 'done'}
        args = dict(repo_path=str(repo), resume_worktree=str(path), expected_digest=self.digest(rec), prompt='rework')
        with mock.patch.object(jobs, 'active_job_for_worktree', return_value=None), \
                mock.patch.object(runner, 'run_engine', side_effect=run):
            result = server.execute('codex_task', args)
        self.assertTrue(result['resumed'])
        self.assertEqual(result['delta_files'], ['new'])
        args['expected_digest'] = self.digest(rec)
        with mock.patch.object(jobs, 'active_job_for_worktree', return_value=None), \
                mock.patch.object(runner, 'run_engine', side_effect=OSError('pre-spawn')):
            result = server.execute('codex_task', args)
        self.assertFalse(result['ok'])
        self.assertTrue(path.exists())
        self.assertNotIn(result['snapshot_ref'], json.loads(worktree.manifest_path(path).read_text())['snapshot_refs'])

    def test_async_resume_launch_failure_rolls_back(self):
        repo, _, rec, path = self.candidate()
        args = dict(repo_path=str(repo), resume_worktree=str(path), expected_digest=self.digest(rec), prompt='rework')
        with mock.patch.object(jobs, 'running_count', return_value=0), \
                mock.patch.object(jobs, 'active_job_for_worktree', return_value=None), \
                mock.patch.object(jobs, '_launch_worker', side_effect=runner.BridgeError('fixture')):
            with self.assertRaises(runner.BridgeError):
                jobs.start('codex', args, '')
        self.assertTrue(path.exists())
        self.assertEqual(worktree.git(repo, 'for-each-ref', '--format=%(refname)', 'refs/ai-bridge-snap/'), '')

    def task_job(self, record):
        job_id = 'b' * 32
        data = dict(job_id=job_id, engine='codex', worktree_path=record['worktree_path'],
                    branch_name=record['branch_name'], changed_files_count=0, phase='preparing',
                    status='running', timeout_sec=600, started_epoch=time.time(), recent_events=[],
                    reasoning_effort='low', **{k: record[k] for k in jobs.RESUME_FIELDS})
        jobs.atomic(jobs.job_path(job_id), data)
        return job_id, dict(record=record, prompt='rework', keep_worktree=True)

    def test_async_worker_skips_reset_and_propagates_delta(self):
        _, _, rec, path = self.candidate()
        (path / 'original.txt').write_text('keep prior work')
        resumed = self.resumed(rec)
        job_id, payload = self.task_job(resumed)
        def run(*args, **kwargs):
            self.assertEqual((path / 'original.txt').read_text(), 'keep prior work')
            kwargs['on_spawn'](999999)
            (path / 'new').write_text('incremental')
            return dict(ok=True, answer='done')
        with mock.patch.object(runner, '_execute') as reset, \
                mock.patch.object(runner, 'run_engine', side_effect=run), \
                mock.patch.object(jobs, 'identity', return_value='fixture'), \
                mock.patch.object(jobs, 'cli_group_state', return_value='dead'):
            jobs.worker(job_id, payload, threading.Event())
        reset.assert_not_called()
        result = jobs.view(jobs.load(job_id))
        self.assertEqual(result['status'], 'done')
        self.assertEqual(result['delta_files'], ['new'])
        for key in jobs.RESUME_FIELDS:
            self.assertEqual(result[key], resumed[key])
        self.assertEqual(json.loads(worktree.manifest_path(path).read_text())['status'], 'idle')

    def test_async_worker_pre_spawn_failure_rolls_back_without_cleanup(self):
        repo, _, rec, path = self.candidate()
        resumed = self.resumed(rec)
        job_id, payload = self.task_job(resumed)
        with mock.patch.object(runner, 'run_engine', side_effect=OSError('fixture')), \
                mock.patch.object(worktree, 'cleanup') as cleanup, \
                mock.patch.object(jobs, 'cli_group_state', return_value='dead'):
            jobs.worker(job_id, payload, threading.Event())
        cleanup.assert_not_called()
        self.assertTrue(path.exists())
        self.assertEqual(jobs.load(job_id)['status'], 'failed')
        self.assertEqual(worktree.git(repo, 'for-each-ref', '--format=%(refname)', 'refs/ai-bridge-snap/'), '')
        self.assertEqual(json.loads(worktree.manifest_path(path).read_text())['status'], 'idle')

    def test_resume_active_job_and_opt_in_refused_before_snapshot(self):
        repo, _, rec, path = self.candidate()
        args = dict(repo_path=str(repo), resume_worktree=str(path), expected_digest=self.digest(rec), prompt='rework')
        with mock.patch.object(jobs, 'active_job_for_worktree', return_value='busy'), \
                mock.patch.object(jobs, 'running_count', return_value=0), \
                mock.patch.object(worktree, 'prepare_resume') as prepare:
            for invoke in (lambda: jobs.start('codex', args, ''), lambda: server.execute('codex_task', args),
                           lambda: jobs.start('opencode', args, ''), lambda: server.execute('opencode_task', args)):
                with self.assertRaises(runner.BridgeError):
                    invoke()
            prepare.assert_not_called()

    def test_async_dispatch_holds_exclusive_lease_through_launch(self):
        repo, _, rec, path = self.candidate()
        args = dict(repo_path=str(repo), resume_worktree=str(path), expected_digest=self.digest(rec), prompt='rework')
        def launch(job_id, data, payload, engine):
            with self.assertRaises(runner.BridgeError):
                with worktree.hold_lease(path, exclusive=True):
                    pass
            self.assertTrue(payload['record']['resumed'])
        with mock.patch.object(jobs, 'active_job_for_worktree', return_value=None), \
                mock.patch.object(jobs, 'running_count', return_value=0), \
                mock.patch.object(jobs, '_launch_worker', side_effect=launch):
            result = jobs.start('codex', args, '')
        self.assertTrue(result['resumed'])
        with worktree.hold_lease(path, exclusive=True):
            pass

    def test_missing_status_backward_compatible_and_snapshot_limit(self):
        _, _, rec, path = self.candidate()
        manifest = json.loads(worktree.manifest_path(path).read_text())
        manifest.pop('status')
        worktree._write_manifest(worktree.manifest_path(path), manifest)
        snap = self.resumed(rec)
        for name in ('z', 'a', 'b'):
            (path / name).write_text(name)
        delta = worktree.delta_files(str(path), snap['snapshot_ref'], limit=2)
        self.assertEqual(delta['delta_files'], ['a', 'b'])
        self.assertEqual(delta['delta_files_count'], 3)

    def test_snapshot_gitlink_and_filemode(self):
        repo, _, rec, path = self.candidate()
        original = path / 'original.txt'
        original.chmod(0o755)
        worktree.git(path, 'config', 'core.fileMode', 'false')
        snap = self.resumed(rec)
        self.assertTrue(worktree.git(repo, 'ls-tree', snap['snapshot_sha'], 'original.txt').startswith('100755'))
        worktree.git(path, 'update-index', '--add', '--cacheinfo', '160000', rec['base_sha'], 'submodule')
        with self.assertRaises(runner.BridgeError):
            worktree.capture_snapshot(str(repo), str(path), 'gitlink', 1)

    def test_settle_launch_failure_removes_only_unused_snapshot(self):
        _, _, rec, path = self.candidate()
        resumed = self.resumed(rec)
        job_id, _ = self.task_job(resumed)
        data = jobs.load(job_id)
        data['repo_path'] = rec['repo_path']
        jobs.atomic(jobs.job_path(job_id), data)
        with mock.patch.object(jobs, 'cli_group_state', return_value='dead'), \
                mock.patch.object(worktree, 'cleanup') as cleanup:
            jobs._settle_launch_failure(job_id, None)
        cleanup.assert_not_called()
        self.assertEqual(jobs.load(job_id)['status'], 'failed')
        self.assertTrue(path.exists())
        self.assertEqual(json.loads(worktree.manifest_path(path).read_text())['snapshot_refs'], [])

    def test_async_launch_payload_failure_rolls_back(self):
        repo, _, rec, path = self.candidate()
        with mock.patch.object(jobs, 'running_count', return_value=0), \
                mock.patch.object(jobs, 'active_job_for_worktree', return_value=None), \
                mock.patch.object(jobs, '_payload_fd', side_effect=OSError('pre-spawn')):
            with self.assertRaises(runner.BridgeError):
                jobs.start('codex', dict(repo_path=str(repo), resume_worktree=str(path),
                    expected_digest=self.digest(rec), prompt='retry'), '')
        self.assertTrue(path.exists())
        self.assertEqual(json.loads(worktree.manifest_path(path).read_text())['snapshot_refs'], [])

    def test_snapshot_neutralizes_local_filters(self):
        repo, git, rec, path = self.candidate()
        marker = self.root / 'filter-ran'
        (path / '.gitattributes').write_text('*.txt filter=unsafe\n')
        git('config', 'filter.unsafe.clean', 'touch ' + str(marker))
        git('config', 'filter.unsafe.required', 'true')
        (path / 'original.txt').write_text('literal bytes')
        snap = self.resumed(rec)
        self.assertFalse(marker.exists())
        self.assertEqual(worktree.git(repo, 'show', snap['snapshot_ref'] + ':original.txt'), 'literal bytes')


class SnapshotSecurityTests(Fixture):
    def test_ref_validation(self):
        for ref in ('refs/heads/main', 'refs/ai-bridge-snap/-key/1', 'refs/ai-bridge-snap/a..b/1',
                    'refs/ai-bridge-snap/a/1234567', 'refs/ai-bridge-snap/a/1\n'):
            with self.assertRaises(runner.BridgeError):
                worktree.validate_snapshot_ref(ref)

    def test_symbolic_capture_and_resume_never_overwrite_main(self):
        repo, git, rec, path = self.candidate()
        ref = 'refs/ai-bridge-snap/' + rec['run_id'] + '/1'
        git('symbolic-ref', ref, 'refs/heads/main')
        main = git('rev-parse', 'refs/heads/main')
        (path / 'original.txt').write_text('different')
        for operation in (lambda: worktree.capture_snapshot(str(repo), str(path), rec['run_id'], 1),
                          lambda: self.resumed(rec)):
            with self.assertRaisesRegex(runner.BridgeError, 'symbolic snapshot ref is forbidden'):
                operation()
            self.assertEqual(git('rev-parse', 'refs/heads/main'), main)

    def test_symbolic_remove_cleanup_rollback_delta_review_refused(self):
        repo, git, rec, path = self.candidate()
        snap = self.resumed(rec)
        ref = snap['snapshot_ref']
        git('symbolic-ref', ref, 'refs/heads/main')
        main = git('rev-parse', 'refs/heads/main')
        operations = [lambda: worktree.remove_snapshot_ref(str(repo), ref),
                      lambda: worktree.rollback_resume_snapshot(str(repo), str(path), ref),
                      lambda: worktree.delta_files(str(path), ref),
                      lambda: server.execute('codex_review', dict(cwd=str(path), since_snapshot=ref)),
                      lambda: worktree.cleanup(str(repo), str(path), rec['branch_name'])]
        with mock.patch.object(jobs, 'active_job_for_worktree', return_value=None):
            for operation in operations:
                with self.assertRaisesRegex(runner.BridgeError, 'symbolic snapshot ref is forbidden'):
                    operation()
                self.assertEqual(git('rev-parse', 'refs/heads/main'), main)
                self.assertTrue(path.exists())

    def test_direct_collision_keeps_original_ref(self):
        repo, git, _, path = self.candidate()
        ref = 'refs/ai-bridge-snap/fixed/1'
        original = git('rev-parse', 'HEAD')
        git('update-ref', ref, original)
        (path / 'original.txt').write_text('changed')
        with self.assertRaises(runner.BridgeError):
            worktree.capture_snapshot(str(repo), str(path), 'fixed', 1)
        self.assertEqual(git('rev-parse', ref), original)

    def test_dangling_symbolic_ref_is_forbidden(self):
        repo, git, _, path = self.candidate()
        ref = 'refs/ai-bridge-snap/dangling/1'
        git('symbolic-ref', ref, 'refs/heads/missing')
        for invoke in (lambda: worktree.capture_snapshot(str(repo), str(path), 'dangling', 1),
                       lambda: worktree.remove_snapshot_ref(str(repo), ref),
                       lambda: worktree.delta_files(str(path), ref)):
            with self.assertRaisesRegex(runner.BridgeError, 'symbolic snapshot ref is forbidden'):
                invoke()

    def test_no_deref_zero_oid_and_idempotent_cleanup(self):
        repo, _, rec, path = self.candidate()
        original_git = worktree.git
        with mock.patch.object(worktree, 'git', wraps=original_git) as git:
            snap = self.resumed(rec)
        self.assertIn(mock.call(str(repo), 'update-ref', '--no-deref', snap['snapshot_ref'],
                                snap['snapshot_sha'], '0' * 40), git.call_args_list)
        worktree.remove_snapshot_ref(str(repo), snap['snapshot_ref'])
        worktree.remove_snapshot_ref(str(repo), snap['snapshot_ref'])
        with mock.patch.object(jobs, 'active_job_for_worktree', return_value=None):
            worktree.cleanup(str(repo), str(path), rec['branch_name'])

    def test_symbolic_swap_before_update_ref_cannot_change_main(self):
        repo, git, _, path = self.candidate()
        main = git('rev-parse', 'refs/heads/main')
        (path / 'original.txt').write_text('new candidate bytes')
        original_git = worktree.git
        ref = 'refs/ai-bridge-snap/race/1'
        def swap(repo_path, *args):
            if args[:2] == ('update-ref', '--no-deref'):
                git('symbolic-ref', ref, 'refs/heads/main')
            return original_git(repo_path, *args)
        with mock.patch.object(worktree, 'git', side_effect=swap):
            with self.assertRaises(runner.BridgeError):
                worktree.capture_snapshot(str(repo), str(path), 'race', 1)
        self.assertEqual(git('rev-parse', 'refs/heads/main'), main)
        self.assertEqual(git('symbolic-ref', ref), 'refs/heads/main')


class ReviewTests(Fixture):
    def test_review_dispatch_holds_parent_lease_through_publication(self):
        repo, _, rec, path = self.candidate()
        sub = path / 'sub' / 'dir'
        sub.mkdir(parents=True)
        self.assertEqual(worktree.owned_worktree_path(sub), path)
        self.assertIsNone(worktree.owned_worktree_path(self.root))
        def launch(jid, data, payload, engine):
            self.assertEqual(data['owned_worktree'], str(path))
            for override in (False, True):
                with self.assertRaisesRegex(runner.BridgeError, 'leased'):
                    worktree.cleanup(str(repo), str(path), rec['branch_name'], allow_active_job=override)
            data.update(worker_pid=999999, worker_identity='fixture')
            jobs.atomic(jobs.job_path(jid), data)
        with mock.patch.object(jobs, '_launch_worker', side_effect=launch):
            row = jobs.start_review('claude', {'cwd': str(sub)}, '')
        # Publication keeps cleanup blocked after the dispatcher releases its lease,
        # including legacy receipts containing only a subdirectory cwd.
        with mock.patch.object(jobs, 'worker_state', return_value='alive'):
            self.assertEqual(jobs.active_job_for_worktree(str(path)), row['job_id'])
            data = jobs.load(row['job_id'])
            data.pop('owned_worktree')
            jobs.atomic(jobs.job_path(row['job_id']), data)
            self.assertEqual(jobs.active_job_for_worktree(str(path)), row['job_id'])
            with self.assertRaisesRegex(runner.BridgeError, 'active or unsettled'):
                worktree.cleanup(str(repo), str(path), rec['branch_name'], allow_active_job=True)
            self.assertIsNone(jobs.active_job_for_worktree(str(path), exclude_job_id=row['job_id']))

    def test_cleanup_exclusive_lease_refuses_new_async_and_sync_review(self):
        repo, _, rec, path = self.candidate()
        sub = path / 'sub' / 'dir'
        sub.mkdir(parents=True)
        acquire = worktree._try_exclusive_lease
        def acquired(target):
            stream = acquire(target)
            try:
                with mock.patch.object(jobs, '_launch_worker') as launch, \
                        mock.patch.object(jobs, 'prepare_review') as prepare:
                    for cwd in (path, sub):
                        for tool in ('codex_review', 'codex_review_start'):
                            with self.assertRaisesRegex(runner.BridgeError, 'leased'):
                                server.execute(tool, {'cwd': str(cwd)})
                    launch.assert_not_called()
                    prepare.assert_not_called()
            except BaseException:
                worktree.release_lease(stream)
                raise
            return stream
        with mock.patch.object(worktree, '_try_exclusive_lease', side_effect=acquired):
            self.assertTrue(worktree.cleanup(str(repo), str(path), rec['branch_name'])['ok'])

    def test_review_worker_holds_parent_lease_until_terminal_publication(self):
        repo, _, rec, path = self.candidate()
        sub = path / 'sub' / 'dir'
        sub.mkdir(parents=True)
        captured = {}
        def launch(jid, data, payload, engine):
            data.update(worker_pid=999999, worker_identity='fixture')
            jobs.atomic(jobs.job_path(jid), data)
            captured.update(jid=jid, payload=payload)
        with mock.patch.object(jobs, '_launch_worker', side_effect=launch):
            jobs.start_review('claude', {'cwd': str(sub)}, '')
        finish = jobs._finish
        def assert_leased():
            with self.assertRaisesRegex(runner.BridgeError, 'leased'):
                worktree.cleanup(str(repo), str(path), rec['branch_name'])
        def run(*a, **kw):
            assert_leased()
            return dict(ok=True, answer='GO')
        def terminal(*a, **kw):
            assert_leased()
            return finish(*a, **kw)
        with mock.patch.object(runner, 'run_engine', side_effect=run), \
                mock.patch.object(jobs, 'cli_group_state', return_value='dead'), \
                mock.patch.object(jobs, '_finish', side_effect=terminal):
            jobs.review_worker(captured['jid'], captured['payload'], threading.Event())
        self.assertEqual(jobs.load(captured['jid'])['status'], 'done')
        self.assertTrue(worktree.cleanup(str(repo), str(path), rec['branch_name'])['ok'])

    def test_finish_crash_between_result_and_status_cannot_report_success(self):
        _, jid, _ = self.review_job()
        atomic = jobs.atomic
        def crash(path, value):
            if path == jobs.job_path(jid):
                raise OSError('fixture crash after result write')
            return atomic(path, value)
        with mock.patch.object(jobs, 'atomic', side_effect=crash):
            with self.assertRaises(OSError):
                jobs._finish(jid, dict(ok=True, review='GO'), 'done', threading.Event())
        result = json.loads(jobs.job_path(jid).with_suffix('.result.json').read_text())
        self.assertEqual(result['terminal_status'], 'done')
        self.assertFalse(jobs.view(jobs.load(jid))['ok'])
        with mock.patch.object(jobs, 'worker_state', return_value='dead'), \
                mock.patch.object(jobs, 'worker_group_state', return_value='dead'), \
                mock.patch.object(jobs, 'cli_group_state', return_value='dead'):
            row = jobs.view(jobs.reconcile(jid))
        self.assertEqual(row['status'], 'failed')
        self.assertFalse(row['ok'])
        self.assertTrue(row['result_unverified'])
        self.assertIn('supervisor exited', row['error'])

    def test_sync_review_parent_lease_blocks_cleanup(self):
        repo, _, rec, path = self.candidate()
        sub = path / 'sub' / 'dir'
        sub.mkdir(parents=True)
        def review(*args, **kwargs):
            errors = []
            def cleanup():
                try:
                    worktree.cleanup(str(repo), str(path), rec['branch_name'])
                except runner.BridgeError as exc:
                    errors.append(str(exc))
            thread = threading.Thread(target=cleanup)
            thread.start()
            thread.join(5)
            self.assertFalse(thread.is_alive())
            self.assertEqual(len(errors), 1)
            self.assertIn('leased', errors[0])
            return dict(ok=True, review='GO')
        with mock.patch.object(runner, 'codex_review_exec', side_effect=review):
            for cwd in (path, sub):
                self.assertTrue(server.execute('codex_review', {'cwd': str(cwd)})['ok'])

    def test_delta_review_digest_and_prompt_scope(self):
        _, _, rec, path = self.candidate()
        (path / 'original.txt').write_text('previous')
        snap = self.resumed(rec)
        (path / 'new').write_text('incremental')
        args = dict(cwd=str(path), since_snapshot=snap['snapshot_ref'], expected_digest=self.digest(rec), instructions='check')
        with mock.patch.object(runner, 'run_engine', return_value={'ok': True, 'answer': 'GO'}) as run:
            result = server.execute('claude_review', args)
        self.assertEqual(result['delta_files'], ['new'])
        self.assertEqual(result['candidate_digest'], args['expected_digest'])
        self.assertIn(snap['snapshot_sha'], run.call_args.args[1])
        self.assertFalse(run.call_args.kwargs['write'])
        for key, value in (('base', 'HEAD'), ('commit', 'abcdef0'), ('uncommitted', True)):
            with self.assertRaises(runner.BridgeError):
                server.execute('claude_review', dict(args, **{key: value}))

    def test_delta_review_fallback_and_mutation_guard(self):
        repo, _, rec, path = self.candidate()
        snap = self.resumed(rec)
        with mock.patch.object(runner, 'run_engine', side_effect=lambda *a, **k: (
                (path / 'original.txt').write_text('mutation') and {'ok': True, 'answer': 'GO'})):
            result = server.execute('claude_review', dict(cwd=str(path), since_snapshot=snap['snapshot_ref']))
        self.assertFalse(result['ok'])
        self.assertTrue(result['candidate_mutated'])
        expected = worktree.candidate_digest(str(repo), 'base', snap['snapshot_sha'])['candidate_digest']
        context = jobs.prepare_review('claude', dict(cwd=str(repo), since_snapshot=snap['snapshot_ref'], expected_digest=expected))
        self.assertEqual(context['before']['candidate_digest'], expected)

    def test_schema_all_engines(self):
        for engine in runner.ENGINES:
            spec = next(t for t in server.TOOLS if t['name'] == engine + '_review_start')
            self.assertTrue(spec['annotations']['readOnlyHint'])
            props = spec['inputSchema']['properties']
            self.assertEqual(props['timeout_sec']['default'], 600)
            self.assertEqual(props['timeout_sec']['maximum'], 900)
            self.assertIn('since_snapshot', props)
            self.assertIn('resume_worktree', next(t for t in server.TOOLS if t['name'] == engine + '_task')['inputSchema']['properties'])

    def test_start_review_fail_fast_and_no_worktrees(self):
        repo, _ = self.repo()
        with mock.patch.object(jobs, '_launch_worker') as launch, mock.patch.object(worktree, 'create') as create:
            with self.assertRaises(runner.BridgeError):
                jobs.start_review('claude', dict(cwd=str(repo), expected_digest='sha256:' + '0' * 64), '')
            launch.assert_not_called()
            create.assert_not_called()
        with mock.patch.object(jobs, 'running_count', return_value=0), mock.patch.object(jobs, '_launch_worker') as launch:
            receipt = server.execute('claude_review_start', dict(cwd=str(repo), title='local'))
        data = launch.call_args.args[1]
        self.assertEqual(data['mode'], 'review')
        self.assertEqual(data['worktree_path'], '')
        self.assertEqual(data['cwd'], str(repo))
        self.assertTrue(receipt['ok'])
        with mock.patch.object(jobs, 'running_count', return_value=jobs.max_concurrent_jobs()):
            with self.assertRaises(runner.BridgeError):
                jobs.start_review('claude', dict(cwd=str(repo)), '')
        with mock.patch.object(runner, 'require_deepseek_profile', side_effect=runner.BridgeError('profile')):
            with self.assertRaises(runner.BridgeError):
                jobs.start_review('deepseek', dict(cwd=str(repo)), '')

    def review_job(self):
        repo, _ = self.repo()
        context = jobs.prepare_review('claude', dict(cwd=str(repo)))
        job_id = 'a' * 32
        data = dict(job_id=job_id, engine='claude', mode='review', cwd=str(repo), worktree_path='',
                    branch_name='review', changed_files_count=0, phase='preparing', status='running',
                    timeout_sec=600, started_epoch=time.time(), recent_events=[], worker_pid=999999)
        jobs.atomic(jobs.job_path(job_id), data)
        return repo, job_id, dict(mode='review', context=context, contract='read only')

    def test_review_worker_metadata_only_and_view(self):
        _, job_id, payload = self.review_job()
        with mock.patch.object(runner, 'run_engine', return_value={'ok': True, 'answer': 'x' * 70000}), \
                mock.patch.object(jobs, 'cli_group_state', return_value='dead'):
            jobs.review_worker(job_id, payload, threading.Event())
        data = jobs.load(job_id)
        result = json.loads(jobs.job_path(job_id).with_suffix('.result.json').read_text())
        for key in ('review', 'summary', 'diff_stat', 'status_short'):
            self.assertNotIn(key, data)
        for key in ('review', 'summary'):
            self.assertTrue(result[key])
            self.assertEqual(jobs.view(data)[key], result[key])
        self.assertLessEqual(len(result['review']), 65536)
        self.assertNotIn('review', jobs.compact_result({'ok': True, 'summary': 'task'}))

    def test_review_worker_mutation_and_prelaunch_digest_guard(self):
        repo, job_id, payload = self.review_job()
        def mutate(*a, **k):
            (repo / 'original.txt').write_text('mutated')
            return {'ok': True, 'answer': 'GO'}
        with mock.patch.object(runner, 'run_engine', side_effect=mutate), \
                mock.patch.object(jobs, 'cli_group_state', return_value='dead'):
            jobs.review_worker(job_id, payload, threading.Event())
        result = jobs.view(jobs.load(job_id))
        self.assertFalse(result['ok'])
        self.assertTrue(result['candidate_mutated'])
        self.assertEqual(result['status'], 'failed')

    def test_review_reconcile_and_cancel_never_touch_worktree(self):
        _, job_id, _ = self.review_job()
        self.assertTrue(jobs._has_active_ownership(jobs.load(job_id)))
        with mock.patch.object(jobs, 'worker_state', return_value='dead'), \
                mock.patch.object(jobs, 'worker_group_state', return_value='dead'), \
                mock.patch.object(jobs, 'cli_group_state', return_value='dead'), \
                mock.patch.object(worktree, 'end_run') as end, mock.patch.object(worktree, 'cleanup') as cleanup:
            data = jobs.reconcile(job_id)
            self.assertEqual(data['status'], 'failed')
            self.assertFalse(jobs.view(data)['ok'])
            jobs.cancel(job_id)
            end.assert_not_called()
            cleanup.assert_not_called()

    def test_queued_review_digest_change_fails_before_cli(self):
        repo, job_id, payload = self.review_job()
        (repo / 'original.txt').write_text('changed before worker')
        with mock.patch.object(runner, 'run_engine') as run, \
                mock.patch.object(jobs, 'cli_group_state', return_value='dead'):
            jobs.review_worker(job_id, payload, threading.Event())
        run.assert_not_called()
        self.assertFalse(jobs.view(jobs.load(job_id))['ok'])

    def test_review_progress_cancel_timeout_and_unsettled(self):
        _, job_id, payload = self.review_job()
        for expected, response, cancel in (
                ('done', dict(ok=True, answer='GO'), False),
                ('timed_out', dict(ok=False, timed_out=True, answer=''), False),
                ('cancelled', dict(ok=False, answer=''), True),
                ('unsettled', dict(ok=False, unsettled=True, answer=''), False)):
            data = jobs.load(job_id)
            data.update(status='running', phase='preparing', cancel_requested=cancel)
            jobs.atomic(jobs.job_path(job_id), data)
            def run(*a, **k):
                self.assertFalse(k['write'])
                k['progress'](b'{"type":"turn.started"}\n')
                current = jobs.view(jobs.load(job_id))
                self.assertEqual(current['phase'], 'thinking')
                self.assertNotIn('review', current)
                self.assertEqual(k['cancel'].is_set(), cancel)
                return response.copy()
            with mock.patch.object(runner, 'run_engine', side_effect=run), \
                    mock.patch.object(jobs, 'cli_group_state', return_value='dead'):
                jobs.review_worker(job_id, payload, threading.Event())
            self.assertEqual(jobs.load(job_id)['status'], expected)

    def test_review_worker_cli_cancel_and_unsettled_reconcile(self):
        _, job_id, _ = self.review_job()
        with mock.patch.object(jobs, 'worker_state', return_value='dead'), \
                mock.patch.object(jobs, 'worker_group_state', return_value='dead'), \
                mock.patch.object(jobs, 'cli_group_state', return_value='unknown'):
            data = jobs.reconcile(job_id)
        self.assertEqual(data['status'], 'unsettled')
        data.update(cli_pid=888888, cli_identity='fixture')
        jobs.atomic(jobs.job_path(job_id), data)
        with mock.patch.object(jobs, 'worker_state', return_value='dead'), \
                mock.patch.object(jobs, 'worker_group_state', return_value='dead'), \
                mock.patch.object(jobs, 'cli_group_state', side_effect=['owned', 'dead']), \
                mock.patch.object(jobs, '_settle_cli_group', return_value=True) as settle, \
                mock.patch.object(worktree, 'cleanup') as cleanup:
            result = jobs.cancel(job_id)
        self.assertEqual(result['status'], 'cancelled')
        settle.assert_called_once()
        cleanup.assert_not_called()

    def test_compact_review_only_when_present_and_fallback_metadata(self):
        _, job_id, _ = self.review_job()
        self.assertNotIn('review', jobs.compact_result(dict(ok=True, summary='task')))
        self.assertEqual(jobs.compact_result(dict(ok=True, review=''))['review'], '')
        data = jobs.load(job_id)
        data.update(status='failed', ok=False, error='supervisor exited')
        self.assertEqual(jobs.view(data)['error'], 'supervisor exited')
        jobs.atomic(jobs.job_path(job_id).with_suffix('.result.json'), dict(ok=True, review='receipt', summary='receipt'))
        self.assertFalse(jobs.view(data)['ok'])
        self.assertTrue(jobs.view(data)['result_unverified'])
        self.assertEqual(jobs.view(data)['error'], 'supervisor exited')
        self.assertEqual(jobs.view(data)['review'], 'receipt')

    def test_nested_git_repo_inside_owned_worktree_still_leases_outer_worktree(self):
        repo, _, rec, path = self.candidate()
        nested = path / 'nested-repo'
        nested.mkdir()
        subprocess.check_call(['git', '-C', str(nested), 'init'], stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        subprocess.check_call(['git', '-C', str(nested), 'config', 'user.email', 't@local'])
        subprocess.check_call(['git', '-C', str(nested), 'config', 'user.name', 'T'])
        (nested / 'file.txt').write_text('hello\n')
        subprocess.check_call(['git', '-C', str(nested), 'add', 'file.txt'])
        subprocess.check_call(['git', '-C', str(nested), 'commit', '-m', 'init'], stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        self.assertEqual(worktree.owned_worktree_path(nested), path)
        # Exclusive cleanup lease must reject both async and sync reviews targeting the nested repo.
        with worktree.hold_lease(path, exclusive=True):
            with self.assertRaisesRegex(runner.BridgeError, 'leased'):
                server.execute('codex_review_start', {'cwd': str(nested)})
            with self.assertRaisesRegex(runner.BridgeError, 'leased'):
                server.execute('codex_review', {'cwd': str(nested)})
        # Active async review targeting the nested repo must block outer cleanup.
        def fake_launch(jid, data, payload, engine):
            data.update(worker_pid=999999, worker_identity='fixture')
            jobs.atomic(jobs.job_path(jid), data)
        with mock.patch.object(jobs, '_launch_worker', side_effect=fake_launch), \
                mock.patch.object(jobs, '_reconcile_for_dispatch', side_effect=lambda jid: jobs.load(jid)):
            started = server.execute('codex_review_start', {'cwd': str(nested)})
            self.assertEqual(jobs.load(started['job_id'])['owned_worktree'], str(path))
            with self.assertRaisesRegex(runner.BridgeError, 'active or unsettled'):
                worktree.cleanup(str(repo), str(path), rec['branch_name'])
        # Synchronous review targeting the nested repo must also hold the outer shared lease.
        def fake_run(context, contract, cancel=None):
            with self.assertRaisesRegex(runner.BridgeError, 'leased'):
                worktree.cleanup(str(repo), str(path), rec['branch_name'])
            return dict(ok=True, review='ok')
        with mock.patch.object(jobs, 'run_review', side_effect=fake_run):
            res = server.execute('codex_review', {'cwd': str(nested)})
        self.assertTrue(res['ok'])

    def test_double_owned_nested_worktree_refused_and_preexisting_protected(self):
        repo, _, outer_rec, outer = self.candidate()
        (outer / '.gitignore').write_text('local/\n')
        nested_root = outer / 'local' / 'worktrees.noindex'
        # 1a. Creating a new owned worktree inside an existing owned worktree (via repo_path=outer) is refused.
        with self.assertRaisesRegex(runner.BridgeError, 'nested owned worktree layout is forbidden'):
            worktree.create(str(outer), worktree_root=str(nested_root), branch_name='ai-bridge/inner-new')
        # 1b. Creating an inner worktree via repo_path=repo inside an outer worktree under repo's ignored dir is refused.
        (repo / '.gitignore').write_text('local/\n')
        in_repo_outer = worktree.create(str(repo), worktree_root=str(repo / 'local' / 'worktrees.noindex'),
                                        branch_name='ai-bridge/outer-in-repo')
        in_repo_nested = Path(in_repo_outer['worktree_path']) / 'local' / 'worktrees.noindex'
        with self.assertRaisesRegex(runner.BridgeError, 'nested owned worktree layout is forbidden'):
            worktree.create(str(repo), worktree_root=str(in_repo_nested), branch_name='ai-bridge/inner-in-repo')
        self.assertTrue(worktree.cleanup(str(repo), in_repo_outer['worktree_path'], in_repo_outer['branch_name'])['ok'])
        # 2. Construct a pre-existing double-owned layout directly to verify fail-closed cleanup and ancestor leasing.
        inner = nested_root / 'ai-bridge-inner0001'
        nested_root.mkdir(parents=True, exist_ok=True)
        worktree.git(str(repo), 'worktree', 'add', '-b', 'ai-bridge/inner-preexisting', str(inner), outer_rec['base_sha'])
        inner_rec = dict(repo_path=str(repo), worktree_path=str(inner.resolve()),
                         branch_name='ai-bridge/inner-preexisting', base_sha=outer_rec['base_sha'],
                         run_id='inner0001', state='active', status='idle')
        worktree.manifest_path(inner.resolve()).write_text(json.dumps(inner_rec))
        self.assertEqual(worktree.owned_worktree_paths(inner), [outer, inner.resolve()])
        # Outer exclusive lease refuses both sync and async review of inner.
        with worktree.hold_lease(outer, exclusive=True):
            with self.assertRaisesRegex(runner.BridgeError, 'leased'):
                server.execute('codex_review', {'cwd': str(inner)})
            with self.assertRaisesRegex(runner.BridgeError, 'leased'):
                server.execute('codex_review_start', {'cwd': str(inner)})
        # Sync review of inner holds shared leases on BOTH outer and inner.
        def fake_run(context, contract, cancel=None):
            with self.assertRaisesRegex(runner.BridgeError, 'leased'):
                worktree._try_exclusive_lease(outer)
            with self.assertRaisesRegex(runner.BridgeError, 'leased'):
                worktree._try_exclusive_lease(inner.resolve())
            return dict(ok=True, review='ok')
        with mock.patch.object(jobs, 'run_review', side_effect=fake_run):
            self.assertTrue(server.execute('codex_review', {'cwd': str(inner)})['ok'])
        # Async review_start records all owned ancestors and review_worker holds shared leases on BOTH outer and inner.
        captured = {}
        def fake_launch(jid, data, payload, engine):
            data.update(worker_pid=999999, worker_identity='fixture')
            jobs.atomic(jobs.job_path(jid), data)
            captured.update(job_id=jid, payload=payload)
        with mock.patch.object(jobs, '_launch_worker', side_effect=fake_launch), \
                mock.patch.object(jobs, '_reconcile_for_dispatch', side_effect=lambda jid: jobs.load(jid)):
            started = server.execute('codex_review_start', {'cwd': str(inner)})
            saved = jobs.load(started['job_id'])
            self.assertEqual(saved['owned_worktree'], str(inner.resolve()))
            self.assertEqual(saved['owned_worktrees'], [str(outer), str(inner.resolve())])
            self.assertEqual(jobs.active_job_for_worktree(str(outer)), started['job_id'])
            self.assertEqual(jobs.active_job_for_worktree(str(inner.resolve())), started['job_id'])
        worker_called = []
        def fake_worker_run(context, contract, **kwargs):
            worker_called.append(True)
            with self.assertRaisesRegex(runner.BridgeError, 'leased'):
                worktree._try_exclusive_lease(outer)
            with self.assertRaisesRegex(runner.BridgeError, 'leased'):
                worktree._try_exclusive_lease(inner.resolve())
            return dict(ok=True, review='GO')
        with mock.patch.object(jobs, 'run_review', side_effect=fake_worker_run), \
                mock.patch.object(jobs, 'cli_group_state', return_value='dead'):
            jobs.review_worker(captured['job_id'], captured['payload'], threading.Event())
        self.assertEqual(worker_called, [True])
        self.assertEqual(jobs.load(captured['job_id'])['status'], 'done')
        # Outer cleanup fails closed while inner owned worktree exists, then succeeds after inner is cleaned.
        with self.assertRaisesRegex(runner.BridgeError, 'nested owned worktree'):
            worktree.cleanup(str(repo), str(outer), outer_rec['branch_name'])
        self.assertTrue(worktree.cleanup(str(repo), str(inner.resolve()), inner_rec['branch_name'])['ok'])
        self.assertTrue(worktree.cleanup(str(repo), str(outer), outer_rec['branch_name'])['ok'])

    def test_async_review_delta_receipt_and_native_sync_codex_scope(self):
        _, _, rec, path = self.candidate()
        snap = self.resumed(rec)
        (path / 'incremental').write_text('delta')
        args = dict(cwd=str(path), since_snapshot=snap['snapshot_ref'], expected_digest=self.digest(rec))
        with mock.patch.object(runner, 'codex_review_exec', return_value=dict(ok=True, review='GO')) as native:
            result = server.execute('codex_review', args)
        self.assertEqual(native.call_args.args[2], 'base')
        self.assertEqual(native.call_args.kwargs['value'], snap['snapshot_sha'])
        job_id = 'c' * 32
        context = jobs.prepare_review('codex', args)
        jobs.atomic(jobs.job_path(job_id), dict(job_id=job_id, engine='codex', mode='review', cwd=str(path),
            worktree_path='', branch_name='review', changed_files_count=0, phase='preparing', status='running',
            timeout_sec=600, started_epoch=time.time(), recent_events=[]))
        with mock.patch.object(runner, 'run_engine', return_value=dict(ok=True, answer='GO')) as run, \
                mock.patch.object(jobs, 'cli_group_state', return_value='dead'):
            jobs.review_worker(job_id, dict(context=context, contract='readonly'), threading.Event())
        self.assertIsInstance(run.call_args.kwargs['progress'], jobs.Progress)
        receipt = jobs.view(jobs.load(job_id))
        for key in ('since_snapshot', 'snapshot_sha', 'delta_files', 'delta_files_count', 'candidate_digest', 'content_digest'):
            self.assertEqual(receipt[key], result[key])

    def test_review_launch_uses_detached_review_entry_and_metadata_only(self):
        repo, _ = self.repo()
        proc = mock.Mock(pid=999999)
        proc.wait.return_value = 0
        context = jobs.prepare_review('claude', dict(cwd=str(repo), timeout_sec=600))
        with mock.patch.object(jobs, 'prepare_review', return_value=context), \
                mock.patch.object(worktree, 'owned_worktree_paths', return_value=[]), \
                mock.patch.object(jobs, 'running_count', return_value=0), \
                mock.patch.object(jobs, 'identity', return_value='fixture'), \
                mock.patch.object(jobs.subprocess, 'Popen', return_value=proc) as launch:
            result = jobs.start_review('claude', dict(cwd=str(repo)), 'private instructions')
        self.assertIn('--review-worker', launch.call_args.args[0])
        self.assertTrue(launch.call_args.kwargs['start_new_session'])
        data = jobs.load(result['job_id'])
        self.assertEqual(data['timeout_sec'], 600)
        for key in ('review', 'summary', 'diff_stat', 'status_short', 'instructions', 'prompt'):
            self.assertNotIn(key, data)
        self.assertEqual(data['worktree_path'], '')

    def test_snapshot_ref_change_before_worker_fails_fast(self):
        repo, git, rec, path = self.candidate()
        snap = self.resumed(rec)
        context = jobs.prepare_review('claude', dict(cwd=str(path), since_snapshot=snap['snapshot_ref']))
        git('update-ref', snap['snapshot_ref'], rec['base_sha'])
        with mock.patch.object(runner, 'run_engine') as run:
            with self.assertRaises(runner.BridgeError):
                jobs.run_review(context, '', revalidate=True)
        run.assert_not_called()


class AsyncReviewTests(Fixture):
    """Host-Integrator: real detached supervisors need permitted ps inspection."""
    def test_detached_review_survives_and_returns_receipt(self):
        repo, _ = self.repo()
        fake = self.root / 'fake-review'
        fake.write_text('#!/usr/bin/env python3\nimport json\nprint(json.dumps({"result":"GO"}))\n')
        fake.chmod(0o700)
        with mock.patch.dict(os.environ, {'AI_BRIDGE_CLAUDE_BIN': str(fake)}):
            receipt = jobs.start_review('claude', dict(cwd=str(repo)), 'read only')
            result = jobs.status(receipt['job_id'], 15, 'claude')
        self.assertEqual(result['status'], 'done')
        self.assertEqual(result['review'], 'GO')
        self.assertEqual(result['worktree_path'], '')

    def test_detached_review_cancel_and_timeout(self):
        repo, _ = self.repo()
        fake = self.root / 'slow-review'
        fake.write_text('#!/usr/bin/env python3\nimport time\ntime.sleep(60)\n')
        fake.chmod(0o700)
        inventory = worktree.git(repo, 'worktree', 'list', '--porcelain')
        with mock.patch.dict(os.environ, {'AI_BRIDGE_CLAUDE_BIN': str(fake)}):
            receipt = jobs.start_review('claude', dict(cwd=str(repo)), 'readonly')
            self.addCleanup(lambda: jobs.cancel(receipt['job_id'], 'claude'))
            result = jobs.cancel(receipt['job_id'], 'claude')
            self.assertEqual(result['status'], 'cancelled')
            timed = jobs.start_review('claude', dict(cwd=str(repo), timeout_sec=.5), 'readonly')
            self.addCleanup(lambda: jobs.cancel(timed['job_id'], 'claude'))
            result = jobs.status(timed['job_id'], 15, 'claude')
            self.assertEqual(result['status'], 'timed_out')
        self.assertEqual(worktree.git(repo, 'worktree', 'list', '--porcelain'), inventory)

    def test_review_survives_stdio_eof(self):
        repo, _ = self.repo()
        fake = self.root / 'eof-review'
        fake.write_text('#!/usr/bin/env python3\nimport time,json\ntime.sleep(1)\nprint(json.dumps({"result":"GO"}))\n')
        fake.chmod(0o700)
        env = dict(os.environ, AI_BRIDGE_CLAUDE_BIN=str(fake))
        proc = subprocess.Popen([os.sys.executable, server.__file__, '--mode', 'claude'], env=env,
                                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        try:
            def request(message):
                proc.stdin.write(json.dumps(message).encode() + b'\n')
                proc.stdin.flush()
            request(dict(jsonrpc='2.0', id=1, method='initialize', params=dict(protocolVersion=server.VERSIONS[0])))
            self.assertEqual(json.loads(proc.stdout.readline())['id'], 1)
            request(dict(jsonrpc='2.0', method='notifications/initialized'))
            request(dict(jsonrpc='2.0', id=2, method='tools/call', params=dict(
                name='claude_review_start', arguments=dict(cwd=str(repo)))))
            response = json.loads(proc.stdout.readline())['result']
            receipt = response.get('structuredContent') or json.loads(response['content'][0]['text'])
            self.addCleanup(lambda: jobs.cancel(receipt['job_id'], 'claude'))
            proc.stdin.close()
            self.assertEqual(proc.wait(timeout=10), 0)
            result = jobs.status(receipt['job_id'], 15, 'claude')
            self.assertEqual(result['status'], 'done')
            self.assertEqual(result['review'], 'GO')
        finally:
            if proc.poll() is None:
                proc.terminate()
                proc.wait(timeout=10)
            for stream in (proc.stdin, proc.stdout, proc.stderr):
                stream.close()


if __name__ == '__main__':
    unittest.main()
