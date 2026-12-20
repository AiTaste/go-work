"""C4/C5 local fixtures. AsyncReviewTests require Host process inspection."""
import json
import os
from pathlib import Path
import subprocess
import sys
import threading
import time
import unittest
from unittest import mock

import jobs
import platform_compat as pc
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
        self.assertEqual(json.loads(worktree.manifest_path(path).read_text())['snapshot_oids'],
                         {resumed['snapshot_ref']: resumed['snapshot_sha']})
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
        self.assertEqual(json.loads(worktree.manifest_path(path).read_text())['snapshot_oids'], {})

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
        narrowed = self.resumed(rec, allowed_paths=['src/a'])
        self.assertEqual(narrowed['allowed_paths'], ['src'])
        self.assertEqual(narrowed['resume_allowed_paths'], ['src/a'])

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
        test_bridge.directory_link(alias, path)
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

    def test_orphan_cleanup_requires_explicit_unmerged_mode_and_absent_snapshots(self):
        repo, git, record, path = self.candidate()
        snap = self.resumed(record)
        ref = snap['snapshot_ref']
        mp = worktree.manifest_path(path)
        sidecar = worktree._checkout_sidecar_path(mp)
        sidecar.write_bytes(b'fixture')
        args = (str(repo), str(path), record['branch_name'])

        def refused(**kwargs):
            before = mp.read_bytes()
            with self.assertRaises(runner.BridgeError):
                worktree.cleanup(*args, **kwargs)
            self.assertEqual(mp.read_bytes(), before)
            self.assertTrue(sidecar.exists())

        git('worktree', 'remove', '--force', str(path))
        refused()
        git('branch', '-D', record['branch_name'])
        refused()
        legacy = json.loads(mp.read_text())
        legacy.pop('snapshot_oids')
        mp.write_text(json.dumps(legacy))
        refused()
        git('update-ref', '-d', ref)
        git('symbolic-ref', ref, 'refs/heads/missing')
        refused()
        git('symbolic-ref', '--delete', ref)
        refused(merged_only=True)
        # Unlisted snapshot ref surviving a crash under this candidate's snapshot namespace must refuse orphan cleanup.
        unlisted = worktree.SNAPSHOT_REF_PREFIX + worktree._snapshot_key(legacy) + '/9'
        git('update-ref', unlisted, git('rev-parse', 'HEAD'))
        refused()
        git('update-ref', '-d', unlisted)
        # Orphan cleanup must serialize with dispatch_locked() so a concurrent verify job cannot race removal.
        verify_jid = 'f' * 32
        verify_path = jobs.job_path(verify_jid)
        outcome = []
        entered = threading.Event()
        real_dispatch = jobs.dispatch_locked

        @worktree.contextlib.contextmanager
        def observed_dispatch():
            entered.set()
            with real_dispatch():
                yield

        with mock.patch.object(jobs, 'dispatch_locked', side_effect=observed_dispatch):
            with real_dispatch():
                def _run_cleanup():
                    try:
                        outcome.append(('ok', worktree.cleanup(*args)))
                    except runner.BridgeError as exc:
                        outcome.append(('err', str(exc)))
                t = threading.Thread(target=_run_cleanup)
                t.start()
                self.assertTrue(entered.wait(2))
                time.sleep(0.05)
                self.assertEqual(outcome, [])
                jobs.atomic(verify_path, dict(
                    job_id=verify_jid, mode='verify', status='running', phase='running',
                    repo_path=str(repo), worktree_path=str(repo), worker_pid=os.getpid(),
                    worker_identity=jobs.identity(os.getpid()), recent_events=[],
                ))
            t.join(5)
        self.assertFalse(t.is_alive())
        self.assertEqual(len(outcome), 1)
        self.assertEqual(outcome[0][0], 'err')
        self.assertIn('active or unsettled job', outcome[0][1])
        self.assertEqual(json.loads(mp.read_text())['state'], 'active')
        self.assertTrue(sidecar.exists())
        verify_path.unlink()
        # Synchronous review registration must also serialize with dispatch_locked() against orphan cleanup.
        reg_entered = threading.Event()
        reg_done = threading.Event()
        with real_dispatch():
            def _register_sync_review():
                reg_entered.set()
                with jobs.active_sync_review(str(repo), 'codex'):
                    reg_done.set()
            rt = threading.Thread(target=_register_sync_review)
            rt.start()
            self.assertTrue(reg_entered.wait(2))
            self.assertFalse(reg_done.wait(0.08))
        self.assertTrue(reg_done.wait(5))
        rt.join(5)
        self.assertFalse(rt.is_alive())
        with jobs.active_sync_review(str(Path(path).parent), 'codex'):
            refused()
        path.mkdir()
        refused()
        path.rename(self.root / 'moved')
        test_bridge.directory_link(path, self.root / 'missing')
        refused()
        path.rename(self.root / 'broken')
        with worktree.hold_lease(path):
            refused()
        result = worktree.cleanup(*args)
        self.assertEqual(result, dict(ok=True, cleaned=True, worktree_path=str(path), branch_name=args[2]))
        final = json.loads(mp.read_text())
        self.assertEqual((final['state'], final['status']), ('removed', 'removed'))
        self.assertFalse(sidecar.exists())
        self.assertTrue(worktree.cleanup(*args)['already_clean'])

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

    def test_worker_resume_and_pre_spawn_failure_preserve_worktree(self):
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
            result = test_bridge.run_job('codex_write', args)
        self.assertTrue(result['resumed'])
        self.assertEqual(result['delta_files'], ['new'])
        args['expected_digest'] = self.digest(rec)
        with mock.patch.object(jobs, 'active_job_for_worktree', return_value=None), \
                mock.patch.object(runner, 'run_engine', side_effect=OSError('pre-spawn')):
            result = test_bridge.run_job('codex_write', args)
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

    @unittest.skipIf(pc.IS_WINDOWS, 'POSIX priority helper')
    def test_nice_resume_rollback_only_before_engine_exec(self):
        repo, _, record, path = self.candidate()
        (path / 'original.txt').write_text('preserve edits')
        args = dict(repo_path=str(repo), resume_worktree=str(path), expected_digest=self.digest(record),
                    prompt='owned fixture')
        deny = 'import os\ndef deny(n): raise PermissionError\nos.nice = deny\n'
        allow = 'import os\nos.nice = lambda n: 0\n'
        missing = str(self.root / 'missing-engine')
        with mock.patch.dict(os.environ, AI_BRIDGE_NICE='3'), \
                mock.patch.object(jobs, 'active_job_for_worktree', return_value=None):
            for asynchronous, setup, binary in ((False, deny, sys.executable), (True, allow, missing)):
                with self.subTest(asynchronous=asynchronous), \
                        mock.patch.object(pc, '_NICE_EXEC', setup + pc._NICE_EXEC), \
                        mock.patch.object(runner, 'resolve_binary', return_value=binary), \
                        mock.patch.object(runner, '_notify_spawn', wraps=runner._notify_spawn) as notify:
                    if asynchronous:
                        job_id, payload = self.task_job(self.resumed(record))
                        jobs.worker(job_id, payload, threading.Event())
                        row = jobs.load(job_id)
                        self.assertEqual(row['status'], 'failed')
                        self.assertFalse(row.get('cli_pid'))
                    else:
                        self.assertFalse(test_bridge.run_job('codex_write', args)['ok'])
                    manifest = json.loads(worktree.manifest_path(path).read_text())
                    self.assertEqual(manifest['resume_count'], 0)
                    self.assertEqual(manifest['status'], 'idle')
                    self.assertEqual(worktree.git(repo, 'for-each-ref', '--format=%(refname)', 'refs/ai-bridge-snap/'), '')
                    notify.assert_not_called()
            # An actual engine exec followed by CLI error must consume a rework.
            with mock.patch.object(pc, '_NICE_EXEC', allow + pc._NICE_EXEC), \
                    mock.patch.object(runner, 'resolve_binary', return_value=sys.executable):
                result = test_bridge.run_job('codex_write', args)
            self.assertFalse(result['ok'])
            self.assertNotEqual(result['exit_code'], 0)
            self.assertEqual(json.loads(worktree.manifest_path(path).read_text())['resume_count'], 1)
            self.assertEqual(self.digest(record), args['expected_digest'])

    def test_resume_active_job_and_opt_in_refused_before_snapshot(self):
        repo, _, rec, path = self.candidate()
        args = dict(repo_path=str(repo), resume_worktree=str(path), expected_digest=self.digest(rec), prompt='rework')
        with mock.patch.object(jobs, 'active_job_for_worktree', return_value='busy'), \
                mock.patch.object(jobs, 'running_count', return_value=0), \
                mock.patch.object(worktree, 'prepare_resume') as prepare:
            for invoke in (lambda: jobs.start('codex', args, ''), lambda: server.execute('codex_write', args),
                           lambda: jobs.start('opencode', args, ''), lambda: server.execute('opencode_write', args)):
                with self.assertRaises(runner.BridgeError):
                    invoke()
            prepare.assert_not_called()

    def test_windows_deepseek_inherited_scope_rejected_before_resume_snapshot(self):
        repo, _, rec, path = self.candidate(allowed=['src/' + 'a' * 160])
        # Leave room for the worktree path but not the inherited scope.
        prefix = jobs._write_prompt('', '', str(path), None)
        units = len(subprocess.list2cmdline([prefix]).encode('utf-16-le')) // 2
        prompt = '\U0001f310' * ((30000 - units) // 2)
        args = dict(repo_path=str(repo), resume_worktree=str(path), expected_digest=self.digest(rec), prompt=prompt)
        win = mock.Mock(wraps=pc, IS_WINDOWS=True)
        with mock.patch.object(jobs, 'pc', win), mock.patch.object(runner, 'pc', win), \
                mock.patch.dict(os.environ, AI_BRIDGE_DEEPSEEK_WRITE_PROFILE='rw'), \
                mock.patch.object(worktree, 'prepare_resume') as prepare, \
                mock.patch.object(jobs, '_launch_worker') as launch:
            runner.preflight_engine('deepseek', jobs._write_prompt('', prompt, str(path), None), write=True)
            with self.assertRaisesRegex(runner.BridgeError, 'Windows command-line limit'):
                jobs.start('deepseek', args, '')
            prepare.assert_not_called()
            launch.assert_not_called()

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
        if pc.IS_WINDOWS:
            worktree.git(path, 'update-index', '--chmod=+x', 'original.txt')
        else:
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
    def test_cleanup_rejects_foreign_snapshot_before_removing_owned_ref(self):
        repo, git, rec, path = self.candidate()
        owned = self.resumed(rec)
        foreign = worktree.capture_snapshot(str(repo), str(path), 'another-key', 1)
        mp = worktree.manifest_path(path)
        manifest = json.loads(mp.read_text())
        manifest['snapshot_refs'].append(foreign['snapshot_ref'])
        manifest['snapshot_oids'][foreign['snapshot_ref']] = foreign['snapshot_sha']
        mp.write_text(json.dumps(manifest))
        with self.assertRaises(runner.BridgeError):
            worktree.cleanup(str(repo), str(path), rec['branch_name'])
        for snap in (owned, foreign):
            self.assertEqual(git('rev-parse', snap['snapshot_ref']), snap['snapshot_sha'])
        self.assertTrue(path.is_dir())
        self.assertTrue(git('branch', '--list', rec['branch_name']))

    def test_cleanup_preflights_entire_snapshot_list_and_oids(self):
        repo, git, rec, path = self.candidate()
        first = self.resumed(rec)
        second = self.resumed(rec)
        mp = worktree.manifest_path(path)
        manifest = json.loads(mp.read_text())
        a, b = manifest['snapshot_refs']
        zero = b.rsplit('/', 1)[0] + '/0'
        git('update-ref', zero, second['snapshot_sha'])
        for changes in (dict(snapshot_refs=None), dict(snapshot_refs=[a, {}]), dict(snapshot_refs=[a, a]),
                        dict(snapshot_refs=[a, zero], snapshot_oids={a: first['snapshot_sha'], zero: second['snapshot_sha']}),
                        dict(snapshot_oids=[]), dict(snapshot_oids={a: first['snapshot_sha']}),
                        dict(snapshot_oids={a: first['snapshot_sha'], b: 'a' * 39}), dict(snapshot_oids=None), {}):
            with self.subTest(changes=changes):
                if not changes:
                    git('update-ref', b, rec['base_sha'])
                mp.write_text(json.dumps(dict(manifest, **changes)))
                with self.assertRaises(runner.BridgeError):
                    worktree.cleanup(str(repo), str(path), rec['branch_name'])
                self.assertEqual(git('rev-parse', a), first['snapshot_sha'])
                self.assertEqual(git('rev-parse', b), second['snapshot_sha'] if changes else rec['base_sha'])
                self.assertTrue(path.is_dir())
                self.assertTrue(git('branch', '--list', rec['branch_name']))

    def test_cleanup_refuses_oid_swap_at_delete(self):
        repo, git, rec, path = self.candidate()
        snap = self.resumed(rec)
        ref = snap['snapshot_ref']
        original = worktree.git
        def swap(root, *args):
            if args[:4] == ('update-ref', '--no-deref', '-d', ref):
                git('update-ref', ref, rec['base_sha'])
            return original(root, *args)
        with mock.patch.object(worktree, 'git', side_effect=swap), self.assertRaises(runner.BridgeError):
            worktree.cleanup(str(repo), str(path), rec['branch_name'])
        self.assertEqual(git('rev-parse', ref), rec['base_sha'])
        self.assertTrue(path.is_dir())
        self.assertTrue(git('branch', '--list', rec['branch_name']))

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
                      lambda: server.execute('codex_read', dict(kind='review', cwd=str(path), since_snapshot=ref)),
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

    def test_cleanup_exclusive_lease_refuses_new_reads(self):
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
                        for kind in ('ask', 'review'):
                            with self.assertRaisesRegex(runner.BridgeError, 'leased'):
                                args = dict(kind=kind, cwd=str(cwd))
                                if kind == 'ask':
                                    args['prompt'] = 'inspect'
                                server.execute('codex_read', args)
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

    def test_worker_review_parent_lease_blocks_cleanup(self):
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
            return dict(ok=True, answer='GO')
        with mock.patch.object(runner, 'run_engine', side_effect=review):
            for cwd in (path, sub):
                self.assertTrue(test_bridge.run_job('codex_read', {'kind': 'review', 'cwd': str(cwd)})['ok'])

    def test_delta_review_digest_and_prompt_scope(self):
        _, _, rec, path = self.candidate()
        (path / 'original.txt').write_text('previous')
        snap = self.resumed(rec)
        (path / 'new').write_text('incremental')
        args = dict(cwd=str(path), since_snapshot=snap['snapshot_ref'], expected_digest=self.digest(rec), instructions='check')
        with mock.patch.object(runner, 'run_engine', return_value={'ok': True, 'answer': 'GO'}) as run:
            result = test_bridge.run_job('claude_read', dict(args, kind='review'))
        self.assertEqual(result['delta_files'], ['new'])
        self.assertEqual(result['candidate_digest'], args['expected_digest'])
        self.assertIn(snap['snapshot_sha'], run.call_args.args[1])
        self.assertFalse(run.call_args.kwargs['write'])
        for key, value in (('base', 'HEAD'), ('commit', 'abcdef0'), ('uncommitted', True)):
            with self.assertRaises(runner.BridgeError):
                server.execute('claude_read', dict(args, kind='review', **{key: value}))

    def test_delta_review_unowned_refusal_and_mutation_guard(self):
        repo, _, rec, path = self.candidate()
        snap = self.resumed(rec)
        with mock.patch.object(runner, 'run_engine', side_effect=lambda *a, **k: (
                (path / 'original.txt').write_text('mutation') and {'ok': True, 'answer': 'GO'})):
            result = test_bridge.run_job('claude_read', dict(kind='review', cwd=str(path), since_snapshot=snap['snapshot_ref']))
        self.assertFalse(result['ok'])
        self.assertTrue(result['candidate_mutated'])
        with self.assertRaises(runner.BridgeError):
            jobs.prepare_review('claude', dict(cwd=str(repo), since_snapshot=snap['snapshot_ref']))

    def test_schema_all_engines(self):
        for engine in runner.ENGINES:
            spec = next(t for t in server.TOOLS if t['name'] == engine + '_read')
            self.assertTrue(spec['annotations']['readOnlyHint'])
            props = spec['inputSchema']['properties']
            self.assertIn('1200', props['timeout_sec']['description'])
            self.assertEqual(props['timeout_sec']['maximum'], 1800)
            self.assertIn('since_snapshot', props)
            write_props = next(t for t in server.TOOLS if t['name'] == engine + '_write')['inputSchema']['properties']
            self.assertEqual(write_props['timeout_sec']['default'], 3600)
            self.assertEqual(write_props['timeout_sec']['maximum'], 7200)
            self.assertIn('resume_worktree', write_props)

    def test_write_timeout_default_and_upper_bound(self):
        repo, _ = self.repo()
        with mock.patch.object(worktree, 'uid_tmp_root', return_value=self.root), \
                mock.patch.object(worktree, 'default_worktree_root', return_value=self.root / 'trees'), \
                mock.patch.object(jobs, 'running_count', return_value=0), \
                mock.patch.object(jobs, '_launch_worker') as launch:
            receipt = server.execute('claude_write', dict(repo_path=str(repo), prompt='default timeout'))
            self.assertTrue(receipt['ok'])
            self.assertEqual(launch.call_args.args[1]['timeout_sec'], 3600)
            receipt_max = server.execute('claude_write', dict(repo_path=str(repo), prompt='max timeout', timeout_sec=7200))
            self.assertTrue(receipt_max['ok'])
            self.assertEqual(launch.call_args.args[1]['timeout_sec'], 7200)
        with mock.patch.object(worktree, 'create') as create, mock.patch.object(jobs, '_launch_worker') as launch:
            with self.assertRaises(runner.BridgeError):
                server.execute('claude_write', dict(repo_path=str(repo), prompt='too high', timeout_sec=7200.01))
            with self.assertRaises(runner.BridgeError):
                jobs.start('claude', dict(repo_path=str(repo), prompt='too high', timeout_sec=7200.01), '')
            create.assert_not_called()
            launch.assert_not_called()

    def test_start_review_fail_fast_and_no_worktrees(self):
        repo, _ = self.repo()
        with mock.patch.object(jobs, '_launch_worker') as launch, mock.patch.object(worktree, 'create') as create:
            with self.assertRaises(runner.BridgeError):
                jobs.start_review('claude', dict(cwd=str(repo), expected_digest='sha256:' + '0' * 64), '')
            launch.assert_not_called()
            create.assert_not_called()
        with mock.patch.object(jobs, 'running_count', return_value=0), mock.patch.object(jobs, '_launch_worker') as launch:
            receipt = server.execute('claude_read', dict(kind='review', cwd=str(repo), title='local'))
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
        raw = 'x' * 70000 + '\nP0\nGATE: NO-GO'
        with mock.patch.object(runner, 'run_engine', return_value={'ok': True, 'answer': raw}), \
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
        self.assertTrue(result['review'].endswith('\nP0\nGATE: NO-GO'))
        self.assertTrue(jobs.view(data)['review_truncated'])
        self.assertEqual(jobs.view(data)['review_full_chars'], len(raw))
        self.assertNotIn('review', jobs.compact_result({'ok': True, 'summary': 'task'}))

    def test_compact_review_preserves_boundaries_and_trailing_verdict(self):
        for length in (0, 65536, 65537, 100000):
            with self.subTest(length=length):
                raw = ('START' + '测' * (length - 16) + 'GATE: NO-GO') if length else ''
                result = jobs.compact_result({'review': raw})
                self.assertEqual(result['review_full_chars'], length)
                self.assertIs(result['review_truncated'], length > 65536)
                self.assertLessEqual(len(result['review']), 65536)
                if length <= 65536:
                    self.assertEqual(result['review'], raw)
                else:
                    self.assertTrue(result['review'].startswith(raw[:56000]))
                    self.assertIn('TRUNCATED %d CHARS' % (length - 64000), result['review'])
                    self.assertTrue(result['review'].endswith(raw[-8000:]))
        self.assertEqual(jobs.compact_result({'review': None})['review'], '')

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
        with mock.patch.object(jobs, '_set_launch_pending') as gate, \
                mock.patch.object(runner, 'run_engine') as run, \
                mock.patch.object(jobs, 'cli_group_state', return_value='dead'):
            jobs.review_worker(job_id, payload, threading.Event())
        gate.assert_not_called()
        run.assert_not_called()
        self.assertFalse(jobs.view(jobs.load(job_id))['ok'])

    def test_review_launch_marker_follows_digest_revalidation(self):
        _, job_id, payload = self.review_job()
        observed = []
        def digest(*args):
            observed.append(('digest', bool(jobs.load(job_id).get('launch_pending'))))
            return payload['context']['before']
        def engine(*args, **kwargs):
            observed.append(('engine', jobs.load(job_id).get('launch_pending')))
            return dict(ok=True, answer='GO')
        with mock.patch.object(worktree, 'candidate_digest', side_effect=digest), \
             mock.patch.object(runner, 'run_engine', side_effect=engine), \
             mock.patch.object(jobs, 'cli_group_state', return_value='dead'):
            jobs.review_worker(job_id, payload, threading.Event())
        self.assertEqual(observed[:2], [('digest', False), ('engine', True)])
        self.assertEqual(jobs.load(job_id)['status'], 'done')
        self.assertIs(jobs.load(job_id)['launch_pending'], False)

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
        self.assertNotIn('review', jobs.view(data))
        self.assertNotIn('summary', jobs.view(data))
        data.update(status='done', ok=True)
        data.pop('error')
        self.assertEqual(jobs.view(data)['review'], 'receipt')

    def test_nested_git_repo_inside_owned_worktree_still_leases_outer_worktree(self):
        repo, _, rec, path = self.candidate()
        nested = path / 'nested-repo'
        nested.mkdir()
        subprocess.check_call(['git', '-C', str(nested), 'init'], stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        subprocess.check_call(['git', '-C', str(nested), 'checkout', '-b', 'main'],
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        subprocess.check_call(['git', '-C', str(nested), 'config', 'user.email', 't@local'])
        subprocess.check_call(['git', '-C', str(nested), 'config', 'user.name', 'T'])
        (nested / 'file.txt').write_text('hello\n')
        subprocess.check_call(['git', '-C', str(nested), 'add', 'file.txt'])
        subprocess.check_call(['git', '-C', str(nested), 'commit', '-m', 'init'], stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        self.assertEqual(worktree.owned_worktree_path(nested), path)
        # Exclusive cleanup lease must reject direct and server review starts targeting the nested repo.
        with worktree.hold_lease(path, exclusive=True):
            with self.assertRaisesRegex(runner.BridgeError, 'leased'):
                server.execute('codex_read', {'kind': 'review', 'cwd': str(nested)})
            with self.assertRaisesRegex(runner.BridgeError, 'leased'):
                jobs.start_review('codex', {'cwd': str(nested)}, server.CONTRACT)
        # Active async review targeting the nested repo must block outer cleanup.
        def fake_launch(jid, data, payload, engine):
            data.update(worker_pid=999999, worker_identity='fixture')
            jobs.atomic(jobs.job_path(jid), data)
        with mock.patch.object(jobs, '_launch_worker', side_effect=fake_launch), \
                mock.patch.object(jobs, '_reconcile_for_dispatch', side_effect=lambda jid: jobs.load(jid)):
            started = server.execute('codex_read', {'kind': 'review', 'cwd': str(nested)})
            self.assertEqual(jobs.load(started['job_id'])['owned_worktree'], str(path))
            with self.assertRaisesRegex(runner.BridgeError, 'active or unsettled'):
                worktree.cleanup(str(repo), str(path), rec['branch_name'])
        # Review worker targeting the nested repo must also hold the outer shared lease.
        def fake_run(context, contract, **kwargs):
            with self.assertRaisesRegex(runner.BridgeError, 'leased'):
                worktree.cleanup(str(repo), str(path), rec['branch_name'])
            return dict(ok=True, review='ok')
        with mock.patch.object(jobs, 'run_review', side_effect=fake_run):
            res = test_bridge.run_job('codex_read', {'kind': 'review', 'cwd': str(nested)})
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
        # Outer exclusive lease refuses direct and server review of inner.
        with worktree.hold_lease(outer, exclusive=True):
            with self.assertRaisesRegex(runner.BridgeError, 'leased'):
                jobs.start_review('codex', {'cwd': str(inner)}, server.CONTRACT)
            with self.assertRaisesRegex(runner.BridgeError, 'leased'):
                server.execute('codex_read', {'kind': 'review', 'cwd': str(inner)})
        # Review worker for inner holds shared leases on BOTH outer and inner.
        def fake_run(context, contract, **kwargs):
            with self.assertRaisesRegex(runner.BridgeError, 'leased'):
                worktree._try_exclusive_lease(outer)
            with self.assertRaisesRegex(runner.BridgeError, 'leased'):
                worktree._try_exclusive_lease(inner.resolve())
            return dict(ok=True, review='ok')
        with mock.patch.object(jobs, 'run_review', side_effect=fake_run):
            self.assertTrue(test_bridge.run_job('codex_read', {'kind': 'review', 'cwd': str(inner)})['ok'])
        # Async review_start records all owned ancestors and review_worker holds shared leases on BOTH outer and inner.
        captured = {}
        def fake_launch(jid, data, payload, engine):
            data.update(worker_pid=999999, worker_identity='fixture')
            jobs.atomic(jobs.job_path(jid), data)
            captured.update(job_id=jid, payload=payload)
        with mock.patch.object(jobs, '_launch_worker', side_effect=fake_launch), \
                mock.patch.object(jobs, '_reconcile_for_dispatch', side_effect=lambda jid: jobs.load(jid)):
            started = server.execute('codex_read', {'kind': 'review', 'cwd': str(inner)})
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
            result = test_bridge.review_result('codex', args)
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
        if pc.IS_WINDOWS:
            self.assertEqual(launch.call_args.kwargs['creationflags'],
                             subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.CREATE_NO_WINDOW)
            self.assertTrue(launch.call_args.kwargs['stdin'].closed)
            self.assertTrue(launch.call_args.kwargs['close_fds'])
        else:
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


class MergedCleanupTests(Fixture):
    def retry_interrupted_merged_cleanup(self, failed_command):
        repo, git, rec, path = self.candidate()
        snap = self.resumed(rec)
        (path / 'original.txt').write_text('merged candidate')
        worktree.git(path, 'add', '.')
        worktree.git(path, 'commit', '-m', 'candidate')
        git('merge', '--ff-only', rec['branch_name'])
        real_git = worktree.git

        def interrupt(root, *args):
            if args[:2] == failed_command:
                raise runner.BridgeError('interrupted cleanup fixture')
            return real_git(root, *args)

        with mock.patch.object(worktree, 'git', side_effect=interrupt):
            with self.assertRaisesRegex(runner.BridgeError, 'interrupted cleanup fixture'):
                worktree.cleanup(str(repo), str(path), rec['branch_name'], merged_only=True)
        self.assertEqual(path.exists(), failed_command == ('worktree', 'remove'))
        mp = worktree.manifest_path(path)
        self.assertEqual(json.loads(mp.read_text())['state'], 'removing')
        self.assertTrue(git('branch', '--list', '--', rec['branch_name']))
        # Leave a manifest-owned snapshot for the retry to remove, alongside an unrelated ref.
        git('update-ref', snap['snapshot_ref'], snap['snapshot_sha'])
        unrelated = 'refs/ai-bridge-snap/unrelated/1'
        git('update-ref', unrelated, snap['snapshot_sha'])
        with mock.patch.object(worktree, 'git', wraps=real_git) as commands:
            result = worktree.cleanup(str(repo), str(path), rec['branch_name'], merged_only=True)
        self.assertTrue(result['cleaned'])
        self.assertEqual(result['removed_snapshot_refs'], [snap['snapshot_ref']])
        self.assertFalse(path.exists())
        self.assertEqual(git('branch', '--list', '--', rec['branch_name']), '')
        self.assertEqual(git('for-each-ref', '--format=%(refname)', 'refs/ai-bridge-snap/'), unrelated)
        self.assertEqual(json.loads(mp.read_text())['state'], 'removed')
        args = [call.args[1:] for call in commands.call_args_list]
        self.assertIn(('branch', '-d', '--', rec['branch_name']), args)
        self.assertEqual(('worktree', 'remove', str(path)) in args, failed_command == ('worktree', 'remove'))
        self.assertTrue(all('--force' not in cmd and '-D' not in cmd for cmd in args))

    def test_merged_cleanup_retries_with_registered_worktree(self):
        self.retry_interrupted_merged_cleanup(('worktree', 'remove'))

    def test_merged_cleanup_retries_after_worktree_removal(self):
        self.retry_interrupted_merged_cleanup(('branch', '-d'))

    def test_merged_cleanup_retry_refuses_dirty_unmerged_and_current_head(self):
        repo, git, rec, path = self.candidate()
        snap = self.resumed(rec)
        mp = worktree.manifest_path(path)
        record = json.loads(mp.read_text())
        record.update(state='removing', status='removing')
        worktree._write_manifest(mp, record)
        original = mp.read_bytes()
        (path / 'original.txt').write_text('dirty')
        with self.assertRaisesRegex(runner.BridgeError, 'clean working tree'):
            worktree.cleanup(str(repo), str(path), rec['branch_name'], merged_only=True)
        worktree.git(path, 'add', '.')
        worktree.git(path, 'commit', '-m', 'unmerged')
        with self.assertRaisesRegex(runner.BridgeError, 'not merged'):
            worktree.cleanup(str(repo), str(path), rec['branch_name'], merged_only=True)
        self.assertTrue(path.exists())
        worktree.git(repo, 'worktree', 'remove', str(path))
        with self.assertRaisesRegex(runner.BridgeError, 'not merged'):
            worktree.cleanup(str(repo), str(path), rec['branch_name'], merged_only=True)
        git('symbolic-ref', 'HEAD', 'refs/heads/' + rec['branch_name'])
        with self.assertRaisesRegex(runner.BridgeError, 'currently used by repo HEAD'):
            worktree.cleanup(str(repo), str(path), rec['branch_name'], merged_only=True)
        self.assertEqual(mp.read_bytes(), original)
        self.assertTrue(git('branch', '--list', '--', rec['branch_name']))
        self.assertEqual(git('rev-parse', snap['snapshot_ref']), snap['snapshot_sha'])

    def test_merged_cleanup_clean_removes_branch_and_only_owned_snapshots(self):
        repo, git, rec, path = self.candidate()
        first = self.resumed(rec)
        second = self.resumed(rec)
        unrelated = worktree.capture_snapshot(str(repo), str(path), 'other-candidate', 1)
        (path / 'original.txt').write_text('candidate change')
        worktree.git(path, 'add', '.')
        worktree.git(path, 'commit', '-m', 'candidate')
        git('merge', '--ff-only', rec['branch_name'])
        real = worktree.git
        with mock.patch.object(worktree, 'git', wraps=real) as commands:
            result = server.execute('worktree_cleanup', dict(repo_path=str(repo), worktree_path=str(path),
                branch_name=rec['branch_name'], merged_only=True))
        self.assertEqual(result, dict(ok=True, cleaned=True, merged_only=True, worktree_path=str(path),
            branch_name=rec['branch_name'], removed_snapshot_refs=[first['snapshot_ref'], second['snapshot_ref']]))
        self.assertFalse(path.exists())
        self.assertEqual(git('branch', '--list', '--', rec['branch_name']), '')
        self.assertEqual(git('for-each-ref', '--format=%(refname)', 'refs/ai-bridge-snap/'), unrelated['snapshot_ref'])
        self.assertEqual(json.loads(worktree.manifest_path(path).read_text())['state'], 'removed')
        args = [call.args[1:] for call in commands.call_args_list]
        self.assertIn(('worktree', 'remove', str(path)), args)
        self.assertIn(('branch', '-d', '--', rec['branch_name']), args)
        self.assertTrue(all('--force' not in cmd and '-D' not in cmd for cmd in args))
        self.assertIn('merged_only=True', server.LAND_CONTRACT)
        self.assertNotIn('codex_worktree_cleanup', [t['name'] for t in server.TOOLS])
        spec = next(t for t in server.TOOLS if t['name'] == 'worktree_cleanup')
        self.assertEqual(spec['inputSchema']['properties']['merged_only']['type'], 'boolean')

    def _assert_merged_cleanup_rejects_index_flag(self, flag):
        repo, git, rec, path = self.candidate()
        snap = self.resumed(rec)
        (path / 'original.txt').write_text('merged change\n')
        worktree.git(path, 'add', 'original.txt')
        worktree.git(path, 'commit', '-m', 'merged')
        git('merge', '--ff-only', rec['branch_name'])
        worktree.git(path, 'update-index', flag, 'original.txt')
        (path / 'original.txt').write_text('hidden uncommitted bytes\n')
        self.assertEqual(worktree.git(path, 'status', '--porcelain'), '')
        mp = worktree.manifest_path(path)
        before_manifest = mp.read_bytes()
        with self.assertRaisesRegex(runner.BridgeError, 'assume-unchanged or skip-worktree'):
            worktree.cleanup(str(repo), str(path), rec['branch_name'], merged_only=True)
        self.assertTrue(path.exists())
        self.assertEqual((path / 'original.txt').read_text(), 'hidden uncommitted bytes\n')
        self.assertTrue(git('branch', '--list', '--', rec['branch_name']))
        self.assertEqual(git('rev-parse', snap['snapshot_ref']), snap['snapshot_sha'])
        self.assertEqual(mp.read_bytes(), before_manifest)

    def test_merged_cleanup_rejects_assume_unchanged_hidden_edits(self):
        self._assert_merged_cleanup_rejects_index_flag('--assume-unchanged')

    def test_merged_cleanup_rejects_skip_worktree_hidden_edits(self):
        self._assert_merged_cleanup_rejects_index_flag('--skip-worktree')

    def test_merged_cleanup_dirty_unmerged_and_current_head_refused_without_mutation(self):
        repo, git, rec, path = self.candidate()
        snap = self.resumed(rec)
        mp = worktree.manifest_path(path)
        original = mp.read_bytes()
        (path / 'original.txt').write_text('dirty')
        with self.assertRaisesRegex(runner.BridgeError, 'clean|dirty'):
            worktree.cleanup(str(repo), str(path), rec['branch_name'], merged_only=True)
        worktree.git(path, 'add', '.')
        worktree.git(path, 'commit', '-m', 'unmerged')
        with self.assertRaisesRegex(runner.BridgeError, 'merged'):
            worktree.cleanup(str(repo), str(path), rec['branch_name'], merged_only=True)
        # Force the repository's symbolic HEAD identity to the candidate for this owned fixture only.
        git('symbolic-ref', 'HEAD', 'refs/heads/' + rec['branch_name'])
        with self.assertRaisesRegex(runner.BridgeError, 'HEAD|current'):
            worktree.cleanup(str(repo), str(path), rec['branch_name'], merged_only=True)
        self.assertTrue(path.exists())
        self.assertEqual(mp.read_bytes(), original)
        self.assertEqual(git('rev-parse', snap['snapshot_ref']), snap['snapshot_sha'])

    def test_merged_cleanup_ownership_busy_nested_and_symbolic_snapshot_guards(self):
        repo, git, rec, path = self.candidate()
        snap = self.resumed(rec)
        with worktree.hold_lease(path), self.assertRaisesRegex(runner.BridgeError, 'leased'):
            worktree.cleanup(str(repo), str(path), rec['branch_name'], merged_only=True)
        with mock.patch.object(jobs, 'active_job_for_worktree', return_value='busy'), \
                self.assertRaisesRegex(runner.BridgeError, 'active or unsettled'):
            worktree.cleanup(str(repo), str(path), rec['branch_name'], merged_only=True)
        with mock.patch.object(worktree, '_nested_owned_worktree', return_value=str(path / 'inner')), \
                self.assertRaisesRegex(runner.BridgeError, 'nested owned'):
            worktree.cleanup(str(repo), str(path), rec['branch_name'], merged_only=True)
        git('symbolic-ref', snap['snapshot_ref'], 'refs/heads/main')
        with self.assertRaisesRegex(runner.BridgeError, 'symbolic snapshot'):
            worktree.cleanup(str(repo), str(path), rec['branch_name'], merged_only=True)
        worktree.git(path, 'checkout', '--detach')
        with self.assertRaisesRegex(runner.BridgeError, 'branch|detached|ownership'):
            worktree.cleanup(str(repo), str(path), rec['branch_name'], merged_only=True)
        self.assertTrue(path.exists())


class ResumeScopeTests(Fixture):
    @staticmethod
    def commit_fixture(path, *, orphan=False):
        """Advance only a disposable fixture branch, optionally replacing its history."""
        worktree.git(path, 'add', '-A')
        tree = worktree.git(path, 'write-tree')
        previous = worktree.git(path, 'rev-parse', 'HEAD')
        parents = [] if orphan else ['-p', previous]
        oid = worktree.git(path, 'commit-tree', tree, *parents, '-m', 'fixture landing')
        worktree.git(path, 'update-ref', 'HEAD', oid, previous)
        return oid

    def exercise_rolled_back_landing(self, next_scope):
        repo, git = self.repo()
        allowed = ['a_mod.py', 'a_add.py', 'a_del.py', 'a_staged.py', 'b.py']
        for name in ('a_mod.py', 'a_del.py', 'a_staged.py', 'b.py'):
            (repo / name).write_text('base\n')
        base = self.commit_fixture(repo)
        with mock.patch.object(worktree, 'uid_tmp_root', return_value=self.root):
            rec = worktree.create(str(repo), worktree_root=str(self.root / 'trees'), allowed_paths=allowed)
        path = Path(rec['worktree_path'])
        candidate = dict(repo_path=str(repo), worktree_path=str(path))
        for name in ('a_mod.py', 'a_add.py', 'a_staged.py', 'b.py'):
            (path / name).write_text('initial round\n')
        (path / 'a_del.py').unlink()
        worktree.git(path, 'add', 'a_staged.py')
        snap = self.resumed(rec, allowed_paths=['b.py'])
        (path / 'b.py').write_text('resume one\n')

        def inspect_and_approve():
            result = jobs.inspect_candidate(candidate)
            self.assertTrue(result['scope_ok'])
            self.assertTrue(result['resume_scope_ok'], result['delta_out_of_scope_files'])
            self.assertEqual(result['delta_out_of_scope_files'], [])
            self.assertEqual(result['delta_out_of_scope_count'], 0)
            with mock.patch.dict(os.environ, {'AI_BRIDGE_ALLOW_FULL_ACCESS': '1'}):
                approval = jobs.approve_candidate(dict(candidate, expected_digest=result['candidate_digest'], note='GO'))
            self.assertTrue(approval['approved'])
            return result

        before = inspect_and_approve()
        landed = self.commit_fixture(path)
        git('update-ref', 'refs/heads/main', landed, base)
        git('update-ref', 'refs/heads/main', base, landed)
        self.assertEqual(git('rev-parse', 'HEAD'), base)
        objects = repo / '.git' / 'objects'
        inventory = set(objects.rglob('*'))
        after = inspect_and_approve()
        self.assertEqual(after['head_sha'], landed)
        self.assertEqual(after['content_digest'], before['content_digest'])
        self.assertNotEqual(after['candidate_digest'], before['candidate_digest'])
        self.assertCountEqual(after['delta_files'], allowed)
        for head in (None, snap['snapshot_head']):
            delta = worktree.delta_files(path, snap['snapshot_ref'], allowed_paths=['b.py'], pre_head=head)
            self.assertEqual(delta['delta_out_of_scope_files'], [])
            self.assertEqual(delta['delta_out_of_scope_count'], 0)
        self.assertEqual(set(objects.rglob('*')), inventory)

        self.resumed(rec, allowed_paths=next_scope)
        (path / 'b.py').write_text('resume two\n')
        again = inspect_and_approve()
        self.assertEqual(again['delta_files'], ['b.py'])
        self.assertEqual(again.get('resume_allowed_paths'), next_scope)

    def test_rolled_back_landing_then_narrowed_resume(self):
        self.exercise_rolled_back_landing(['b.py'])

    def test_rolled_back_landing_then_unrestricted_resume(self):
        self.exercise_rolled_back_landing(None)

    def test_stage_promotion_and_restoration_to_promoted_origin(self):
        repo, _, rec, path = self.candidate(['a.py', 'b.py'])
        candidate = dict(repo_path=str(repo), worktree_path=str(path))
        (path / 'a.py').write_text('initial')
        snap = self.resumed(rec, allowed_paths=['b.py'])
        worktree.git(path, 'add', 'a.py')
        delta = worktree.delta_files(path, snap['snapshot_ref'], allowed_paths=['b.py'])
        self.assertEqual(delta['delta_files'], ['a.py'])
        self.assertEqual(delta['delta_out_of_scope_files'], [])
        self.assertTrue(jobs.inspect_candidate(candidate)['resume_scope_ok'])
        (path / 'a.py').write_text('violation')
        self.resumed(rec, allowed_paths=['b.py'])
        self.assertFalse(jobs.inspect_candidate(candidate)['resume_scope_ok'])
        (path / 'a.py').write_text('initial')
        self.commit_fixture(path)
        self.assertTrue(jobs.inspect_candidate(candidate)['resume_scope_ok'])
        self.resumed(rec, allow_extra_rework=True, extra_rework_reason='verify historical restoration')
        self.assertTrue(jobs.inspect_candidate(candidate)['resume_scope_ok'])

    def exercise_rejected_commit(self, *, restore=False, orphan=False):
        repo, _, rec, path = self.candidate(['a.py', 'b.py'])
        candidate = dict(repo_path=str(repo), worktree_path=str(path))
        (path / 'a.py').write_text('initial')
        snap = self.resumed(rec, allowed_paths=['b.py'])
        (path / 'b.py').write_text('allowed')
        if not orphan:
            (path / 'a.py').write_text('EVIL')
        self.commit_fixture(path, orphan=orphan)
        if restore:
            (path / 'a.py').write_text('initial')
            self.commit_fixture(path)
        # An orphan root touches even the unchanged tracked fixture files.
        expected = ['.gitignore', 'a.py', 'original.txt'] if orphan else ['a.py']
        delta = worktree.delta_files(path, snap['snapshot_ref'], allowed_paths=['b.py'])
        self.assertEqual(delta['delta_out_of_scope_files'], expected)
        result = jobs.inspect_candidate(candidate)
        self.assertTrue(result['scope_ok'])
        self.assertFalse(result['resume_scope_ok'])
        self.assertEqual(result['delta_out_of_scope_files'], expected)
        with mock.patch.dict(os.environ, {'AI_BRIDGE_ALLOW_FULL_ACCESS': '1'}), \
                self.assertRaisesRegex(runner.BridgeError, 'out-of-scope edits from narrowed resume'):
            jobs.approve_candidate(dict(candidate, expected_digest=result['candidate_digest'], note='GO'))
        self.resumed(rec)
        self.assertFalse(jobs.inspect_candidate(candidate)['resume_scope_ok'])

    def test_committed_working_edit_outside_resume_scope(self):
        self.exercise_rejected_commit()

    def test_intermediate_outside_commit_then_snapshot_content(self):
        self.exercise_rejected_commit(restore=True)

    def test_non_ancestor_head_with_snapshot_content(self):
        self.exercise_rejected_commit(orphan=True)

    def test_fully_reverted_outside_commit_survives_scope_replay(self):
        repo, _, rec, path = self.candidate(['original.txt', 'b.py'])
        candidate = dict(repo_path=str(repo), worktree_path=str(path))
        tracked = path / 'original.txt'
        base = tracked.read_bytes()
        snap = self.resumed(rec, allowed_paths=['b.py'])
        tracked.write_bytes(b'EVIL\n')
        self.commit_fixture(path)
        tracked.write_bytes(base)
        self.commit_fixture(path)

        objects = repo / '.git' / 'objects'
        before = set(objects.rglob('*'))
        result = jobs.inspect_candidate(candidate)
        self.assertFalse(result['resume_scope_ok'])
        self.assertEqual(result['delta_out_of_scope_files'], ['original.txt'])
        delta = worktree.delta_files(path, snap['snapshot_ref'], allowed_paths=['b.py'])
        self.assertEqual(delta['delta_out_of_scope_files'], ['original.txt'])
        self.assertEqual(set(objects.rglob('*')), before)
        with mock.patch.dict(os.environ, {'AI_BRIDGE_ALLOW_FULL_ACCESS': '1'}), \
                self.assertRaisesRegex(runner.BridgeError, 'out-of-scope edits from narrowed resume'):
            jobs.approve_candidate(dict(candidate, expected_digest=result['candidate_digest'], note='GO'))
        self.resumed(rec)
        replay = jobs.inspect_candidate(candidate)
        self.assertFalse(replay['resume_scope_ok'])
        self.assertEqual(replay['delta_out_of_scope_files'], ['original.txt'])

    def exercise_nonignored_recreation(self, next_scope):
        repo, _, rec, path = self.candidate(['original.txt', 'b.py'])
        candidate = dict(repo_path=str(repo), worktree_path=str(path))
        tracked = path / 'original.txt'
        tracked.unlink()
        self.resumed(rec, allowed_paths=['b.py'])
        self.commit_fixture(path)
        tracked.write_text('recreated')
        result = jobs.inspect_candidate(candidate)
        self.assertFalse(result['resume_scope_ok'])
        self.assertEqual(result['delta_out_of_scope_files'], ['original.txt'])
        with mock.patch.dict(os.environ, {'AI_BRIDGE_ALLOW_FULL_ACCESS': '1'}), \
                self.assertRaisesRegex(runner.BridgeError, 'out-of-scope edits from narrowed resume'):
            jobs.approve_candidate(dict(candidate, expected_digest=result['candidate_digest'], note='GO'))

        self.resumed(rec, allowed_paths=next_scope)
        replay = jobs.inspect_candidate(candidate)
        self.assertEqual(replay.get('resume_allowed_paths'), next_scope)
        self.assertFalse(replay['resume_scope_ok'])
        self.assertEqual(replay['delta_out_of_scope_files'], ['original.txt'])

    def test_nonignored_recreation_survives_narrowed_resume(self):
        self.exercise_nonignored_recreation(['b.py'])

    def test_nonignored_recreation_survives_unrestricted_resume(self):
        self.exercise_nonignored_recreation(None)

    def exercise_ignored_recreation(self, *, staged):
        repo, _, rec, path = self.candidate(['ignored/tracked', 'b.py'])
        candidate = dict(repo_path=str(repo), worktree_path=str(path))
        tracked = path / 'ignored' / 'tracked'
        tracked.parent.mkdir()
        tracked.write_text('base')
        worktree.git(path, 'add', '-f', 'ignored/tracked')
        self.commit_fixture(path)
        if staged:
            worktree.git(path, 'rm', 'ignored/tracked')
        else:
            tracked.unlink()
        snap = self.resumed(rec, allowed_paths=['b.py'])
        self.commit_fixture(path)
        tracked.parent.mkdir(exist_ok=True)
        tracked.write_text('recreated')

        def assert_ignored():
            result = jobs.inspect_candidate(candidate)
            self.assertIn('ignored/', result['ignored_new_entries'])
            self.assertTrue(result['resume_scope_ok'])
            self.assertEqual(result['delta_out_of_scope_files'], [])

        assert_ignored()
        self.resumed(rec, allowed_paths=['b.py'])
        assert_ignored()

        worktree.git(path, 'add', '-f', 'ignored/tracked')
        result = jobs.inspect_candidate(candidate)
        self.assertFalse(result['resume_scope_ok'])
        self.assertEqual(result['delta_out_of_scope_files'], ['ignored/tracked'])
        delta = worktree.delta_files(path, snap['snapshot_ref'], allowed_paths=['b.py'])
        self.assertEqual(delta['delta_out_of_scope_files'], ['ignored/tracked'])
        self.resumed(rec, allow_extra_rework=True, extra_rework_reason='verify force-staged recreation on replay')
        replay = jobs.inspect_candidate(candidate)
        self.assertFalse(replay['resume_scope_ok'])
        self.assertEqual(replay['delta_out_of_scope_files'], ['ignored/tracked'])

    def test_ignored_recreation_after_unstaged_deletion(self):
        self.exercise_ignored_recreation(staged=False)

    def test_ignored_recreation_after_staged_deletion(self):
        self.exercise_ignored_recreation(staged=True)

    def exercise_resume_scope(self, asynchronous):
        repo, _, rec, path = self.candidate(['a.py', 'b.py'])
        (path / 'a.py').write_text('initial round')
        for outside in (False, True):
            args = dict(repo_path=str(repo), resume_worktree=str(path), expected_digest=self.digest(rec),
                        allowed_paths=['b.py'], prompt='rework')
            def run(*a, **kw):
                self.assertEqual(a[1].split('Allowed write paths: ')[1].splitlines()[0], 'b.py')
                kw['on_spawn'](999999)
                (path / ('a.py' if outside else 'b.py')).write_text('rework')
                return dict(ok=True, answer='done')
            with mock.patch.object(runner, 'run_engine', side_effect=run), \
                    mock.patch.object(jobs, 'identity', return_value='fixture'), \
                    mock.patch.object(jobs, 'cli_group_state', return_value='dead'):
                if asynchronous:
                    captured = {}
                    def launch(jid, data, payload, engine):
                        jobs.atomic(jobs.job_path(jid), data)
                        captured.update(jid=jid, payload=payload)
                    with mock.patch.object(jobs, '_launch_worker', side_effect=launch):
                        jobs.start('codex', args, '')
                    jobs.worker(captured['jid'], captured['payload'], threading.Event())
                    result = jobs.view(jobs.load(captured['jid']))
                else:
                    result = test_bridge.run_job('codex_write', args)
            self.assertEqual(result['allowed_paths'], ['a.py', 'b.py'])
            self.assertEqual(result['delta_out_of_scope_count'], int(outside))
            self.assertEqual(result['delta_out_of_scope_files'], ['a.py'] if outside else [])
            self.assertEqual(result['scope_ok'], not outside)
            manifest = json.loads(worktree.manifest_path(path).read_text())
            self.assertEqual(manifest['allowed_paths'], ['a.py', 'b.py'])
            self.assertEqual(manifest['resume_allowed_paths'], ['b.py'])
            candidate = dict(repo_path=str(repo), worktree_path=str(path))
            inspected = jobs.inspect_candidate(candidate)
            self.assertTrue(inspected['scope_ok'])
            self.assertEqual(inspected['out_of_scope_files'], [])
            self.assertEqual(inspected['out_of_scope_count'], 0)
            self.assertEqual(inspected['resume_allowed_paths'], ['b.py'])
            self.assertEqual(inspected['resume_scope_ok'], not outside)
            self.assertEqual(inspected['delta_out_of_scope_files'], ['a.py'] if outside else [])
            self.assertEqual(inspected['delta_out_of_scope_count'], int(outside))
            approval = dict(candidate, expected_digest=self.digest(rec), note='GO')
            with mock.patch.dict(os.environ, {'AI_BRIDGE_ALLOW_FULL_ACCESS': '1'}):
                if outside:
                    error = 'candidate has out-of-scope edits from narrowed resume; fix or re-resume before approval'
                    self.assertIs(result['resume_scope_ok'], False)
                    with self.assertRaisesRegex(runner.BridgeError, error):
                        jobs.approve_candidate(approval)
                    with self.assertRaisesRegex(runner.BridgeError, error):
                        jobs._verify_land_candidates(str(repo), [str(path)], [approval['expected_digest']])
                    # Second resume (narrowed OR unrestricted) without restoring a.py MUST NOT erase the violation.
                    self.resumed(rec, allowed_paths=['b.py'], allow_extra_rework=True,
                                 extra_rework_reason='test multi-resume scope persistence')
                    self.assertFalse(jobs.inspect_candidate(candidate)['resume_scope_ok'])
                    with self.assertRaisesRegex(runner.BridgeError, error):
                        jobs.approve_candidate(approval)
                    self.resumed(rec, allow_extra_rework=True,
                                 extra_rework_reason='test multi-resume scope persistence')
                    inspected2 = jobs.inspect_candidate(candidate)
                    self.assertNotIn('resume_allowed_paths', inspected2)
                    self.assertFalse(inspected2['resume_scope_ok'])
                    with self.assertRaisesRegex(runner.BridgeError, error):
                        jobs.approve_candidate(approval)
                    # Restoring a.py back to its pre-resume contents resolves the violation cleanly.
                    (path / 'a.py').write_text('initial round')
                    inspected3 = jobs.inspect_candidate(candidate)
                    self.assertTrue(inspected3['resume_scope_ok'])
                    approval['expected_digest'] = self.digest(rec)
                else:
                    self.assertIs(result['resume_scope_ok'], True)
                self.assertTrue(jobs.approve_candidate(approval)['approved'])
        manifest = json.loads(worktree.manifest_path(path).read_text())
        self.assertEqual(manifest['allowed_paths'], ['a.py', 'b.py'])
        self.assertNotIn('resume_allowed_paths', manifest)
        with self.assertRaisesRegex(runner.BridgeError, 'cannot widen'):
            self.resumed(rec, allowed_paths=['c.py'])

    def test_inconsistent_scope_metadata_fails_closed(self):
        repo, _, rec, path = self.candidate(['a.py', 'b.py'])
        self.resumed(rec, allowed_paths=['b.py'])
        (path / 'a.py').write_text('outside narrowed scope')
        mp = worktree.manifest_path(path)
        original = json.loads(mp.read_text())
        candidate = dict(repo_path=str(repo), worktree_path=str(path))
        for mutated in (
            {k: v for k, v in original.items() if k != 'resume_allowed_paths'},
            dict(original, resume_allowed_paths=['.']),
            dict(original, snapshot_scopes={}),
            dict(original, snapshot_heads={}),
        ):
            mp.write_text(json.dumps(mutated))
            with self.assertRaises(runner.BridgeError):
                jobs.inspect_candidate(candidate)
            with mock.patch.dict(os.environ, {'AI_BRIDGE_ALLOW_FULL_ACCESS': '1'}), self.assertRaises(runner.BridgeError):
                jobs.approve_candidate(dict(candidate, expected_digest=self.digest(rec), note='GO'))
        mp.write_text(json.dumps(original))

    def test_async_post_prepare_failure_rolls_back_snapshot_and_manifest_dedups_scopes(self):
        # Real post-prepare failure: inject failure on the post-prepare owned_worktree_paths lookup inside jobs.start().
        repo, git, rec, path = self.candidate(['a.py', 'b.py'])
        first = self.resumed(rec, allowed_paths=['b.py'])
        (path / 'a.py').write_text('violation')
        real_prepare = worktree.prepare_resume
        real_rollback = jobs._rollback_unused_resume
        real_owned = worktree.owned_worktree_paths
        events = []
        def track_prepare(*a, **kw):
            events.append('prepare')
            return real_prepare(*a, **kw)
        def track_rollback(*a, **kw):
            events.append('rollback')
            return real_rollback(*a, **kw)
        def fail_after_prepare(*a, **kw):
            if 'prepare' in events:
                raise runner.BridgeError('injected reread')
            return real_owned(*a, **kw)
        with mock.patch.object(worktree, 'prepare_resume', side_effect=track_prepare), \
             mock.patch.object(jobs, '_rollback_unused_resume', side_effect=track_rollback), \
             mock.patch.object(worktree, 'owned_worktree_paths', side_effect=fail_after_prepare):
            with self.assertRaisesRegex(runner.BridgeError, 'injected reread'):
                jobs.start('codex', dict(repo_path=str(repo), prompt='fix', resume_worktree=str(path),
                                         expected_digest=self.digest(rec)), '')
        self.assertEqual(events, ['prepare', 'rollback'])
        manifest = json.loads(worktree.manifest_path(path).read_text())
        self.assertEqual(manifest['snapshot_refs'], [first['snapshot_ref']])
        self.assertFalse(jobs.inspect_candidate(dict(repo_path=str(repo), worktree_path=str(path)))['resume_scope_ok'])
        # Repeated large scopes deduplicate into scope_table and stay well under MAX_STATE_BYTES.
        with mock.patch.object(worktree, 'uid_tmp_root', return_value=self.root):
            rec2 = worktree.create(str(repo), worktree_root=str(self.root / 'trees'))
        path2 = Path(rec2['worktree_path'])
        big_scope = [f'dir_{i}_' + ('ä' * 100) for i in range(64)]
        for idx in range(6):
            extra = dict(allow_extra_rework=True, extra_rework_reason='test scope dedup') if idx >= 2 else {}
            self.resumed(rec2, allowed_paths=big_scope, **extra)
        raw = worktree.manifest_path(path2).read_bytes()
        self.assertLess(len(raw), worktree.MAX_STATE_BYTES // 10)
        self.assertEqual(len(json.loads(raw)['scope_table']), 1)

    def test_chronological_multi_resume_scope_replay_and_commit_bindings(self):
        # Case 1: Narrow -> Narrow (restored) -> Unrestricted (no further change) => ACCEPT.
        repo, git, rec, path = self.candidate(['a.py', 'b.py'])
        (path / 'a.py').write_text('A')
        self.resumed(rec, allowed_paths=['b.py'])
        (path / 'a.py').write_text('B')
        self.resumed(rec, allowed_paths=['b.py'])
        (path / 'a.py').write_text('A')
        self.resumed(rec, allow_extra_rework=True, extra_rework_reason='test multi-resume scope replay')
        candidate = dict(repo_path=str(repo), worktree_path=str(path))
        self.assertTrue(jobs.inspect_candidate(candidate)['resume_scope_ok'])
        # Case 2: Narrow (A->B) -> Unrestricted (B->A) -> Unrestricted (A->C) -> Narrow (C->A) => REJECT!
        with mock.patch.object(worktree, 'uid_tmp_root', return_value=self.root):
            rec2 = worktree.create(str(repo), worktree_root=str(self.root / 'trees'), allowed_paths=['a.py', 'b.py'])
        path2 = Path(rec2['worktree_path'])
        (path2 / 'a.py').write_text('A')
        self.resumed(rec2, allowed_paths=['b.py'])
        (path2 / 'a.py').write_text('B')
        self.resumed(rec2)
        (path2 / 'a.py').write_text('A')
        self.resumed(rec2, allow_extra_rework=True, extra_rework_reason='test multi-resume scope replay')
        (path2 / 'a.py').write_text('C')
        self.resumed(rec2, allowed_paths=['b.py'], allow_extra_rework=True,
                     extra_rework_reason='test multi-resume scope replay')
        (path2 / 'a.py').write_text('A')
        cand2 = dict(repo_path=str(repo), worktree_path=str(path2))
        self.assertFalse(jobs.inspect_candidate(cand2)['resume_scope_ok'])
        with mock.patch.dict(os.environ, {'AI_BRIDGE_ALLOW_FULL_ACCESS': '1'}), self.assertRaises(runner.BridgeError):
            jobs.approve_candidate(dict(cand2, expected_digest=self.digest(rec2), note='GO'))
        # Tampering with scope_table value or snapshot_heads fails closed via canonical ID & commit binding.
        mp2 = worktree.manifest_path(path2)
        orig = json.loads(mp2.read_text())
        sid = next(iter(orig['scope_table']))
        tampered_table = dict(orig, scope_table={sid: ['a.py', 'b.py']})
        mp2.write_text(json.dumps(tampered_table))
        with self.assertRaisesRegex(runner.BridgeError, 'tampered snapshot scope table'):
            jobs.inspect_candidate(cand2)
        # Committed-only out-of-scope file c.py caught at candidate level even after inherited unrestricted resume.
        mp2.write_text(json.dumps(orig))
        (path2 / 'c.py').write_text('outside candidate scope')
        subprocess.run(['git', '-C', str(path2), 'add', 'c.py'], check=True, stdout=subprocess.DEVNULL)
        subprocess.run(['git', '-C', str(path2), '-c', 'user.name=T', '-c', 'user.email=t@t',
                        'commit', '-m', 'oos-c'], check=True, stdout=subprocess.DEVNULL)
        subprocess.run(['git', '-C', str(path2), 'rm', '-f', 'c.py'], check=True, stdout=subprocess.DEVNULL)
        self.assertIn('c.py', worktree.changed_files(str(path2), rec2['base_sha']))
        # Mutating snapshot_heads to current HEAD must fail commit-message binding verification.
        cur_head = worktree.git(path2, 'rev-parse', 'HEAD')
        tampered_head = dict(orig, snapshot_heads={k: cur_head for k in orig['snapshot_heads']})
        mp2.write_text(json.dumps(tampered_head))
        with self.assertRaisesRegex(runner.BridgeError, 'HEAD binding mismatch'):
            jobs.inspect_candidate(cand2)
        mp2.write_text(json.dumps(orig))

    def test_committed_out_of_scope_change_and_missing_index_parent_fail_closed(self):
        repo, git, rec, path = self.candidate(['a.py', 'b.py'])
        (path / 'a.py').write_text('initial round')
        snap = self.resumed(rec, allowed_paths=['b.py'])
        # Commit out-of-scope change to a.py, then restore working tree & index to pre-resume state.
        (path / 'a.py').write_text('committed outside')
        subprocess.run(['git', '-C', str(path), 'add', 'a.py'], check=True, stdout=subprocess.DEVNULL)
        subprocess.run(['git', '-C', str(path), '-c', 'user.name=T', '-c', 'user.email=t@t',
                        'commit', '-m', 'oos'], check=True, stdout=subprocess.DEVNULL)
        subprocess.run(['git', '-C', str(path), 'rm', '--cached', 'a.py'], check=True, stdout=subprocess.DEVNULL)
        (path / 'a.py').write_text('initial round')
        candidate = dict(repo_path=str(repo), worktree_path=str(path))
        inspected = jobs.inspect_candidate(candidate)
        self.assertFalse(inspected['resume_scope_ok'])
        self.assertIn('a.py', inspected['delta_out_of_scope_files'])
        # Missing index-snapshot parent must fail closed rather than silently skipping staged edits.
        with mock.patch.object(worktree, '_snapshot_index_parent', side_effect=runner.BridgeError('missing parent')):
            with self.assertRaises(runner.BridgeError):
                worktree.delta_files(str(path), snap['snapshot_ref'], allowed_paths=['b.py'])

    def test_foreign_snapshot_key_and_annotated_tag_peeling_rejected(self):
        repo, git, rec_a, path_a = self.candidate()
        with mock.patch.object(worktree, 'uid_tmp_root', return_value=self.root):
            rec_b = worktree.create(str(repo), worktree_root=str(self.root / 'trees'))
        path_b = Path(rec_b['worktree_path'])
        snap_b = self.resumed(rec_b)
        mp_a = worktree.manifest_path(path_a)
        m_a = json.loads(mp_a.read_text())
        m_b = json.loads(worktree.manifest_path(path_b).read_text())
        m_a['snapshot_key'] = m_b['snapshot_key']
        m_a['snapshot_refs'] = list(m_b['snapshot_refs'])
        m_a['snapshot_oids'] = dict(m_b['snapshot_oids'])
        m_a['snapshot_heads'] = dict(m_b['snapshot_heads'])
        m_a['snapshot_scopes'] = dict(m_b['snapshot_scopes'])
        m_a['latest_snapshot_ref'] = m_b['latest_snapshot_ref']
        mp_a.write_text(json.dumps(m_a))
        with self.assertRaisesRegex(runner.BridgeError, 'snapshot_key'):
            worktree.cleanup(str(repo), str(path_a), rec_a['branch_name'])
        self.assertEqual(git('rev-parse', snap_b['snapshot_ref']), snap_b['snapshot_sha'])
        # Annotated tag peeling to snapshot commit must be rejected by direct OID verification.
        tag_oid = git('-c', 'user.name=T', '-c', 'user.email=t@t', 'mktag', input=(
            f'object {snap_b["snapshot_sha"]}\ntype commit\ntag fake\ntagger T <t@t> 0 +0000\n\nfake\n')) if False else None
        git('-c', 'user.name=T', '-c', 'user.email=t@t', 'tag', '-a', 'snap-tag', '-m', 'ann', snap_b['snapshot_sha'])
        tag_oid = git('rev-parse', 'refs/tags/snap-tag')
        git('update-ref', snap_b['snapshot_ref'], tag_oid)
        with self.assertRaises(runner.BridgeError):
            jobs.prepare_review('codex', dict(cwd=str(path_b), since_snapshot=snap_b['snapshot_ref']))

    def test_server_narrow_resume_keeps_candidate_scope_and_checks_delta(self):
        self.exercise_resume_scope(False)

    def test_async_narrow_resume_keeps_candidate_scope_and_checks_delta(self):
        self.exercise_resume_scope(True)

    def test_rollback_of_unused_resume_restores_prior_scope(self):
        repo, _, rec, path = self.candidate(['a.py', 'b.py'])
        first = self.resumed(rec, allowed_paths=['b.py'])
        (path / 'a.py').write_text('outside narrowed scope')
        unused = self.resumed(rec)
        worktree.rollback_resume_snapshot(str(repo), str(path), unused['snapshot_ref'])
        manifest = json.loads(worktree.manifest_path(path).read_text())
        self.assertEqual(manifest['snapshot_oids'], {first['snapshot_ref']: first['snapshot_sha']})
        candidate = dict(repo_path=str(repo), worktree_path=str(path))
        self.assertFalse(jobs.inspect_candidate(candidate)['resume_scope_ok'])
        worktree.rollback_resume_snapshot(str(repo), str(path), first['snapshot_ref'])
        self.assertNotIn('resume_allowed_paths', jobs.inspect_candidate(candidate))

    def test_inspect_and_approve_reject_retargeted_resume_baseline(self):
        repo, git, rec, path = self.candidate(['a.py', 'b.py'])
        snap = self.resumed(rec, allowed_paths=['b.py'])
        git('update-ref', snap['snapshot_ref'], rec['base_sha'])
        candidate = dict(repo_path=str(repo), worktree_path=str(path))
        with self.assertRaises(runner.BridgeError):
            jobs.inspect_candidate(candidate)
        with mock.patch.dict(os.environ, {'AI_BRIDGE_ALLOW_FULL_ACCESS': '1'}), self.assertRaises(runner.BridgeError):
            jobs.approve_candidate(dict(candidate, expected_digest=self.digest(rec), note='GO'))

    def test_delta_scope_checks_raw_bytes_before_report_limit(self):
        _, _, rec, path = self.candidate()
        snap = self.resumed(rec)
        real = worktree._git_bytes
        def names(root, args, **kw):
            if 'diff-index' in args and '--cached' in args:
                return b'b.py\0bad-\xff\0'
            return real(root, args, **kw)
        with mock.patch.object(worktree, '_git_bytes', side_effect=names):
            delta = worktree.delta_files(path, snap['snapshot_ref'], limit=1, allowed_paths=['b.py'])
        self.assertEqual(delta['delta_files_count'], 2)
        self.assertEqual(delta['delta_out_of_scope_count'], 1)
        self.assertEqual(delta['delta_out_of_scope_files'], [worktree.encode_path_json(b'bad-\xff')])

    def test_narrowed_resume_detects_staged_only_out_of_scope_edit(self):
        repo, _, rec, path = self.candidate(allowed=['a.py', 'b.py'])
        (path / 'a.py').write_text('v1\n')
        (path / 'b.py').write_text('v1\n')
        worktree.git(path, 'add', 'a.py')
        # Pre-resume staged edit untouched during resume must not cause a false positive.
        snap = self.resumed(rec, allowed_paths=['b.py'])
        clean = worktree.delta_files(path, snap['snapshot_ref'], allowed_paths=['b.py'])
        self.assertEqual(clean['delta_files'], [])
        self.assertEqual(clean['delta_out_of_scope_count'], 0)
        # Stage a change in out-of-scope a.py, then restore its working-file bytes.
        (path / 'a.py').write_text('staged-tamper\n')
        worktree.git(path, 'add', 'a.py')
        (path / 'a.py').write_text('v1\n')
        delta = worktree.delta_files(path, snap['snapshot_ref'], allowed_paths=['b.py'])
        self.assertEqual(delta['delta_files'], ['a.py'])
        self.assertEqual(delta['delta_out_of_scope_files'], ['a.py'])
        self.assertEqual(delta['delta_out_of_scope_count'], 1)
        merged = {'scope_ok': True}
        jobs.add_resume_delta(merged, snap)
        self.assertFalse(merged['scope_ok'])
        self.assertEqual(merged['delta_out_of_scope_files'], ['a.py'])

    def test_absent_index_snapshot_treats_index_as_empty_not_head(self):
        repo, _, rec, path = self.candidate(allowed=['a.py', 'original.txt'])
        idx = Path(worktree.git(path, 'rev-parse', '--git-path', 'index'))
        if not idx.is_absolute():
            idx = (path / idx).resolve()
        idx.unlink()
        self.assertFalse(idx.exists())
        snap = self.resumed(rec, allowed_paths=['a.py'])
        self.assertFalse(idx.exists())
        # No-op against absent index must report zero staged deletions.
        noop = worktree.delta_files(path, snap['snapshot_ref'], allowed_paths=['a.py'])
        self.assertEqual(noop['delta_files'], [])
        self.assertEqual(noop['delta_out_of_scope_count'], 0)
        # Reconstructing the index to HEAD changes staged state and must appear in delta.
        worktree.git(path, 'read-tree', 'HEAD')
        rebuilt = worktree.delta_files(path, snap['snapshot_ref'], allowed_paths=['a.py'])
        self.assertIn('original.txt', rebuilt['delta_files'])
        self.assertIn('original.txt', rebuilt['delta_out_of_scope_files'])
        self.assertGreaterEqual(rebuilt['delta_out_of_scope_count'], 1)

    def test_r3_snapshot_history_raw_bytes_replace_objects_and_readonly_inspect(self):
        repo, git, rec, path = self.candidate(['a.py', 'b.py'])
        (path / 'a.py').write_bytes(b'edit\n')
        (path / 'b.py').write_bytes(b'ok\n')
        git('config', 'core.autocrlf', 'true')
        snap1 = self.resumed(rec, allowed_paths=['b.py'])
        # Changing raw CRLF bytes on out-of-scope file under core.autocrlf=true MUST be caught.
        (path / 'a.py').write_bytes(b'edit\r\n')
        insp = jobs.inspect_candidate(dict(repo_path=str(repo), worktree_path=str(path)))
        self.assertFalse(insp['resume_scope_ok'])
        self.assertIn('a.py', insp['delta_out_of_scope_files'])
        # Read-only candidate_inspect and delta_files MUST write zero objects into .git/objects.
        obj_dir = repo / '.git' / 'objects'
        def object_inventory():
            return sorted(str(p.relative_to(obj_dir)) for p in obj_dir.rglob('*') if p.is_file())
        (path / 'untracked_inspect_probe.txt').write_text('do not persist object\n')
        before_objs = object_inventory()
        jobs.inspect_candidate(dict(repo_path=str(repo), worktree_path=str(path)))
        worktree.delta_files(path, snap1['snapshot_ref'])
        self.assertEqual(object_inventory(), before_objs)
        (path / 'untracked_inspect_probe.txt').unlink()
        # Git replace objects must be ignored via GIT_NO_REPLACE_OBJECTS=1.
        fake_oid = subprocess.run(
            ['git', '-C', str(repo), 'commit-tree', git('rev-parse', snap1['snapshot_sha'] + '^{tree}'),
             '-m', 'AI Bridge snapshot\nhead: ' + '0' * 40 + '\nscope: none'],
            check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True).stdout.strip()
        git('update-ref', 'refs/replace/' + snap1['snapshot_sha'], fake_oid)
        self.addCleanup(lambda: subprocess.run(['git', '-C', str(repo), 'update-ref', '-d',
                                                'refs/replace/' + snap1['snapshot_sha']],
                                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL))
        worktree.verify_snapshot_history(str(path), json.loads(worktree.manifest_path(path).read_text()))
        git('update-ref', '-d', 'refs/replace/' + snap1['snapshot_sha'])
        # Restore a.py, perform unrestricted resume 2, then verify omitted history & stripped allowed_paths fail closed.
        (path / 'a.py').write_bytes(b'edit\n')
        snap2 = self.resumed(rec)
        orig_m = json.loads(worktree.manifest_path(path).read_text())
        omit_first = dict(orig_m, snapshot_refs=[snap2['snapshot_ref']],
                          snapshot_oids={snap2['snapshot_ref']: snap2['snapshot_sha']},
                          snapshot_heads={snap2['snapshot_ref']: snap2['snapshot_head']},
                          snapshot_scopes={snap2['snapshot_ref']: None}, scope_table={}, resume_count=1)
        omit_first.pop('resume_allowed_paths', None)
        empty_pos = dict(orig_m, snapshot_refs=[], snapshot_oids={}, snapshot_heads={},
                         snapshot_scopes={}, scope_table={}, latest_snapshot_ref=None, resume_count=1)
        empty_pos.pop('resume_allowed_paths', None)
        stripped_allowed = {k: v for k, v in orig_m.items() if k != 'allowed_paths'}
        for label, bad_m in (('omit-first', omit_first), ('empty-positive', empty_pos), ('strip-allowed', stripped_allowed)):
            with self.subTest(case=label), self.assertRaises(runner.BridgeError):
                worktree.verify_snapshot_history(str(path), bad_m)
        # Tampering prior snapshot binding must also block prepare_resume before capturing any new ref.
        worktree._write_manifest(worktree.manifest_path(path), stripped_allowed)
        with mock.patch.object(worktree, 'capture_snapshot', side_effect=AssertionError('must verify before capture')):
            with self.assertRaises(runner.BridgeError):
                worktree.prepare_resume(str(repo), str(path),
                                        worktree.candidate_digest(path, 'base', rec['base_sha'])['candidate_digest'])
        worktree._write_manifest(worktree.manifest_path(path), orig_m)


class ReceiptAndManifestTests(Fixture):
    def test_status_and_finish_read_receipt_pair_under_one_lock(self):
        repo, _ = self.repo()
        jid = 'f' * 32
        jobs.atomic(jobs.job_path(jid), dict(job_id=jid, engine='claude', mode='review', cwd=str(repo),
            worktree_path='', branch_name='review', changed_files_count=0, phase='thinking', status='running',
            timeout_sec=60, started_epoch=time.time(), recent_events=[], worker_pid=999999))
        attempted, finished = threading.Event(), threading.Event()
        errors = []
        def finish():
            attempted.set()
            try:
                jobs._finish(jid, dict(ok=True, review='GO'), 'done', threading.Event())
            except BaseException as exc:
                errors.append(exc)
            finally:
                finished.set()
        thread = threading.Thread(target=finish)
        view = jobs.view
        def racing_view(data):
            lock_fd = pc.open_lock_file(jobs.job_path(jid).with_suffix('.lock'))
            try:
                with self.assertRaises(BlockingIOError):
                    pc.lock_file(lock_fd, nonblocking=True)
            finally:
                os.close(lock_fd)
            thread.start()
            self.assertTrue(attempted.wait(2))
            self.assertFalse(finished.wait(.05), 'finish must wait while status reads the receipt pair')
            return view(data)
        try:
            with mock.patch.object(jobs, 'worker_state', return_value='alive'), \
                    mock.patch.object(jobs, 'view', side_effect=racing_view):
                row = jobs.status(jid)
            self.assertTrue(row['ok'])
            self.assertEqual(row['status'], 'running')
            self.assertNotIn('result_unverified', row)
        finally:
            if thread.ident:
                thread.join(5)
        self.assertFalse(thread.is_alive())
        self.assertEqual(errors, [])
        row = jobs.status(jid)
        self.assertTrue(row['ok'])
        self.assertEqual(row['status'], 'done')
        self.assertEqual(row['review'], 'GO')

    def test_review_start_builds_running_response_without_disk_view(self):
        repo, _ = self.repo()
        def launch(jid, data, payload, engine):
            # A quick worker may already have published success at dispatch return.
            jobs.atomic(jobs.job_path(jid).with_suffix('.result.json'), dict(ok=True, terminal_status='done'))
        with mock.patch.object(jobs, '_launch_worker', side_effect=launch), \
                mock.patch.object(jobs, 'view', side_effect=AssertionError('unlocked result read')):
            row = jobs.start_review('claude', dict(cwd=str(repo)), '')
        self.assertTrue(row['ok'])
        self.assertEqual(row['status'], 'running')
        self.assertEqual(row['mode'], 'review')
        self.assertEqual(row['cwd'], str(repo))

    def test_create_refuses_valid_non_dict_ancestor_manifests(self):
        repo, _ = self.repo()
        root = self.root / 'trees'
        for value in ([], None, 7, 'manifest'):
            worktree.manifest_path(root).write_text(json.dumps(value))
            with self.subTest(value=value), mock.patch.object(worktree, 'uid_tmp_root', return_value=self.root):
                with self.assertRaisesRegex(runner.BridgeError, 'corrupt ancestor ownership manifest'):
                    worktree.create(str(repo), worktree_root=str(root))
        self.assertFalse(root.exists())


class OwnedSnapshotReviewTests(Fixture):
    def test_review_never_adopts_a_retargeted_snapshot(self):
        _, git, rec, path = self.candidate()
        snap = self.resumed(rec)
        ref = snap['snapshot_ref']
        git('update-ref', ref, rec['base_sha'])
        with self.assertRaises(runner.BridgeError):
            jobs.prepare_review('claude', dict(cwd=str(path), since_snapshot=ref))

    def test_review_requires_manifest_oid_at_prepare_and_launch(self):
        _, _, rec, path = self.candidate()
        snap = self.resumed(rec)
        ref = snap['snapshot_ref']
        args = dict(cwd=str(path), since_snapshot=ref)
        context = jobs.prepare_review('claude', args)
        mp = worktree.manifest_path(path)
        manifest = json.loads(mp.read_text())
        manifest.pop('snapshot_oids', None)
        for extra in ({}, {'snapshot_oids': []}, {'snapshot_oids': {}},
                      {'snapshot_oids': {ref: None}}, {'snapshot_oids': {ref: 'A' * 40}},
                      {'snapshot_oids': {ref: rec['base_sha']}}):
            mp.write_text(json.dumps(dict(manifest, **extra)))
            with self.subTest(extra=extra), mock.patch.object(runner, 'run_engine') as run:
                with self.assertRaises(runner.BridgeError):
                    jobs.run_review(context, '')
                run.assert_not_called()
                with self.assertRaises(runner.BridgeError):
                    jobs.prepare_review('claude', args)

    def test_snapshot_review_requires_own_ref_and_root_cwd(self):
        repo, _, rec, path = self.candidate()
        (path / 'original.txt').write_text('initial edits')
        snap = self.resumed(rec)
        (path / 'new').write_text('delta')
        sub = path / 'sub'
        sub.mkdir()
        context = jobs.prepare_review('claude', dict(cwd=str(path), since_snapshot=snap['snapshot_ref'],
                                                     expected_digest=self.digest(rec)))
        self.assertEqual(context['digest_ref'], rec['base_sha'])
        self.assertEqual(context['extra']['delta_files'], ['new'])
        with self.assertRaisesRegex(runner.BridgeError, 'worktree root'):
            jobs.prepare_review('claude', dict(cwd=str(sub), since_snapshot=snap['snapshot_ref'],
                                               expected_digest=self.digest(rec)))
        for call in (lambda args: jobs.start_review('claude', args, server.CONTRACT),
                     lambda args: server.execute('claude_read', dict(args, kind='review'))):
            with self.subTest(call=call), self.assertRaisesRegex(runner.BridgeError, 'worktree root'):
                call(dict(cwd=str(sub), since_snapshot=snap['snapshot_ref']))
        with mock.patch.object(worktree, 'uid_tmp_root', return_value=self.root):
            other = worktree.create(str(repo), worktree_root=str(self.root / 'other'))
        for cwd in (repo, Path(other['worktree_path'])):
            with self.subTest(cwd=cwd), self.assertRaises(runner.BridgeError):
                jobs.prepare_review('claude', dict(cwd=str(cwd), since_snapshot=snap['snapshot_ref']))

    def test_snapshot_review_fails_closed_on_manifest_and_busy_errors(self):
        repo, _, rec, path = self.candidate()
        snap = self.resumed(rec)
        mp = worktree.manifest_path(path)
        original = mp.read_text()
        for bad in ('{', '[]', 'null', json.dumps(dict(rec, status='running')),
                    json.dumps(dict(rec, state='removed')), json.dumps(dict(rec, branch_name='ai-bridge/other')),
                    json.dumps(dict(rec, snapshot_refs=[])), json.dumps(dict(rec, repo_path=str(self.root)))):
            mp.write_text(bad)
            with self.subTest(manifest=bad), self.assertRaises(runner.BridgeError):
                jobs.prepare_review('claude', dict(cwd=str(path), since_snapshot=snap['snapshot_ref']))
        mp.write_text(original)
        with mock.patch.object(jobs, 'active_job_for_worktree', return_value='busy'), \
                mock.patch.object(jobs, '_launch_worker') as launch, \
                mock.patch.object(runner, 'run_engine') as run:
            for call in (lambda args: jobs.start_review('claude', args, server.CONTRACT),
                         lambda args: server.execute('claude_read', dict(args, kind='review'))):
                with self.assertRaisesRegex(runner.BridgeError, 'active|busy'):
                    call(dict(cwd=str(path), since_snapshot=snap['snapshot_ref']))
            launch.assert_not_called()
            run.assert_not_called()

    def test_snapshot_review_invalid_scope_metadata_is_bridge_error(self):
        _, _, rec, path = self.candidate()
        snap = self.resumed(rec)
        manifest = json.loads(worktree.manifest_path(path).read_text())
        for invalid in (dict(manifest, snapshot_refs=None), dict(manifest, base_sha=None),
                        {key: value for key, value in manifest.items() if key != 'base_sha'}):
            worktree._write_manifest(worktree.manifest_path(path), invalid)
            with self.subTest(manifest=invalid), self.assertRaises(runner.BridgeError):
                jobs.prepare_review('claude', dict(cwd=str(path), since_snapshot=snap['snapshot_ref']))

    def test_snapshot_worker_revalidates_ownership_and_excludes_itself(self):
        _, _, rec, path = self.candidate()
        snap = self.resumed(rec)
        captured = {}
        def launch(jid, data, payload, engine):
            data['worker_pid'] = 999999
            jobs.atomic(jobs.job_path(jid), data)
            captured.update(jid=jid, payload=payload)
        with mock.patch.object(jobs, '_launch_worker', side_effect=launch):
            jobs.start_review('claude', dict(cwd=str(path), since_snapshot=snap['snapshot_ref']), '')
        with mock.patch.object(jobs, '_reconcile_for_dispatch', side_effect=lambda jid: jobs.load(jid)), \
                mock.patch.object(jobs, 'cli_group_state', return_value='dead'), \
                mock.patch.object(runner, 'run_engine', return_value=dict(ok=True, answer='GO')) as run:
            jobs.review_worker(captured['jid'], captured['payload'], threading.Event())
            self.assertEqual(jobs.load(captured['jid'])['status'], 'done')
            run.assert_called_once()
        # A queued review cannot retain a snapshot after the manifest disowns it.
        with mock.patch.object(jobs, '_launch_worker', side_effect=launch):
            jobs.start_review('claude', dict(cwd=str(path), since_snapshot=snap['snapshot_ref']), '')
        record = json.loads(worktree.manifest_path(path).read_text())
        record['snapshot_refs'] = []
        worktree._write_manifest(worktree.manifest_path(path), record)
        with mock.patch.object(jobs, 'cli_group_state', return_value='dead'), \
                mock.patch.object(runner, 'run_engine') as run:
            jobs.review_worker(captured['jid'], captured['payload'], threading.Event())
            run.assert_not_called()
        self.assertEqual(jobs.load(captured['jid'])['status'], 'failed')


class CoreLeaseTests(Fixture):
    def nested_candidate(self):
        repo, git, outer_rec, outer = self.candidate()
        inner = outer / 'local' / 'ai-bridge-inner'
        inner.parent.mkdir(parents=True)
        worktree.git(repo, 'worktree', 'add', '-b', 'ai-bridge/inner', str(inner), outer_rec['base_sha'])
        rec = dict(outer_rec, worktree_path=str(inner), branch_name='ai-bridge/inner', run_id='inner')
        worktree._write_manifest(worktree.manifest_path(inner), rec)
        return repo, git, outer, rec, inner

    def test_inspect_holds_shared_ancestor_leases_without_mutation(self):
        repo, git, outer, rec, inner = self.nested_candidate()
        idx = Path(worktree.git(inner, 'rev-parse', '--git-path', 'index'))
        mp = worktree.manifest_path(inner)
        before = (idx.read_bytes(), git('show-ref'), mp.read_bytes())
        stats = worktree.stats
        def inspect(record):
            for path in (outer, inner):
                with self.assertRaisesRegex(runner.BridgeError, 'leased'):
                    with worktree.hold_lease(path, exclusive=True):
                        pass
                with worktree.hold_lease(path, nonblocking=True):
                    pass
            return stats(record)
        with mock.patch.object(worktree, 'stats', side_effect=inspect):
            self.assertTrue(jobs.inspect_candidate(dict(repo_path=str(repo), worktree_path=str(inner)))['ok'])
        self.assertEqual((idx.read_bytes(), git('show-ref'), mp.read_bytes()), before)
        for path in (outer, inner):
            with worktree.hold_lease(path, exclusive=True), mock.patch.object(worktree, 'stats') as read:
                with self.assertRaisesRegex(runner.BridgeError, 'leased'):
                    jobs.inspect_candidate(dict(repo_path=str(repo), worktree_path=str(inner)))
                read.assert_not_called()

    def test_all_candidate_readers_require_idle_status(self):
        repo, _, rec, path = self.candidate()
        rec['status'] = 'running'
        worktree._write_manifest(worktree.manifest_path(path), rec)
        with mock.patch.dict(os.environ, {'AI_BRIDGE_ALLOW_FULL_ACCESS': '1'}):
            for invoke in (
                lambda: jobs.inspect_candidate(dict(repo_path=str(repo), worktree_path=str(path))),
                lambda: jobs.approve_candidate(dict(repo_path=str(repo), worktree_path=str(path),
                    expected_digest=self.digest(rec), note='GO')),
                lambda: jobs._verify_land_candidates(str(repo), [str(path)], [self.digest(rec)]),
                lambda: self.resumed(rec)):
                with self.subTest(invoke=invoke), self.assertRaisesRegex(runner.BridgeError, 'idle'):
                    invoke()
        rec.pop('status')
        worktree._write_manifest(worktree.manifest_path(path), rec)
        self.assertTrue(jobs.inspect_candidate(dict(repo_path=str(repo), worktree_path=str(path)))['ok'])


    def test_outer_exclusive_blocks_all_inner_mutations(self):
        repo, _, outer, rec, inner = self.nested_candidate()
        digest = self.digest(rec)
        args = dict(repo_path=str(repo), resume_worktree=str(inner), expected_digest=digest, prompt='rework')
        def lease_candidates():
            streams = jobs._lease_candidates(str(repo), [str(inner)])
            for stream in streams:
                worktree.release_lease(stream)
        with mock.patch.dict(os.environ, {'AI_BRIDGE_ALLOW_FULL_ACCESS': '1'}), \
                mock.patch.object(jobs, 'running_count', return_value=0), \
                mock.patch.object(jobs, 'active_job_for_worktree', return_value=None), \
                mock.patch.object(jobs, '_launch_worker') as launch, \
                mock.patch.object(runner, 'run_engine') as run, worktree.hold_lease(outer, exclusive=True):
            for operation in (
                lambda: jobs.start('codex', args, ''),
                lambda: server.execute('codex_write', args),
                lambda: jobs.approve_candidate(dict(repo_path=str(repo), worktree_path=str(inner),
                    expected_digest=digest, note='GO')),
                lease_candidates,
                lambda: worktree.cleanup(str(repo), str(inner), rec['branch_name'])):
                with self.subTest(operation=operation), self.assertRaisesRegex(runner.BridgeError, 'leased'):
                    operation()
            launch.assert_not_called()
            run.assert_not_called()
        self.assertTrue(inner.exists())
        self.assertFalse(json.loads(worktree.manifest_path(inner).read_text()).get('snapshot_refs'))

    def test_unsettled_or_in_use_ancestor_blocks_nested_child_operations(self):
        repo, _, outer, rec, inner = self.nested_candidate()
        digest = self.digest(rec)
        args = dict(repo_path=str(repo), resume_worktree=str(inner), expected_digest=digest, prompt='rework')
        outer_mp = worktree.manifest_path(outer)
        outer_orig = json.loads(outer_mp.read_text())
        def lease_candidates():
            streams = jobs._lease_candidates(str(repo), [str(inner)])
            for stream in streams:
                worktree.release_lease(stream)
        for bad_state in ('unsettled', 'in_use'):
            worktree._write_manifest(outer_mp, dict(outer_orig, state=bad_state, status=bad_state))
            with self.subTest(state=bad_state), mock.patch.dict(os.environ, {'AI_BRIDGE_ALLOW_FULL_ACCESS': '1'}), \
                    mock.patch.object(jobs, 'running_count', return_value=0), \
                    mock.patch.object(jobs, 'active_job_for_worktree', return_value=None), \
                    mock.patch.object(jobs, '_launch_worker') as launch, \
                    mock.patch.object(runner, 'run_engine') as run:
                for operation in (
                    lambda: jobs.inspect_candidate(dict(repo_path=str(repo), worktree_path=str(inner))),
                    lambda: jobs.approve_candidate(dict(repo_path=str(repo), worktree_path=str(inner),
                        expected_digest=digest, note='GO')),
                    lambda: jobs.start('codex', args, ''),
                    lambda: server.execute('codex_write', args),
                    lease_candidates,
                    lambda: worktree.cleanup(str(repo), str(inner), rec['branch_name']),
                    lambda: jobs.start_review('claude', dict(cwd=str(inner)), server.CONTRACT),
                    lambda: server.execute('claude_read', dict(kind='review', cwd=str(inner)))):
                    with self.assertRaisesRegex(runner.BridgeError, 'not idle'):
                        operation()
                launch.assert_not_called()
                run.assert_not_called()
        worktree._write_manifest(outer_mp, outer_orig)

    def test_removing_retry_after_missing_child_dir_still_locks_and_validates_ancestor(self):
        repo, git, outer, rec, inner = self.nested_candidate()
        # Simulate interrupted cleanup: child dir already removed, branch remains, manifest state='removing'.
        worktree.git(repo, 'worktree', 'remove', '--force', str(inner))
        self.assertFalse(inner.exists())
        inner_mp = worktree.manifest_path(inner)
        worktree._write_manifest(inner_mp, dict(rec, state='removing', status='removing'))
        self.assertEqual(worktree.owned_worktree_paths(inner), [outer, inner])
        # Exclusive outer lease must still block retry even though child dir is absent.
        with worktree.hold_lease(outer, exclusive=True):
            with self.assertRaisesRegex(runner.BridgeError, 'leased'):
                worktree.cleanup(str(repo), str(inner), rec['branch_name'])
        # Unsettled outer manifest must also block retry.
        outer_mp = worktree.manifest_path(outer)
        outer_orig = json.loads(outer_mp.read_text())
        worktree._write_manifest(outer_mp, dict(outer_orig, state='unsettled', status='unsettled'))
        with self.assertRaisesRegex(runner.BridgeError, 'not idle'):
            worktree.cleanup(str(repo), str(inner), rec['branch_name'])
        self.assertTrue(git('branch', '--list', '--', rec['branch_name']))
        # Once outer is active/idle and unleased, retry finishes cleanly.
        worktree._write_manifest(outer_mp, outer_orig)
        result = worktree.cleanup(str(repo), str(inner), rec['branch_name'])
        self.assertTrue(result['cleaned'])
        self.assertEqual(git('branch', '--list', '--', rec['branch_name']), '')
        self.assertEqual(json.loads(inner_mp.read_text())['state'], 'removed')

    def test_ordinary_review_rejects_queued_writer_before_begin_run_but_allows_concurrent_reviews(self):
        repo, _, rec, path = self.candidate()
        writer_jid = '1' * 32
        jobs.atomic(jobs.job_path(writer_jid), dict(
            job_id=writer_jid, engine='codex', mode='task', worktree_path=str(path),
            owned_worktrees=[str(path)], branch_name=rec['branch_name'], status='running',
            phase='preparing', started_epoch=time.time(), timeout_sec=60, worker_pid=999999,
            recent_events=[], changed_files_count=0))
        with mock.patch.object(jobs, 'worker_state', return_value='alive'), \
                mock.patch.object(jobs, '_launch_worker') as launch, \
                mock.patch.object(runner, 'run_engine') as run:
            for call in (lambda args: jobs.start_review('claude', args, server.CONTRACT),
                         lambda args: server.execute('claude_read', dict(args, kind='review'))):
                with self.subTest(call=call), self.assertRaisesRegex(runner.BridgeError, 'active or unsettled'):
                    call(dict(cwd=str(path)))
            # Detached review_worker revalidation must also fail closed against a queued writer.
            rev_jid = '2' * 32
            jobs.atomic(jobs.job_path(rev_jid), dict(
                job_id=rev_jid, engine='claude', mode='review', cwd=str(path),
                owned_worktree=str(path), owned_worktrees=[str(path)], branch_name='review',
                status='running', phase='preparing', started_epoch=time.time(), timeout_sec=60,
                worker_pid=999999, recent_events=[], changed_files_count=0))
            jobs.review_worker(rev_jid, dict(mode='review', context={}, contract=''), threading.Event())
            self.assertEqual(jobs.load(rev_jid)['status'], 'failed')
            launch.assert_not_called()
            run.assert_not_called()
        # Replace queued writer with a concurrent read-only review: ordinary review must succeed.
        jobs.job_path(writer_jid).unlink()
        other_rev = '3' * 32
        jobs.atomic(jobs.job_path(other_rev), dict(
            job_id=other_rev, engine='claude', mode='review', cwd=str(path),
            owned_worktree=str(path), owned_worktrees=[str(path)], branch_name='review',
            status='running', phase='thinking', started_epoch=time.time(), timeout_sec=60,
            worker_pid=999999, recent_events=[], changed_files_count=0))
        with mock.patch.object(jobs, 'worker_state', return_value='alive'), \
                mock.patch.object(runner, 'run_engine', return_value=dict(ok=True, answer='GO')) as run:
            res = test_bridge.run_job('claude_read', dict(kind='review', cwd=str(path)))
            self.assertTrue(res['ok'])
            run.assert_called_once()

    def test_symlinked_and_dangling_ancestor_manifests_fail_closed(self):
        repo, _, outer, rec, inner = self.nested_candidate()
        outer_mp = worktree.manifest_path(outer)
        real_copy = self.root / 'unsettled-outer.json'
        real_copy.write_text(json.dumps(dict(json.loads(outer_mp.read_text()), state='unsettled', status='unsettled')))
        outer_mp.unlink()
        for kind, target in (('live', real_copy), ('dangling', self.root / 'missing-manifest.json')):
            with self.subTest(kind=kind):
                if outer_mp.is_symlink() or outer_mp.exists():
                    outer_mp.unlink()
                test_bridge.file_link(outer_mp, target)
                with self.assertRaisesRegex(runner.BridgeError, 'unsafe worktree ownership manifest'):
                    worktree.owned_worktree_paths(inner)
                with self.assertRaisesRegex(runner.BridgeError, 'unsafe worktree ownership manifest'):
                    worktree.cleanup(str(repo), str(inner), rec['branch_name'])
                with self.assertRaisesRegex(runner.BridgeError, 'corrupt ancestor ownership manifest'), \
                        mock.patch.object(worktree, 'uid_tmp_root', return_value=self.root):
                    worktree.create(str(repo), worktree_root=str(outer / 'local' / 'sub'))
        outer_mp.unlink(missing_ok=True)

    def test_start_land_and_verify_refuse_owned_worktree_as_repo_path(self):
        repo, _, rec, path = self.candidate()
        digest = self.digest(rec)
        nested = path / 'local' / 'nested'
        nested.mkdir(parents=True)
        worktree.git(nested, 'init')
        worktree.git(nested, 'checkout', '-b', 'main')
        worktree.git(nested, 'config', 'user.name', 'Test')
        worktree.git(nested, 'config', 'user.email', 'test@example.com')
        (nested / 'file.txt').write_text('nested\n')
        worktree.git(nested, 'add', 'file.txt')
        worktree.git(nested, 'commit', '-m', 'init')
        with mock.patch.dict(os.environ, {'AI_BRIDGE_ALLOW_FULL_ACCESS': '1'}), \
                mock.patch.object(jobs, '_launch_worker') as launch:
            for target_repo in (path, nested):
                for run_kind in ('verify', 'landing'):
                    with self.subTest(target_repo=target_repo, run_kind=run_kind):
                        args = dict(repo_path=str(target_repo), prompt='check', run_kind=run_kind)
                        if run_kind == 'landing':
                            args.update(candidate_worktrees=[str(path)], expected_digests=[digest])
                        with self.assertRaisesRegex(runner.BridgeError, 'cannot target an owned bridge worktree'):
                            jobs.start_land('codex', args, 'contract')
            launch.assert_not_called()

    def test_land_union_leases_order_dedup_and_ownership_revalidation(self):
        repo, _, outer, rec, inner = self.nested_candidate()
        real = worktree._try_exclusive_lease
        acquired = []
        def acquire(path):
            acquired.append(Path(path))
            return real(path)
        with mock.patch.object(worktree, '_try_exclusive_lease', side_effect=acquire):
            streams = jobs._lease_candidates(str(repo), [str(inner), str(outer)])
        try:
            self.assertEqual(acquired, [outer, inner])
            for path in (outer, inner):
                with self.assertRaisesRegex(runner.BridgeError, 'leased'):
                    real(path)
        finally:
            for stream in streams:
                worktree.release_lease(stream)
        with mock.patch.object(worktree, 'owned_worktree_paths', side_effect=[[outer, inner], [inner]]):
            with self.assertRaisesRegex(runner.BridgeError, 'ownership changed'):
                with worktree.hold_ancestor_leases(inner):
                    pass
        for path in (outer, inner):
            with worktree.hold_lease(path, exclusive=True):
                pass

    def test_task_and_land_publish_owned_ancestor_paths(self):
        repo, _, outer, rec, inner = self.nested_candidate()
        captured = []
        def launch(jid, data, payload, engine):
            captured.append(data)
            for path in (outer, inner):
                with self.assertRaisesRegex(runner.BridgeError, 'leased'):
                    with worktree.hold_lease(path, exclusive=True):
                        pass
        with mock.patch.object(jobs, '_launch_worker', side_effect=launch):
            jobs.start('codex', dict(repo_path=str(repo), resume_worktree=str(inner),
                expected_digest=self.digest(rec), prompt='rework'), '')
        self.assertEqual(captured[0]['owned_worktrees'], [str(outer), str(inner)])
        with mock.patch.dict(os.environ, {'AI_BRIDGE_ALLOW_FULL_ACCESS': '1'}):
            digest = self.digest(rec)
            jobs.approve_candidate(dict(repo_path=str(repo), worktree_path=str(inner), expected_digest=digest, note='GO'))
            with mock.patch.object(jobs, '_launch_worker', side_effect=launch):
                jobs.start_land('codex', dict(repo_path=str(repo), candidate_worktrees=[str(inner)],
                    expected_digests=[digest], prompt='land'), '')
        self.assertEqual(captured[1]['owned_worktrees'], [str(outer), str(inner)])

    def test_active_jobs_match_components_and_both_ancestry_directions(self):
        target = self.root / 'wt'
        inner = target / 'inner'
        sibling = self.root / 'wt2'
        jid = 'd' * 32
        jobs.atomic(jobs.job_path(jid), {})
        sources = [dict(worktree_path=str(inner)), dict(owned_worktree=str(inner)),
                   dict(owned_worktrees=[str(inner)]), dict(candidates=[dict(worktree_path=str(inner))]),
                   dict(mode='review', cwd=str(inner))]
        for status in ('running', 'unsettled', 'done'):
            for source in sources:
                data = dict(job_id=jid, status=status, **source)
                with self.subTest(status=status, source=source), \
                        mock.patch.object(jobs, '_reconcile_for_dispatch', return_value=data):
                    expected = jid if status != 'done' else None
                    self.assertEqual(jobs.active_job_for_worktree(str(target)), expected)
                    self.assertEqual(jobs.active_job_for_worktree(str(inner / 'sub')), expected)
                    self.assertIsNone(jobs.active_job_for_worktree(str(sibling)))
                    self.assertIsNone(jobs.active_job_for_worktree(str(target), exclude_job_id=jid))
        for mode in ('land', 'verify'):
            repo = self.root / 'repo'
            candidate = repo / 'local' / 'worktrees.noindex' / 'candidate'
            data = dict(job_id=jid, status='running', mode=mode, repo_path=str(repo), worktree_path=str(repo),
                        candidates=[dict(worktree_path=str(candidate))])
            with mock.patch.object(jobs, '_reconcile_for_dispatch', return_value=data):
                self.assertEqual(jobs.active_job_for_worktree(str(repo)), jid)
                self.assertEqual(jobs.active_job_for_worktree(str(candidate / 'sub')), jid)
                self.assertIsNone(jobs.active_job_for_worktree(str(candidate.with_name('sibling'))))
                data['owned_worktrees'] = [str(repo)]
                self.assertEqual(jobs.active_job_for_worktree(str(candidate.with_name('sibling'))), jid)


class AsyncReviewTests(Fixture):
    """Host-Integrator: real detached supervisors need permitted ps inspection."""
    def test_detached_review_survives_and_returns_receipt(self):
        repo, _ = self.repo()
        fake = self.root / 'fake-review'
        fake.write_text('#!/usr/bin/env python3\nimport json\nprint(json.dumps({"result":"GO"}))\n')
        fake.chmod(0o700)
        fake = test_bridge.fixture_cli(fake)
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
        fake = test_bridge.fixture_cli(fake)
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
        fake = test_bridge.fixture_cli(fake)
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
                name='claude_read', arguments=dict(kind='review', cwd=str(repo)))))
            response = json.loads(proc.stdout.readline())['result']
            receipt = response.get('structuredContent') or json.loads(response['content'][0]['text'])
            self.assertTrue(receipt['ok'], receipt)
            self.assertIn('job_id', receipt)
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

    def test_r4_missing_base_colon_repo_crlf_approval_and_readonly_paginated_inspect(self):
        # R4-1A-P1-10: Colon-containing repo root with disposable object DB.
        colon_repo = self.root / ('repo;separator;case' if pc.IS_WINDOWS else 'repo:colon:case')
        colon_repo.mkdir()
        subprocess.run(['git', 'init', '-q'], cwd=colon_repo, check=True)
        subprocess.run(['git', 'checkout', '-q', '-b', 'main'], cwd=colon_repo, check=True)
        subprocess.run(['git', 'config', 'user.email', 't@t'], cwd=colon_repo, check=True)
        subprocess.run(['git', 'config', 'user.name', 't'], cwd=colon_repo, check=True)
        (colon_repo / 'a.txt').write_text('v1\n')
        subprocess.run(['git', 'add', 'a.txt'], cwd=colon_repo, check=True)
        subprocess.run(['git', 'commit', '-q', '-m', 'init'], cwd=colon_repo, check=True)
        (colon_repo / 'a.txt').write_text('v2\n')
        with worktree._snapshot_tree_env(str(colon_repo), read_only=True) as (tree, env):
            diff_out = worktree._git_bytes(str(colon_repo),
                                           ['diff-tree', '-r', '--name-only', '--no-commit-id', '-z', 'HEAD', tree, '--'],
                                           env=env)
            self.assertEqual(diff_out, b'a.txt\x00')
        # R4-1A-P2-01: Raw manifest enforces its dedicated budget independently of MAX_DIGEST_BYTES.
        self.assertGreater(worktree.MAX_RAW_MANIFEST_BYTES, worktree.MAX_DIGEST_BYTES)
        # R4-1A-P1-03, R4-2-P1-03, R4-2-P1-04, R4-2-P1-05:
        repo, git = self.repo()
        (repo / '.gitattributes').write_bytes(b'* text=auto\n')
        git('add', '.gitattributes')
        git('commit', '-m', 'attrs')
        rec = worktree.create(str(repo))
        self.addCleanup(worktree.cleanup, str(repo), rec['worktree_path'], rec['branch_name'])
        wt = Path(rec['worktree_path'])
        base = rec['base_sha']
        git('config', 'core.autocrlf', 'true')
        # Flip the native checkout EOL under * text=auto without changing the text.
        original = (wt / 'original.txt').read_bytes()
        before = worktree.candidate_digest(str(wt), target='base', ref=base)
        (wt / 'original.txt').write_bytes(original.replace(b'\r\n', b'\n') if b'\r\n' in original
                                          else original.replace(b'\n', b'\r\n'))
        changed = worktree.candidate_digest(str(wt), target='base', ref=base)
        self.assertNotEqual(before['content_digest'], changed['content_digest'])
        self.assertNotEqual(before['candidate_digest'], changed['candidate_digest'])
        # Approval binds content_digest and rejects differing content_digest even if candidate_digest matches.
        with mock.patch.dict(os.environ, {'AI_BRIDGE_ALLOW_FULL_ACCESS': '1'}):
            jobs.approve_candidate({'repo_path': str(repo), 'worktree_path': str(wt),
                                    'expected_digest': changed['candidate_digest'], 'note': 'GO'})
            fake_mismatch = dict(changed, content_digest='sha256:' + 'f' * 64)
            with mock.patch.object(worktree, 'candidate_digest', return_value=fake_mismatch):
                with self.assertRaisesRegex(runner.BridgeError, 'approval receipt does not match the current candidate snapshot'):
                    jobs._verify_land_candidates(str(repo), [str(wt)], [changed['candidate_digest']])
        # Missing base_sha in snapshot manifest fails closed.
        worktree.prepare_resume(str(repo), str(wt), changed['candidate_digest'])
        bad_m = json.loads(worktree.manifest_path(wt).read_text())
        bad_m.pop('base_sha')
        with self.assertRaisesRegex(runner.BridgeError, 'base_sha'):
            worktree.verify_snapshot_history(str(wt), bad_m)
        # Read-only candidate_inspect never reconciles unrelated stale jobs and paginates all inventories.
        other = self.root / 'other-unrelated'
        other.mkdir()
        jid = '4' * 32
        stale = dict(job_id=jid, engine='codex', status='running', phase='running',
                     model='gpt-6.1-sol', reasoning_effort='high', started_at='2026-12-12T00:00:00Z',
                     repo_path=str(other), worktree_path=str(other), branch_name='other', base_sha=base,
                     worker_pid=999998, worker_identity='dead-ident', started_epoch=1.0, updated_at=1.0,
                     recent_events=[], changed_files_count=0)
        jobs.atomic(jobs.job_path(jid), stale)
        before_raw = jobs.job_path(jid).read_bytes()
        (wt / 'p1.txt').write_text('1')
        (wt / 'p2.txt').write_text('2')
        with mock.patch.object(jobs, 'reconcile', side_effect=AssertionError('reconcile forbidden')), \
             mock.patch.object(jobs.os, 'kill', side_effect=AssertionError('kill forbidden')):
            page0 = jobs.inspect_candidate({'repo_path': str(repo), 'worktree_path': str(wt), 'list_offset': 0, 'list_limit': 1})
            page1 = jobs.inspect_candidate({'repo_path': str(repo), 'worktree_path': str(wt), 'list_offset': 1, 'list_limit': 1})
        self.assertEqual(jobs.job_path(jid).read_bytes(), before_raw)
        jobs.job_path(jid).unlink()
        self.assertTrue(page0['ok'])
        self.assertEqual(page0['changed_files_count'], 3)
        self.assertEqual(len(page0['changed_files']), 1)
        self.assertIs(page0.get('changed_files_truncated'), True)
        self.assertNotEqual(page0['changed_files'], page1['changed_files'])
        self.assertEqual(page0['delta_files_count'], 2)
        self.assertEqual(len(page0['delta_files']), 1)
        self.assertIs(page0.get('delta_files_truncated'), True)
        self.assertNotEqual(page0['delta_files'], page1['delta_files'])

    def test_r5_raw_scope_empty_base_land_recheck_zero_write_and_historical_inspect(self):
        repo, git = self.repo()
        (repo / '.gitignore').write_text('local/\n*.tmp\n', encoding='utf-8')
        (repo / '.gitattributes').write_bytes(b'* text=auto\n')
        (repo / 'src').mkdir()
        (repo / 'src' / 'a.py').write_bytes(b'x = 1\n')
        (repo / 'outside.txt').write_bytes(b'line1\nline2\n')
        git('add', '-A')
        git('commit', '-m', 'r5-init')
        # R5-1A-P1-01 & R5-2-P1-02: Raw EOL drift under * text=auto appears in scope_ok=False.
        rec = worktree.create(str(repo), 'main', 'ai-bridge/r5-crlf', allowed_paths=['src'])
        self.addCleanup(worktree.cleanup, str(repo), rec['worktree_path'], rec['branch_name'])
        wt = Path(rec['worktree_path'])
        original = (wt / 'outside.txt').read_bytes()
        (wt / 'outside.txt').write_bytes(original.replace(b'\r\n', b'\n') if b'\r\n' in original
                                         else original.replace(b'\n', b'\r\n'))
        st = worktree.stats(rec)
        self.assertIn('outside.txt', st['changed_files'])
        self.assertIn('outside.txt', st['out_of_scope_files'])
        self.assertIs(st['scope_ok'], False)
        insp = server.execute('candidate_inspect', {'repo_path': str(repo), 'worktree_path': str(wt)})
        self.assertIn('outside.txt', insp['changed_files'])
        self.assertIs(insp['scope_ok'], False)
        # Restore outside.txt and verify R5-1A-P1-04 (corrupt base_sha with empty snapshot_refs fails closed).
        (wt / 'outside.txt').write_bytes(original)
        mpath = worktree.manifest_path(str(wt))
        orig_m = json.loads(mpath.read_text(encoding='utf-8'))
        bad_m = dict(orig_m, base_sha='not-a-sha', snapshot_refs=[])
        mpath.write_text(json.dumps(bad_m), encoding='utf-8')
        try:
            with self.assertRaises(runner.BridgeError):
                worktree.owned_manifest(str(repo), str(wt))
            with self.assertRaises(runner.BridgeError):
                worktree.verify_snapshot_history(str(repo), bad_m)
        finally:
            mpath.write_text(json.dumps(orig_m), encoding='utf-8')
        # R5-2-P1-04 & R5-1A-P2-06: Strictly zero-write candidate_inspect on valid & rejected candidates.
        (wt / 'src' / 'a.py').write_bytes(b'x = 2\n')
        real_open = os.open
        def forbid_write_open(path, flags, *a, **kw):
            if os.fspath(path) != os.devnull and (flags & (os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC | os.O_APPEND)):
                raise AssertionError(f'Write open forbidden during candidate_inspect: {path!r} flags={flags}')
            return real_open(path, flags, *a, **kw)
        logs_before = set((runner.STATE / 'logs').iterdir()) if (runner.STATE / 'logs').exists() else set()
        with mock.patch('os.open', side_effect=forbid_write_open), \
             mock.patch('os.mkdir', side_effect=AssertionError('mkdir forbidden')), \
             mock.patch('os.makedirs', side_effect=AssertionError('makedirs forbidden')), \
             mock.patch('os.chmod', side_effect=AssertionError('chmod forbidden')):
            ro_ok = server.execute('candidate_inspect', {'repo_path': str(repo), 'worktree_path': str(wt)})
            self.assertTrue(ro_ok['ok'])
            with self.assertRaises(runner.BridgeError):
                server.execute('candidate_inspect', {'repo_path': str(repo), 'worktree_path': str(repo)})
        logs_after = set((runner.STATE / 'logs').iterdir()) if (runner.STATE / 'logs').exists() else set()
        self.assertEqual(logs_before, logs_after)
        # R5-1A-P2-02 & R6-2-P1-02: Default unpaginated ignored cap is 20; explicit list_offset=0 returns 200 (no 20..199 gap).
        for i in range(250):
            (wt / f'ign-{i:03d}.tmp').write_text('x')
        unpaged = server.execute('candidate_inspect', {'repo_path': str(repo), 'worktree_path': str(wt)})
        self.assertEqual(len(unpaged['ignored_new_entries']), 20)
        self.assertEqual(unpaged['ignored_new_count'], 250)
        page0 = server.execute('candidate_inspect', {'repo_path': str(repo), 'worktree_path': str(wt), 'list_offset': 0})
        self.assertEqual(page0['list_offset'], 0)
        self.assertEqual(page0['list_limit'], worktree.MAX_REPORTED_FILES)
        self.assertEqual(len(page0['ignored_new_entries']), 200)
        page1 = server.execute('candidate_inspect', {'repo_path': str(repo), 'worktree_path': str(wt), 'list_offset': 200})
        self.assertEqual(page1['list_limit'], worktree.MAX_REPORTED_FILES)
        self.assertEqual(len(page1['ignored_new_entries']), 50)
        self.assertEqual(len(set(page0['ignored_new_entries']) | set(page1['ignored_new_entries'])), 250)
        # R5-2-P2-01, R6-1A-P1-01 & R6-2-P1-01: Strictly zero-write inspection AFTER 2 resume snapshots (ordinary & since_snapshot).
        resumed1 = worktree.prepare_resume(str(repo), str(wt), expected_digest=unpaged['candidate_digest'])
        snap1 = resumed1['snapshot_ref']
        resumed1['resume_allowed_paths'] = ['src']
        res_delta = {'ok': True, 'delta_out_of_scope_files_truncated': True}
        jobs.add_resume_delta(res_delta, resumed1)
        self.assertTrue(res_delta.get('resume_scope_ok'))
        self.assertNotIn('delta_out_of_scope_files_truncated', res_delta)
        (wt / 'src' / 'a.py').write_bytes(b'x = 3\n')
        mid = server.execute('candidate_inspect', {'repo_path': str(repo), 'worktree_path': str(wt)})
        resumed2 = worktree.prepare_resume(str(repo), str(wt), expected_digest=mid['candidate_digest'])
        snap2 = resumed2['snapshot_ref']
        self.assertNotEqual(snap1, snap2)
        (wt / 'src' / 'a.py').write_bytes(b'x = 4\n')
        with mock.patch('os.open', side_effect=forbid_write_open), \
             mock.patch('os.mkdir', side_effect=AssertionError('mkdir forbidden')), \
             mock.patch('os.makedirs', side_effect=AssertionError('makedirs forbidden')), \
             mock.patch('os.chmod', side_effect=AssertionError('chmod forbidden')), \
             mock.patch('tempfile.mkdtemp', side_effect=AssertionError('mkdtemp forbidden')):
            ro_resumed = server.execute('candidate_inspect', {'repo_path': str(repo), 'worktree_path': str(wt)})
            self.assertTrue(ro_resumed['ok'])
            self.assertIn('src/a.py', ro_resumed['delta_files'])
            hist = server.execute('candidate_inspect', {
                'repo_path': str(repo), 'worktree_path': str(wt), 'since_snapshot': snap1,
                'list_offset': 0, 'list_limit': 10,
            })
            self.assertEqual(hist['since_snapshot'], snap1)
            self.assertIn('src/a.py', hist['delta_files'])
        # R5-1A-P1-06: start_land persists content_digest and land_worker blocks post-dispatch mutation before engine spawn.
        insp_land = server.execute('candidate_inspect', {'repo_path': str(repo), 'worktree_path': str(wt)})
        captured = {}
        def fake_launch(job_id, data, payload, engine):
            data['worker_pid'] = os.getpid()
            data['worker_identity'] = jobs.identity(os.getpid())
            jobs.atomic(jobs.job_path(job_id), data)
            captured['payload'] = payload
        with mock.patch.dict(os.environ, {'AI_BRIDGE_ALLOW_FULL_ACCESS': '1'}):
            jobs.approve_candidate({
                'repo_path': str(repo), 'worktree_path': str(wt),
                'branch_name': rec['branch_name'], 'expected_digest': insp_land['candidate_digest'],
                'reviewed_by': 'codex', 'second_review_by': 'none', 'note': 'GO',
            })
            with mock.patch.object(jobs, '_launch_worker', side_effect=fake_launch):
                launched = jobs.start_land('codex', {
                    'repo_path': str(repo), 'target_branch': 'main',
                    'candidate_worktrees': [str(wt)], 'expected_digests': [insp_land['candidate_digest']],
                    'prompt': 'merge', 'remote_actions': [],
                }, server.LAND_CONTRACT)
            jid = launched['job_id']
            self.assertEqual(jobs.load(jid)['candidates'][0].get('content_digest'), insp_land['content_digest'])
            (wt / 'src' / 'a.py').write_bytes(b'x = 5\n')
            with mock.patch.object(runner, 'codex_exec', side_effect=AssertionError('engine must not run')):
                jobs.land_worker(jid, captured['payload'], threading.Event())
            lstat = jobs.status(jid, wait_sec=0)
            self.assertEqual(lstat['status'], 'failed')
            self.assertIs(lstat['ok'], False)
            self.assertIn('drifted', lstat.get('error', '').lower())
        # R5-1A-P2-03 & R5-2-P2-02: Sibling worker under repo/local/worktrees.noindex/B never blocks inspect of sibling A.
        in_repo_root = str(repo / 'local' / 'worktrees.noindex')
        wt_a = worktree.create(str(repo), 'main', 'ai-bridge/r5-sib-a', worktree_root=in_repo_root)
        wt_b = worktree.create(str(repo), 'main', 'ai-bridge/r5-sib-b', worktree_root=in_repo_root)
        self.addCleanup(worktree.cleanup, str(repo), wt_a['worktree_path'], wt_a['branch_name'])
        self.addCleanup(worktree.cleanup, str(repo), wt_b['worktree_path'], wt_b['branch_name'])
        sjid = 'd' * 32
        jobs.atomic(jobs.job_path(sjid), {
            'job_id': sjid, 'engine': 'codex', 'mode': 'task', 'status': 'running',
            'repo_path': str(repo), 'cwd': wt_b['worktree_path'],
            'worktree_path': wt_b['worktree_path'], 'worker_pid': os.getpid(),
            'worker_identity': jobs.identity(os.getpid()), 'recent_events': [], 'started_at': time.time(),
        })
        self.addCleanup(lambda: jobs.job_path(sjid).unlink() if jobs.job_path(sjid).exists() else None)
        self.assertTrue(server.execute('candidate_inspect', {'repo_path': str(repo), 'worktree_path': wt_a['worktree_path']})['ok'])
        with self.assertRaises(runner.BridgeError):
            server.execute('candidate_inspect', {'repo_path': str(repo), 'worktree_path': wt_b['worktree_path']})

    def test_r6_landing_concurrency_branch_cancel_lease_and_oserror_guards(self):
        repo, git = self.repo()
        (repo / 'src').mkdir(exist_ok=True)
        (repo / 'src' / 'a.py').write_bytes(b'x = 1\n')
        (repo / 'src' / 'b.py').write_bytes(b'y = 1\n')
        git('add', 'src/a.py', 'src/b.py')
        git('commit', '-m', 'add a and b')
        rec_a = worktree.create(str(repo), 'main', 'ai-bridge/r6-cand-a', allowed_paths=['src/a.py'])
        rec_b = worktree.create(str(repo), 'main', 'ai-bridge/r6-cand-b', allowed_paths=['src/b.py'])
        self.addCleanup(worktree.cleanup, str(repo), rec_a['worktree_path'], rec_a['branch_name'])
        self.addCleanup(worktree.cleanup, str(repo), rec_b['worktree_path'], rec_b['branch_name'])
        wt_a, wt_b = Path(rec_a['worktree_path']), Path(rec_b['worktree_path'])
        (wt_a / 'src' / 'a.py').write_bytes(b'x = 10\n')
        (wt_b / 'src' / 'b.py').write_bytes(b'y = 20\n')
        st_a = worktree.stats(rec_a)
        st_b = worktree.stats(rec_b)

        # R6-1A-P2-03: Read-only hold_lease uses O_NONBLOCK.
        if not pc.IS_WINDOWS:
            real_open = os.open
            seen_flags = []
            def spy_open(path, flags, *a, **kw):
                if str(path).endswith('.lease.lock'):
                    seen_flags.append(flags)
                return real_open(path, flags, *a, **kw)
            with mock.patch('os.open', side_effect=spy_open):
                with worktree.hold_lease(str(wt_a), exclusive=False, readonly=True):
                    pass
            self.assertTrue(seen_flags and all(f & os.O_NONBLOCK for f in seen_flags))

        else:
            with mock.patch.object(pc, 'open_lock_file', wraps=pc.open_lock_file) as opened:
                with worktree.hold_lease(str(wt_a), exclusive=False, readonly=True):
                    pass
            opened.assert_called_once_with(worktree.lease_path(wt_a, create=False), readonly=True, create=False)
        # R6-1A-P2-04: Companion lease open failure during create cleans up creating manifest.
        real_lock = pc.open_lock_file
        def fail_lease(path, *a, **kw):
            if str(path).endswith('.lease.lock'):
                raise OSError('lease boom')
            return real_lock(path, *a, **kw)
        with mock.patch.object(pc, 'open_lock_file', side_effect=fail_lease):
            with self.assertRaises(OSError):
                worktree.create(str(repo), 'main', 'ai-bridge/r6-lease-fail')
        creating = [p for p in (runner.STATE / 'worktrees').glob('*.json')
                    if json.loads(p.read_text()).get('state') == 'creating']
        self.assertEqual(creating, [])

        # R6-1A-P2-01: Non-BridgeError pre-spawn OSError in sync review clears launch_pending.
        with mock.patch.object(runner, 'codex_review_exec', side_effect=OSError('spawn failed')):
            with self.assertRaises(OSError):
                test_bridge.review_result('codex', {'cwd': str(repo), 'uncommitted': True})
        self.assertIsNone(jobs.active_job_for_worktree(str(repo)))
        sr_dir = runner.STATE / 'sync-reviews'
        self.assertEqual(list(sr_dir.iterdir()) if sr_dir.exists() else [], [])

        cands = [
            {'worktree_path': str(wt_a), 'branch_name': rec_a['branch_name'], 'base_sha': rec_a['base_sha'],
             'candidate_digest': st_a['candidate_digest'], 'content_digest': st_a['content_digest']},
            {'worktree_path': str(wt_b), 'branch_name': rec_b['branch_name'], 'base_sha': rec_b['base_sha'],
             'candidate_digest': st_b['candidate_digest'], 'content_digest': st_b['content_digest']},
        ]
        def _seed_land(jid, clist, branch='main', timeout_sec=60):
            jobs.atomic(jobs.job_path(jid), {
                'job_id': jid, 'engine': 'codex', 'mode': 'land', 'run_kind': 'landing',
                'status': 'running', 'phase': 'preparing', 'repo_path': str(repo), 'cwd': str(repo),
                'worktree_path': '', 'branch_name': branch, 'changed_files_count': 0,
                'worker_pid': os.getpid(), 'worker_identity': jobs.identity(os.getpid()),
                'started_epoch': time.time(), 'started_at': '2026-12-12T00:00:00+00:00',
                'updated_at': time.time(), 'timeout_sec': timeout_sec,
                'model': 'gpt-6.1-sol', 'reasoning_effort': 'high',
                'recent_events': [], 'candidates': clist,
            })
            return {'job_id': jid, 'engine': 'codex', 'mode': 'land', 'run_kind': 'landing',
                    'repo_path': str(repo), 'prompt': 'land', 'timeout_sec': timeout_sec,
                    'candidates': clist, 'authorized_actions': []}

        # R6-1A-P1-06: Bidirectional overlap prevention between repo-root review and landing.
        jid_act = '1' * 32
        _seed_land(jid_act, cands)
        try:
            with mock.patch.object(runner, 'codex_review_exec', side_effect=AssertionError('review must not run')):
                with self.assertRaisesRegex(runner.BridgeError, 'active or unsettled job'):
                    server.execute('codex_read', {'kind': 'review', 'cwd': str(repo), 'uncommitted': True})
        finally:
            jobs.job_path(jid_act).unlink()
        # R7-1A-P2-06: Track engine calls explicitly (never rely on AssertionError caught by worker's broad except).
        engine_calls = []
        def spy_engine(*a, **kw):
            engine_calls.append((a, kw))
            return {'ok': True, 'answer': 'unexpected'}

        jid_ov = '2' * 32
        p_ov = _seed_land(jid_ov, cands)
        with jobs.active_sync_review(str(repo), 'codex'), \
             mock.patch.object(runner, 'run_engine', side_effect=spy_engine):
            jobs.land_worker(jid_ov, p_ov, threading.Event())
        self.assertEqual(engine_calls, [])
        self.assertIn('conflicting active job', jobs.status(jid_ov, wait_sec=0).get('error', ''))

        # R6-1A-P2-02: Empty candidates and missing content_digest fail before engine spawn.
        for jid, clist, pat in (
            ('3' * 32, [], 'missing landing candidate inventory'),
            ('4' * 32, [{k: v for k, v in cands[0].items() if k != 'content_digest'}], 'missing candidate content_digest'),
        ):
            pl = _seed_land(jid, clist)
            with mock.patch.object(runner, 'run_engine', side_effect=spy_engine):
                jobs.land_worker(jid, pl, threading.Event())
            st = jobs.status(jid, wait_sec=0)
            self.assertEqual(engine_calls, [])
            self.assertIs(st['ok'], False)
            self.assertIn(pat, st.get('error', ''))

        # R6-1A-P1-05: Post-dispatch drift, branch switch, and target branch switch caught under exclusive leases.
        real_snap = jobs._candidate_snapshot
        jid_d = '5' * 32
        p_d = _seed_land(jid_d, cands)
        (wt_a / 'src' / 'a.py').write_bytes(b'x = 999\n')
        try:
            with mock.patch.object(runner, 'run_engine', side_effect=spy_engine):
                jobs.land_worker(jid_d, p_d, threading.Event())
            self.assertEqual(engine_calls, [])
            self.assertIn('drifted', jobs.status(jid_d, wait_sec=0).get('error', ''))
        finally:
            (wt_a / 'src' / 'a.py').write_bytes(b'x = 10\n')

        jid_sw = '6' * 32
        p_sw = _seed_land(jid_sw, cands)
        subprocess.run(['git', 'checkout', '-b', 'r6-sneaky'], cwd=wt_a, check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        try:
            with mock.patch.object(runner, 'run_engine', side_effect=spy_engine):
                jobs.land_worker(jid_sw, p_sw, threading.Event())
            self.assertEqual(engine_calls, [])
            self.assertIs(jobs.status(jid_sw, wait_sec=0)['ok'], False)
        finally:
            subprocess.run(['git', 'checkout', rec_a['branch_name']], cwd=wt_a, check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
            subprocess.run(['git', 'branch', '-D', 'r6-sneaky'], cwd=wt_a, stdout=subprocess.PIPE, stderr=subprocess.PIPE)

        subprocess.run(['git', 'checkout', '-b', 'r6-other-target'], cwd=repo, check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        try:
            jid_tb = '7' * 32
            p_tb = _seed_land(jid_tb, cands, branch='main')
            with mock.patch.object(runner, 'run_engine', side_effect=spy_engine):
                jobs.land_worker(jid_tb, p_tb, threading.Event())
            self.assertEqual(engine_calls, [])
            self.assertIn('branch changed', jobs.status(jid_tb, wait_sec=0).get('error', ''))
        finally:
            subprocess.run(['git', 'checkout', 'main'], cwd=repo, check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
            subprocess.run(['git', 'branch', '-D', 'r6-other-target'], cwd=repo, stdout=subprocess.PIPE, stderr=subprocess.PIPE)

        # R6-1A-P1-07: Cancelled or expired landing job never spawns full-access engine.
        jid_c = '8' * 32
        p_c = _seed_land(jid_c, cands)
        def mark_cancel(wt, rec, *a, **kw):
            d = jobs.load(jid_c)
            d['cancel_requested'] = True
            jobs.atomic(jobs.job_path(jid_c), d)
            return real_snap(wt, rec, *a, **kw)
        with mock.patch.object(jobs, '_candidate_snapshot', side_effect=mark_cancel), \
             mock.patch.object(runner, 'run_engine', side_effect=spy_engine):
            jobs.land_worker(jid_c, p_c, threading.Event())
        self.assertEqual(engine_calls, [])
        self.assertEqual(jobs.status(jid_c, wait_sec=0)['status'], 'cancelled')

        jid_e = '9' * 32
        p_e = _seed_land(jid_e, cands, timeout_sec=1)
        real_mono = time.monotonic
        ticks = [0]
        def fast_expire():
            ticks[0] += 1
            return real_mono() + (1000.0 if ticks[0] > 1 else 0.0)
        with mock.patch('time.monotonic', side_effect=fast_expire), \
             mock.patch.object(runner, 'run_engine', side_effect=spy_engine):
            jobs.land_worker(jid_e, p_e, threading.Event())
        self.assertEqual(engine_calls, [])
        self.assertEqual(jobs.status(jid_e, wait_sec=0)['status'], 'timed_out')

    def test_r7_chmod_subdir_exclusion_branch_switch_expiry_and_null_schema(self):
        repo, git = self.repo()
        (repo / 'src').mkdir(exist_ok=True)
        (repo / 'src' / 'a.py').write_bytes(b'x = 1\n')
        os.chmod(repo / 'src' / 'a.py', 0o755)
        (repo / 'src' / 'b.py').write_bytes(b'y = 1\n')
        git('add', 'src/a.py', 'src/b.py')
        if pc.IS_WINDOWS:
            git('update-index', '--chmod=+x', 'src/a.py')
        git('commit', '-m', 'r7 init')
        # R7-2-P2-02: Explicit null/bool integer pagination arguments rejected by server.validate.
        spec = next(t for t in server.TOOLS if t['name'] == 'candidate_inspect')
        for bad_args in (
            {'repo_path': str(repo), 'worktree_path': str(repo), 'list_limit': None},
            {'repo_path': str(repo), 'worktree_path': str(repo), 'list_offset': None},
            {'repo_path': str(repo), 'worktree_path': str(repo), 'list_limit': True},
        ):
            with self.assertRaises(runner.BridgeError):
                server.validate(spec, bad_args)
        # R7-1A-P1-06: 0755 -> 0655 owner-execute change detected in delta_files & narrowed resume scope.
        rec_a = worktree.create(str(repo), 'main', 'ai-bridge/r7-a', allowed_paths=['src/a.py', 'src/b.py'])
        rec_b = worktree.create(str(repo), 'main', 'ai-bridge/r7-b', allowed_paths=['src/b.py'])
        self.addCleanup(worktree.cleanup, str(repo), rec_a['worktree_path'], rec_a['branch_name'])
        self.addCleanup(worktree.cleanup, str(repo), rec_b['worktree_path'], rec_b['branch_name'])
        wt_a, wt_b = Path(rec_a['worktree_path']), Path(rec_b['worktree_path'])
        worktree.prepare_resume(str(repo), str(wt_a), worktree.stats(rec_a)['candidate_digest'], allowed_paths=['src/b.py'])
        if pc.IS_WINDOWS:
            worktree.git(wt_a, 'update-index', '--chmod=-x', 'src/a.py')
        else:
            os.chmod(wt_a / 'src' / 'a.py', 0o655)
        insp = jobs.inspect_candidate({'repo_path': str(repo), 'worktree_path': str(wt_a)})
        self.assertIn('src/a.py', insp['delta_files'])
        self.assertEqual(insp['delta_out_of_scope_count'], 1)
        self.assertIs(insp['resume_scope_ok'], False)
        if pc.IS_WINDOWS:
            worktree.git(wt_a, 'update-index', '--chmod=+x', 'src/a.py')
        else:
            os.chmod(wt_a / 'src' / 'a.py', 0o755)
        # R7-1A-P1-05: Unowned /repo/src review blocked while landing job runs on /repo.
        jid_l = 'a' * 32
        jobs.atomic(jobs.job_path(jid_l), {
            'job_id': jid_l, 'engine': 'codex', 'mode': 'land', 'run_kind': 'landing',
            'status': 'running', 'phase': 'running', 'repo_path': str(repo), 'cwd': str(repo),
            'worktree_path': str(repo), 'branch_name': 'main', 'changed_files_count': 0,
            'worker_pid': os.getpid(), 'worker_identity': jobs.identity(os.getpid()),
            'started_epoch': time.time(), 'started_at': '2026-12-12T00:00:00+00:00',
            'updated_at': time.time(), 'timeout_sec': 60, 'model': 'gpt-6.1-sol', 'reasoning_effort': 'high',
            'recent_events': [],
        })
        try:
            with mock.patch.object(runner, 'codex_review_exec', side_effect=AssertionError('must not run')):
                with self.assertRaisesRegex(runner.BridgeError, 'active or unsettled job'):
                    server.execute('codex_read', {'kind': 'review', 'cwd': str(repo / 'src'), 'uncommitted': True})
        finally:
            jobs.job_path(jid_l).unlink()
        # R7-1A-P2-01: OSError during mark_launch_pending leaves zero unsettled sync reviews.
        orig_atomic = jobs.atomic
        sr_writes = [0]
        def fail_pending_write(p, d):
            if 'sync-reviews' in str(p):
                sr_writes[0] += 1
                if sr_writes[0] == 2:
                    raise OSError('disk full on pending')
            return orig_atomic(p, d)
        with mock.patch.object(jobs, 'atomic', side_effect=fail_pending_write), \
             mock.patch.object(runner, 'codex_review_exec', side_effect=AssertionError('must not run')):
            with self.assertRaises(OSError):
                test_bridge.review_result('codex', {'cwd': str(repo), 'uncommitted': True})
        self.assertIsNone(jobs.active_job_for_worktree(str(repo)))
        # R7-1A-P1-03 & P1-04: Same-commit branch switch during B's snapshot, B drift during A's 2nd pass, & late expiry.
        st_a, st_b = worktree.stats(rec_a), worktree.stats(rec_b)
        cands = [
            {'worktree_path': str(wt_a), 'branch_name': rec_a['branch_name'], 'base_sha': rec_a['base_sha'],
             'candidate_digest': st_a['candidate_digest'], 'content_digest': st_a['content_digest']},
            {'worktree_path': str(wt_b), 'branch_name': rec_b['branch_name'], 'base_sha': rec_b['base_sha'],
             'candidate_digest': st_b['candidate_digest'], 'content_digest': st_b['content_digest']},
        ]
        def _seed(jid):
            jobs.atomic(jobs.job_path(jid), {
                'job_id': jid, 'engine': 'codex', 'mode': 'land', 'run_kind': 'landing',
                'status': 'running', 'phase': 'preparing', 'repo_path': str(repo), 'cwd': str(repo),
                'worktree_path': str(repo), 'branch_name': 'main', 'changed_files_count': 0,
                'worker_pid': os.getpid(), 'worker_identity': jobs.identity(os.getpid()),
                'started_epoch': time.time(), 'started_at': '2026-12-12T00:00:00+00:00',
                'updated_at': time.time(), 'timeout_sec': 60, 'model': 'gpt-6.1-sol', 'reasoning_effort': 'high',
                'recent_events': [], 'candidates': cands,
            })
            return {'job_id': jid, 'engine': 'codex', 'mode': 'land', 'run_kind': 'landing',
                    'repo_path': str(repo), 'prompt': 'land', 'timeout_sec': 60, 'candidates': cands, 'authorized_actions': []}
        engine_calls = []
        def spy_eng(*a, **kw):
            engine_calls.append(True)
            return {'ok': True, 'answer': 'bad'}
        real_snap = jobs._candidate_snapshot
        sw_once = []
        def switch_b(p, r, *a, **kw):
            res = real_snap(p, r, *a, **kw)
            if str(Path(p).resolve()) == str(wt_b.resolve()) and not sw_once:
                sw_once.append(True)
                subprocess.run(['git', 'checkout', '-b', 'r7-same-commit'], cwd=wt_b, check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
            return res
        try:
            with mock.patch.object(jobs, '_candidate_snapshot', side_effect=switch_b), \
                 mock.patch.object(runner, 'run_engine', side_effect=spy_eng):
                jobs.land_worker('b' * 32, _seed('b' * 32), threading.Event())
            self.assertEqual(engine_calls, [])
            self.assertTrue(sw_once)
            self.assertIs(jobs.status('b' * 32, wait_sec=0)['ok'], False)
        finally:
            subprocess.run(['git', 'checkout', rec_b['branch_name']], cwd=wt_b, check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
            subprocess.run(['git', 'branch', '-D', 'r7-same-commit'], cwd=wt_b, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        # Single-pass exclusive-lease validation: each candidate is scanned once (no redundant full-tree rescans),
        # and post-dispatch drift on candidate B is still rejected before invoking the full-access engine.
        scan_counts = {str(wt_a.resolve()): 0, str(wt_b.resolve()): 0}
        def count_snap(p, r, *a, **kw):
            rp = str(Path(p).resolve())
            if rp in scan_counts:
                scan_counts[rp] += 1
            return real_snap(p, r, *a, **kw)
        (wt_b / 'src' / 'b.py').write_bytes(b'y = 999\n')
        try:
            with mock.patch.object(jobs, '_candidate_snapshot', side_effect=count_snap), \
                 mock.patch.object(runner, 'run_engine', side_effect=spy_eng):
                jobs.land_worker('c' * 32, _seed('c' * 32), threading.Event())
        finally:
            (wt_b / 'src' / 'b.py').write_bytes(b'y = 1\n')
        self.assertEqual(engine_calls, [])
        self.assertEqual(scan_counts[str(wt_a.resolve())], 1)
        self.assertEqual(scan_counts[str(wt_b.resolve())], 1)
        self.assertIs(jobs.status('c' * 32, wait_sec=0)['ok'], False)
        real_mono = time.monotonic
        off = [0.0]
        orig_slp = jobs._set_launch_pending
        def expire_in_slp(jid, *a, **kw):
            off[0] = 1000.0
            return orig_slp(jid, *a, **kw)
        with mock.patch('time.monotonic', side_effect=lambda: real_mono() + off[0]), \
             mock.patch.object(jobs, '_set_launch_pending', side_effect=expire_in_slp), \
             mock.patch.object(runner, 'run_engine', side_effect=spy_eng):
            jobs.land_worker('d' * 32, _seed('d' * 32), threading.Event())
        self.assertEqual(engine_calls, [])
        self.assertEqual(jobs.status('d' * 32, wait_sec=0)['status'], 'timed_out')
        off[0] = 0.0
        ctx = jobs.prepare_review('codex', {'cwd': str(repo), 'uncommitted': True, 'instructions': 'check'})
        real_cd = worktree.candidate_digest
        def expire_in_cd(*a, **kw):
            off[0] = 1000.0
            return real_cd(*a, **kw)
        with mock.patch('time.monotonic', side_effect=lambda: real_mono() + off[0]), \
             mock.patch.object(worktree, 'candidate_digest', side_effect=expire_in_cd), \
             mock.patch.object(runner, 'run_engine', side_effect=spy_eng):
            rev = jobs.run_review(ctx, server.CONTRACT, revalidate=True, deadline=real_mono() + 5.0)
        self.assertEqual(engine_calls, [])
        self.assertIs(rev.get('timed_out'), True)
        self.assertIs(rev.get('ok'), False)

    def test_r8_crlf_gitattributes_checkout_baseline_and_post_edit_detection(self):
        # R8-1A-P1-02: Clean *.bat text eol=crlf checkout stays in-scope clean; any post-checkout byte drift is caught.
        repo, git = self.repo()
        (repo / '.gitattributes').write_bytes(b'*.bat text eol=crlf\n')
        (repo / 'gradlew.bat').write_bytes(b'@echo off\necho hello\n')
        (repo / 'src').mkdir(exist_ok=True)
        (repo / 'src' / 'app.py').write_bytes(b'x = 1\n')
        git('add', '.gitattributes', 'gradlew.bat', 'src/app.py')
        git('commit', '-m', 'add gitattributes crlf bat')

        # 1. Sync checkout path (worktree.create checkout=True): stored in .checkout sidecar, not manifest.json.
        rec = worktree.create(str(repo), 'main', 'ai-bridge/r8-crlf-sync', allowed_paths=['src'])
        self.addCleanup(worktree.cleanup, str(repo), rec['worktree_path'], rec['branch_name'])
        wt = Path(rec['worktree_path'])
        bat_bytes = (wt / 'gradlew.bat').read_bytes()
        self.assertIn(b'\r\n', bat_bytes)
        st = worktree.stats(rec)
        self.assertEqual(st['changed_files'], [])
        self.assertEqual(st['out_of_scope_files'], [])
        self.assertTrue(st['scope_ok'])
        mp = worktree.manifest_path(wt, create=False)
        sp = worktree._checkout_sidecar_path(mp)
        self.assertTrue(sp.is_file())
        self.assertNotIn('checkout_raw_digests', worktree.owned_manifest(str(repo), str(wt)))
        self.assertIn('gradlew.bat', json.loads(sp.read_text())['digests'])

        # Editing gradlew.bat (even converting CRLF -> LF matching blob or changing bytes) MUST be caught.
        (wt / 'gradlew.bat').write_bytes(b'@echo off\necho hello\n')
        st_lf = worktree.stats(rec)
        self.assertIn('gradlew.bat', st_lf['changed_files'])
        self.assertIn('gradlew.bat', st_lf['out_of_scope_files'])
        self.assertFalse(st_lf['scope_ok'])
        (wt / 'gradlew.bat').write_bytes(b'@echo off\r\necho tampered\r\n')
        st_mod = worktree.stats(rec)
        self.assertIn('gradlew.bat', st_mod['out_of_scope_files'])
        self.assertFalse(st_mod['scope_ok'])
        (wt / 'gradlew.bat').write_bytes(bat_bytes)
        self.assertTrue(worktree.stats(rec)['scope_ok'])

        # 2. Deferred async checkout path (checkout=False + git reset --hard HEAD + record_checkout_baseline)
        rec2 = worktree.create(str(repo), 'main', 'ai-bridge/r8-crlf-async', allowed_paths=['src'], checkout=False)
        wt2 = Path(rec2['worktree_path'])
        mp2 = worktree.manifest_path(wt2, create=False)
        subprocess.run(['git', 'reset', '--hard', 'HEAD'], cwd=wt2, check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        worktree.record_checkout_baseline(str(wt2), rec2['base_sha'])
        self.assertTrue(worktree._checkout_sidecar_path(mp2).is_file())
        st2 = worktree.stats(rec2)
        self.assertEqual(st2['changed_files'], [])
        self.assertTrue(st2['scope_ok'])
        (wt2 / 'gradlew.bat').write_bytes(b'@echo off\r\necho edited\r\n')
        self.assertFalse(worktree.stats(rec2)['scope_ok'])
        # Cleanup removes the .checkout sidecar cleanly.
        worktree.cleanup(str(repo), rec2['worktree_path'], rec2['branch_name'])
        self.assertFalse(worktree._checkout_sidecar_path(mp2).exists())

        # R9-1A-01: Sidecar limit failure during create() transitions manifest to create_failed and rolls back checkout/branch.
        with mock.patch.object(worktree, 'MAX_CHECKOUT_SIDECAR_BYTES', 16):
            with self.assertRaises(runner.BridgeError):
                worktree.create(str(repo), 'main', 'ai-bridge/r9-sidecar-cap', allowed_paths=['src'])
        manifests = [json.loads(p.read_text()) for p in (runner.STATE / 'worktrees').glob('*.json')]
        failed_recs = [m for m in manifests if m.get('branch_name') == 'ai-bridge/r9-sidecar-cap']
        self.assertEqual(len(failed_recs), 1)
        self.assertEqual(failed_recs[0]['state'], 'create_failed')
        self.assertFalse(Path(failed_recs[0]['worktree_path']).exists())
        self.assertEqual(git('branch', '--list', 'ai-bridge/r9-sidecar-cap').strip(), '')

    def test_rework_cap_schema_and_arg_validation(self):
        repo, _, rec, path = self.candidate()
        digest = self.digest(rec)
        for engine in runner.ENGINES:
            props = next(t for t in server.TOOLS if t['name'] == engine + '_write')['inputSchema']['properties']
            self.assertEqual(props['allow_extra_rework']['type'], 'boolean')
            self.assertIs(props['allow_extra_rework']['default'], False)
            self.assertEqual(props['extra_rework_reason']['type'], 'string')
            self.assertEqual(props['extra_rework_reason']['minLength'], 1)
            self.assertEqual(props['extra_rework_reason']['maxLength'], worktree.EXTRA_REWORK_REASON_LIMIT)
        # Materializing schema default allow_extra_rework=False on a fresh task is allowed.
        worktree.validate_resume_args({'repo_path': str(repo), 'prompt': 'fresh', 'allow_extra_rework': False})
        # Reject invalid combinations on fresh and resumed tasks.
        bad_args = [
            {'repo_path': str(repo), 'allow_extra_rework': True, 'extra_rework_reason': 'no resume'},
            {'repo_path': str(repo), 'extra_rework_reason': 'no resume'},
            {'resume_worktree': str(path), 'expected_digest': digest, 'allow_extra_rework': 'yes', 'extra_rework_reason': 'x'},
            {'resume_worktree': str(path), 'expected_digest': digest, 'allow_extra_rework': 1, 'extra_rework_reason': 'x'},
            {'resume_worktree': str(path), 'expected_digest': digest, 'allow_extra_rework': True},
            {'resume_worktree': str(path), 'expected_digest': digest, 'allow_extra_rework': True, 'extra_rework_reason': '   \n\t '},
            {'resume_worktree': str(path), 'expected_digest': digest, 'allow_extra_rework': True, 'extra_rework_reason': 'a\x00b'},
            {'resume_worktree': str(path), 'expected_digest': digest, 'allow_extra_rework': True, 'extra_rework_reason': 'ok\x1bbad'},
            {'resume_worktree': str(path), 'expected_digest': digest, 'allow_extra_rework': True, 'extra_rework_reason': 'ok\x07bad'},
            {'resume_worktree': str(path), 'expected_digest': digest, 'allow_extra_rework': True,
             'extra_rework_reason': 'x' * (worktree.EXTRA_REWORK_REASON_LIMIT + 1)},
            {'resume_worktree': str(path), 'expected_digest': digest, 'extra_rework_reason': 'missing flag'},
            {'resume_worktree': str(path), 'expected_digest': digest, 'allow_extra_rework': False, 'extra_rework_reason': 'flag false'},
        ]
        for args in bad_args:
            with self.subTest(args=args), self.assertRaises(runner.BridgeError):
                worktree.validate_resume_args(args)
        # Defense in depth when prepare_resume is called directly without validate_resume_args.
        for kw in (
            dict(allow_extra_rework='yes', extra_rework_reason='x'),
            dict(allow_extra_rework=True),
            dict(allow_extra_rework=True, extra_rework_reason='  '),
            dict(allow_extra_rework=False, extra_rework_reason='unused'),
        ):
            with self.subTest(direct_kw=kw), self.assertRaises(runner.BridgeError):
                worktree.prepare_resume(str(repo), str(path), digest, **kw)

    def test_rework_cap_lifecycle_inspect_worker_server_and_privacy(self):
        repo, _, rec, path = self.candidate()
        cand = dict(repo_path=str(repo), worktree_path=str(path))
        # Fresh candidate reports resume_count=0 with no warning.
        insp0 = jobs.inspect_candidate(cand)
        self.assertEqual(insp0['resume_count'], 0)
        self.assertNotIn('rework_cap_warning', insp0)

        # 1st rework (async jobs.start + worker + view): resume_count=1, zero warning.
        launched = {}
        def capture_launch(job_id, data, payload, engine):
            jobs.atomic(jobs.job_path(job_id), data)
            launched['job_id'] = job_id
            launched['payload'] = payload
        with mock.patch.object(jobs, 'running_count', return_value=0), \
             mock.patch.object(jobs, 'active_job_for_worktree', return_value=None), \
             mock.patch.object(jobs, '_launch_worker', side_effect=capture_launch):
            r1 = jobs.start('codex', dict(repo_path=str(repo), prompt='rework1',
                                          resume_worktree=str(path), expected_digest=self.digest(rec)), '')
        self.assertEqual(r1['resume_count'], 1)
        self.assertNotIn('rework_cap_warning', r1)
        self.assertNotIn('extra_rework_override', r1)
        def run_ok(*a, **kw):
            kw['on_spawn'](123456)
            (path / 'original.txt').write_text('edit-' + str(time.time_ns()) + '\n')
            return dict(ok=True, answer='done')
        with mock.patch.object(runner, 'run_engine', side_effect=run_ok), \
             mock.patch.object(jobs, 'identity', return_value='fixture'), \
             mock.patch.object(jobs, 'cli_group_state', return_value='dead'):
            jobs.worker(launched['job_id'], launched['payload'], threading.Event())
        v1 = jobs.view(jobs.load(launched['job_id']))
        self.assertEqual(v1['status'], 'done')
        self.assertEqual(v1['resume_count'], 1)
        self.assertNotIn('rework_cap_warning', v1)
        insp1 = jobs.inspect_candidate(cand)
        self.assertEqual(insp1['resume_count'], 1)
        self.assertNotIn('rework_cap_warning', insp1)

        # Pre-spawn failure on 2nd rework rolls back resume_count to 1 and clears warning on inspect.
        with mock.patch.object(jobs, 'active_job_for_worktree', return_value=None), \
             mock.patch.object(runner, 'run_engine', side_effect=OSError('pre-spawn fail')):
            pre_fail = test_bridge.run_job('codex_write', dict(repo_path=str(repo), prompt='rework2-fail',
                                                         resume_worktree=str(path), expected_digest=self.digest(rec)))
        self.assertFalse(pre_fail['ok'])
        insp_after_rb = jobs.inspect_candidate(cand)
        self.assertEqual(insp_after_rb['resume_count'], 1)
        self.assertNotIn('rework_cap_warning', insp_after_rb)

        # 2nd rework (server write route): allowed without override, returns resume_count=2 + rework_cap_warning.
        with mock.patch.object(jobs, 'active_job_for_worktree', return_value=None), \
             mock.patch.object(runner, 'run_engine', side_effect=run_ok):
            r2 = test_bridge.run_job('codex_write', dict(repo_path=str(repo), prompt='rework2-p0',
                                                   resume_worktree=str(path), expected_digest=self.digest(rec)))
        self.assertTrue(r2['ok'])
        self.assertEqual(r2['resume_count'], 2)
        self.assertIn('reserved for unresolved security/data-loss P0', r2['rework_cap_warning'])
        self.assertIn('allow_extra_rework=true', r2['rework_cap_warning'])
        self.assertNotIn('extra_rework_override', r2)
        insp2 = jobs.inspect_candidate(cand)
        self.assertEqual(insp2['resume_count'], 2)
        self.assertIn('resume_count=2', insp2['rework_cap_warning'])

        # 3rd rework WITHOUT allow_extra_rework fails closed BEFORE creating any snapshot ref or mutating manifest.
        refs_before = worktree.git(repo, 'for-each-ref', '--format=%(refname)', 'refs/ai-bridge-snap/')
        manifest_before = worktree.manifest_path(path).read_bytes()
        for call in (
            lambda: jobs.start('codex', dict(repo_path=str(repo), prompt='rework3-blocked',
                                             resume_worktree=str(path), expected_digest=self.digest(rec)), ''),
            lambda: server.execute('codex_write', dict(repo_path=str(repo), prompt='rework3-blocked',
                                                      resume_worktree=str(path), expected_digest=self.digest(rec))),
        ):
            with mock.patch.object(jobs, 'running_count', return_value=0), \
                 mock.patch.object(jobs, 'active_job_for_worktree', return_value=None):
                with self.assertRaisesRegex(runner.BridgeError, 'rework cap exceeded'):
                    call()
        self.assertEqual(worktree.git(repo, 'for-each-ref', '--format=%(refname)', 'refs/ai-bridge-snap/'), refs_before)
        self.assertEqual(worktree.manifest_path(path).read_bytes(), manifest_before)

        # 3rd rework WITH explicit override + reason succeeds, survives compact_result/view, and NEVER persists raw reason.
        sentinel = 'SECRET_OVERRIDE_RATIONALE_987654'
        with mock.patch.object(jobs, 'running_count', return_value=0), \
             mock.patch.object(jobs, 'active_job_for_worktree', return_value=None), \
             mock.patch.object(jobs, '_launch_worker', side_effect=capture_launch):
            r3 = jobs.start('codex', dict(repo_path=str(repo), prompt='rework3-override',
                                          resume_worktree=str(path), expected_digest=self.digest(rec),
                                          allow_extra_rework=True, extra_rework_reason=sentinel), '')
        self.assertEqual(r3['resume_count'], 3)
        self.assertIs(r3['extra_rework_override'], True)
        self.assertIn('extra rework override active', r3['rework_cap_warning'])
        with mock.patch.object(runner, 'run_engine', side_effect=run_ok), \
             mock.patch.object(jobs, 'identity', return_value='fixture'), \
             mock.patch.object(jobs, 'cli_group_state', return_value='dead'):
            jobs.worker(launched['job_id'], launched['payload'], threading.Event())
        v3 = jobs.view(jobs.load(launched['job_id']))
        self.assertEqual(v3['status'], 'done')
        self.assertEqual(v3['resume_count'], 3)
        self.assertIs(v3['extra_rework_override'], True)
        self.assertIn('extra rework override active', v3['rework_cap_warning'])
        insp3 = jobs.inspect_candidate(cand)
        self.assertEqual(insp3['resume_count'], 3)
        self.assertIn('rework cap exceeded on this worktree', insp3['rework_cap_warning'])
        # Privacy check: raw extra_rework_reason must not appear anywhere under runner.STATE (manifest, job, result, logs).
        for state_file in runner.STATE.rglob('*'):
            if state_file.is_file():
                self.assertNotIn(sentinel, state_file.read_text(errors='ignore'), f'Leaked reason into {state_file}')
        # Pass 1 P1 #1: Corrupt or mismatched rework receipt fields fail closed on job, result, and pair validation.
        good_job = jobs.load(launched['job_id'])
        good_res = json.loads(jobs.job_path(launched['job_id']).with_suffix('.result.json').read_text())
        self.assertTrue(jobs._receipt_pair_valid(good_job, good_res))
        for bad_job in (
            dict(good_job, extra_rework_override='yes'),
            dict(good_job, resume_count='3'),
            dict(good_job, resume_count=True),
            dict(good_job, resume_count=0),
            dict(good_job, resume_count=2),  # extra_rework_override=True requires resume_count > HARD_REWORK_CAP
            dict(good_job, resumed=False),  # rework metadata with resumed=False
            {k: v for k, v in good_job.items() if k != 'extra_rework_override'},  # resume_count=3 missing override
            {k: v for k, v in good_job.items() if k != 'rework_cap_warning'},  # resume_count=3 missing warning
            dict(good_job, rework_cap_warning=''),
            dict(good_job, rework_cap_warning=123),
        ):
            self.assertFalse(jobs._job_meta_valid(bad_job), f'Expected invalid job meta: {bad_job}')
        # Warning injected on fresh job without resume_count or on resume_count=1 must fail closed.
        fresh_base = {k: v for k, v in good_job.items()
                      if k not in ('resumed', 'resume_count', 'extra_rework_override', 'rework_cap_warning')}
        self.assertFalse(jobs._job_meta_valid(dict(fresh_base, rework_cap_warning='injected')))
        self.assertFalse(jobs._job_meta_valid(dict(fresh_base, resumed=True, resume_count=1, rework_cap_warning='bogus')))
        for bad_res in (
            dict(good_res, extra_rework_override='yes'),
            dict(good_res, resume_count=0),
            dict(good_res, resume_count=True),
            dict(good_res, resumed=False),
            {k: v for k, v in good_res.items() if k != 'extra_rework_override'},
            {k: v for k, v in good_res.items() if k != 'rework_cap_warning'},
            dict(good_res, rework_cap_warning=''),
        ):
            self.assertFalse(jobs._result_self_consistent(bad_res), f'Expected invalid result: {bad_res}')
        # Stripping warning from a failed result that carries rework metadata must fail pair validation too.
        failed_job = dict(good_job, status='failed', ok=False)
        failed_res = dict(good_res, ok=False, terminal_status='failed')
        self.assertTrue(jobs._receipt_pair_valid(failed_job, failed_res))
        stripped_failed_res = {k: v for k, v in failed_res.items() if k != 'rework_cap_warning'}
        self.assertFalse(jobs._receipt_pair_valid(failed_job, stripped_failed_res))
        # Mismatch between job.json and .result.json (e.g. resume_count=3 vs 1, stripped warning, or injected field) fails closed in view().
        tampered_res = dict(good_res, resume_count=1)
        tampered_res.pop('extra_rework_override', None)
        self.assertFalse(jobs._receipt_pair_valid(good_job, tampered_res))
        res_path = jobs.job_path(launched['job_id']).with_suffix('.result.json')
        orig_res_bytes = res_path.read_bytes()
        try:
            res_path.write_text(json.dumps(tampered_res))
            corrupted_view = jobs.view(good_job)
            self.assertFalse(corrupted_view['ok'])
            self.assertTrue(corrupted_view.get('result_unverified'))
            stripped_res = dict(good_res)
            stripped_res.pop('rework_cap_warning', None)
            res_path.write_text(json.dumps(stripped_res))
            self.assertFalse(jobs.view(good_job)['ok'])
            self.assertTrue(jobs.view(good_job).get('result_unverified'))
        finally:
            res_path.write_bytes(orig_res_bytes)
        fresh_job = {k: v for k, v in good_job.items()
                     if k not in ('resumed', 'resume_count', 'extra_rework_override', 'rework_cap_warning')}
        fresh_res = {k: v for k, v in good_res.items()
                     if k not in ('resumed', 'resume_count', 'extra_rework_override', 'rework_cap_warning')}
        self.assertTrue(jobs._receipt_pair_valid(fresh_job, fresh_res))
        self.assertFalse(jobs._receipt_pair_valid(fresh_job, dict(fresh_res, resume_count=0)))

    def test_reconciled_prelaunch_supervisor_crash_rolls_back_resume_count(self):
        repo, _, rec, path = self.candidate()
        cand = dict(repo_path=str(repo), worktree_path=str(path))
        # First resume completes normally -> resume_count=1.
        self.resumed(rec)
        (path / 'original.txt').write_text('after rework 1\n')
        self.assertEqual(jobs.inspect_candidate(cand)['resume_count'], 1)
        # Second resume dispatches, then supervisor dies during startup BEFORE spawning CLI (cli_pid absent, launch_pending absent).
        launched = {}
        def crash_launch(job_id, data, payload, engine):
            data.update(worker_pid=999991, worker_identity='dead-init-supervisor')
            jobs.atomic(jobs.job_path(job_id), data)
            launched['job_id'] = job_id
        with mock.patch.object(jobs, 'running_count', return_value=0), \
             mock.patch.object(jobs, 'active_job_for_worktree', return_value=None), \
             mock.patch.object(jobs, '_launch_worker', side_effect=crash_launch):
            r2 = jobs.start('codex', dict(repo_path=str(repo), prompt='rework2-init-crash',
                                          resume_worktree=str(path), expected_digest=self.digest(rec)), '')
        self.assertEqual(r2['resume_count'], 2)
        # Reconcile while another reader holds a shared lease -> sets resume_rollback_pending, then retries cleanly once idle.
        with mock.patch.object(jobs, 'worker_state', return_value='dead'), \
             mock.patch.object(jobs, 'worker_group_state', return_value='dead'), \
             mock.patch.object(jobs, 'cli_group_state', return_value='dead'):
            with worktree.hold_lease(path, exclusive=False, nonblocking=True):
                st_busy = jobs.status(launched['job_id'], wait_sec=0)
            self.assertEqual(st_busy['status'], 'failed')
            self.assertTrue(jobs.load(launched['job_id']).get('resume_rollback_pending'))
            # Once the transient shared lease releases, reconcile() drains resume_rollback_pending and restores resume_count=1.
            reconciled = jobs.reconcile(launched['job_id'])
            self.assertEqual(reconciled['status'], 'failed')
            self.assertFalse(reconciled.get('resume_rollback_pending'))
        insp = jobs.inspect_candidate(cand)
        self.assertEqual(insp['resume_count'], 1)
        self.assertNotIn('rework_cap_warning', insp)
        # Because the crashed 2nd resume was rolled back, the real 2nd rework retry succeeds WITHOUT needing allow_extra_rework!
        with mock.patch.object(jobs, 'running_count', return_value=0), \
             mock.patch.object(jobs, 'active_job_for_worktree', return_value=None), \
             mock.patch.object(jobs, '_launch_worker', side_effect=crash_launch):
            retry2 = jobs.start('codex', dict(repo_path=str(repo), prompt='rework2-retry',
                                              resume_worktree=str(path), expected_digest=self.digest(rec)), '')
        self.assertEqual(retry2['resume_count'], 2)
        self.assertNotIn('extra_rework_override', retry2)
        # R3 Pass 1 P1: Unrelated repo read-only review/running_count MUST NOT mutate Repo A's snapshot ref or manifest;
        # only explicit status/cancel/reconcile on the job or next resume dispatch on Repo A drains the rollback.
        repo_b = self.root / 'repo_b'
        repo_b.mkdir()
        subprocess.run(['git', 'init'], cwd=repo_b, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        worktree.begin_run(path)
        self.assertEqual(json.loads(worktree.manifest_path(path).read_text())['state'], 'in_use')
        refs_before_b = worktree.git(repo, 'for-each-ref', '--format=%(refname)', 'refs/ai-bridge-snap/')
        manifest_before_b = worktree.manifest_path(path).read_bytes()
        with mock.patch.object(jobs, 'worker_state', return_value='dead'), \
             mock.patch.object(jobs, 'worker_group_state', return_value='dead'), \
             mock.patch.object(jobs, 'cli_group_state', return_value='dead'):
            self.assertEqual(jobs.running_count(), 0)
            self.assertIsNone(jobs.active_job_for_worktree(repo_b))
            self.assertTrue(jobs.load(retry2['job_id']).get('resume_rollback_pending'))
            self.assertEqual(worktree.git(repo, 'for-each-ref', '--format=%(refname)', 'refs/ai-bridge-snap/'), refs_before_b)
            self.assertEqual(worktree.manifest_path(path).read_bytes(), manifest_before_b)
            # Now explicit drain under already-held exclusive ancestor leases (as in jobs.start / server.execute) succeeds with zero deadlock,
            # INCLUDING when begin_run() moved the manifest state to 'in_use' before the supervisor died (R2 Pass 1 P1-01).
            with worktree.hold_ancestor_leases(path):
                self.assertIsNone(jobs.active_job_for_worktree(path))
                jobs.drain_worktree_resume_rollbacks(path)
        self.assertEqual(json.loads(worktree.manifest_path(path).read_text())['state'], 'active')
        self.assertEqual(jobs.inspect_candidate(cand)['resume_count'], 1)
        self.assertFalse(jobs.load(retry2['job_id']).get('resume_rollback_pending'))

        # R2 Pass 1 P1-02 & R3 P2: Hard cancel() and graceful terminal cancel() both drain unused pre-launch snapshots.
        with mock.patch.object(jobs, 'running_count', return_value=0), \
             mock.patch.object(jobs, 'active_job_for_worktree', return_value=None), \
             mock.patch.object(jobs, '_launch_worker', side_effect=crash_launch):
            retry3 = jobs.start('codex', dict(repo_path=str(repo), prompt='rework2-cancel-before-status',
                                              resume_worktree=str(path), expected_digest=self.digest(rec)), '')
        self.assertEqual(retry3['resume_count'], 2)
        worktree.begin_run(path)
        with mock.patch.object(jobs, 'worker_state', return_value='dead'), \
             mock.patch.object(jobs, 'worker_group_state', return_value='dead'), \
             mock.patch.object(jobs, 'cli_group_state', return_value='dead'):
            cancelled = jobs.cancel(retry3['job_id'])
        self.assertEqual(cancelled['status'], 'failed')
        self.assertEqual(json.loads(worktree.manifest_path(path).read_text())['state'], 'active')
        self.assertEqual(jobs.inspect_candidate(cand)['resume_count'], 1)
        self.assertFalse(jobs.load(retry3['job_id']).get('resume_rollback_pending'))
        # Graceful cancel on an already-terminal job with resume_rollback_pending also drains rollback cleanly.
        with mock.patch.object(jobs, 'running_count', return_value=0), \
             mock.patch.object(jobs, 'active_job_for_worktree', return_value=None), \
             mock.patch.object(jobs, '_launch_worker', side_effect=crash_launch):
            retry4 = jobs.start('codex', dict(repo_path=str(repo), prompt='rework2-graceful-terminal-drain',
                                              resume_worktree=str(path), expected_digest=self.digest(rec)), '')
        with mock.patch.object(jobs, 'worker_state', return_value='dead'), \
             mock.patch.object(jobs, 'worker_group_state', return_value='dead'), \
             mock.patch.object(jobs, 'cli_group_state', return_value='dead'):
            jobs.reconcile(retry4['job_id'], _rollback=False)
            self.assertTrue(jobs.load(retry4['job_id']).get('resume_rollback_pending'))
            g_res = jobs.cancel(retry4['job_id'], graceful=True, drain_sec=0)
        self.assertEqual(g_res['status'], 'failed')
        self.assertEqual(jobs.inspect_candidate(cand)['resume_count'], 1)
        self.assertFalse(jobs.load(retry4['job_id']).get('resume_rollback_pending'))

    def test_stale_status_cannot_delete_newer_retry_snapshot_even_on_identical_tree(self):
        """Regression test for v1.7.1 P1 recovery race: delayed stale status(J1) must NEVER delete J2's snapshot."""
        repo, _, rec, path = self.candidate()
        cand = dict(repo_path=str(repo), worktree_path=str(path))
        self.resumed(rec)
        (path / 'original.txt').write_text('unchanged between J1 and J2\n')
        self.assertEqual(jobs.inspect_candidate(cand)['resume_count'], 1)

        launched = {}
        def crash_launch(job_id, data, payload, engine):
            data.update(worker_pid=999992, worker_identity='dead-race-supervisor')
            jobs.atomic(jobs.job_path(job_id), data)
            launched['job_id'] = job_id

        # 1. J1 dispatches 2nd resume, then supervisor dies pre-launch.
        with mock.patch.object(jobs, 'running_count', return_value=0), \
             mock.patch.object(jobs, 'active_job_for_worktree', return_value=None), \
             mock.patch.object(jobs, '_launch_worker', side_effect=crash_launch):
            j1 = jobs.start('codex', dict(repo_path=str(repo), prompt='j1-crashed',
                                          resume_worktree=str(path), expected_digest=self.digest(rec)), '')
        j1_id = j1['job_id']
        # 2. Caller A reconciles J1 under locked(J1) and captures stale_data with resume_rollback_pending=True,
        #    then pauses BEFORE _finish_reconcile_rollback runs.
        with mock.patch.object(jobs, 'worker_state', return_value='dead'), \
             mock.patch.object(jobs, 'worker_group_state', return_value='dead'), \
             mock.patch.object(jobs, 'cli_group_state', return_value='dead'):
            stale_data = jobs.reconcile(j1_id, _rollback=False)
        self.assertTrue(stale_data.get('resume_rollback_pending'))

        # 3. Caller B completes J1's rollback and clears resume_rollback_pending.
        jobs.reconcile(j1_id)
        self.assertFalse(jobs.load(j1_id).get('resume_rollback_pending'))
        self.assertEqual(jobs.inspect_candidate(cand)['resume_count'], 1)

        # 4. Legitimate retry J2 runs on the EXACT SAME unmodified worktree -> same ref name (.../2),
        #    distinct unique snapshot_sha (Layer 2 nonce), resume_count=2.
        j2_snap = self.resumed(rec)
        self.assertEqual(j2_snap['snapshot_ref'], j1['snapshot_ref'])
        self.assertNotEqual(j2_snap['snapshot_sha'], j1['snapshot_sha'])
        self.assertEqual(jobs.inspect_candidate(cand)['resume_count'], 2)

        # 5a. Delayed Caller A wakes up and calls _finish_reconcile_rollback(j1_id, stale_data):
        #     Layer 1 (atomic disk re-read under hold_ancestor_leases -> locked(j1_id)) MUST make it a no-op!
        jobs._finish_reconcile_rollback(j1_id, stale_data)
        self.assertEqual(jobs.inspect_candidate(cand)['resume_count'], 2)
        self.assertEqual(worktree.git(repo, 'rev-parse', '--verify', j2_snap['snapshot_ref']), j2_snap['snapshot_sha'])

        # 5b. Defense in depth (Layer 2): even if J1's disk flag were STILL True when J2 owns the ref,
        #     OID mismatch protects J2's snapshot ref and resume_count AND clears the obsolete flag.
        obs_job = jobs.load(j1_id)
        obs_job['resume_rollback_pending'] = True
        jobs.atomic(jobs.job_path(j1_id), obs_job)
        jobs._finish_reconcile_rollback(j1_id, obs_job)
        self.assertEqual(jobs.inspect_candidate(cand)['resume_count'], 2)
        self.assertEqual(worktree.git(repo, 'rev-parse', '--verify', j2_snap['snapshot_ref']), j2_snap['snapshot_sha'])
        self.assertFalse(jobs.load(j1_id).get('resume_rollback_pending'))


if __name__ == '__main__':
    unittest.main()
