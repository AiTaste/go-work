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
import watch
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


class ResumeScopeTests(Fixture):
    def test_resume_preflight_checks_target_ancestors_and_approval(self):
        repo, _, rec, path = self.candidate()
        ancestor = worktree.manifest_path(path.parent)
        approval = jobs._approval_path(path)
        for unsafe in (ancestor, approval):
            unsafe.mkdir()
        args = dict(repo_path=str(repo), resume_worktree=str(path), expected_digest=self.digest(rec), prompt='resume')
        with mock.patch.object(jobs, 'dispatch_locked', side_effect=AssertionError):
            with self.assertRaises(runner.StatePreflightError) as error:
                jobs.start('codex', args, '')
        self.assertEqual({Path(row['path']).resolve() for row in error.exception.invalid_dirs},
                         {ancestor.resolve(), approval.resolve()})

    def test_convergence_reporting_and_pagination(self):
        repo, _, rec, path = self.candidate()
        args = dict(repo_path=str(repo), worktree_path=str(path))
        self.assertTrue(set(jobs.CONVERGENCE_OPTIONAL_FIELDS).isdisjoint(jobs.inspect_candidate(args)))
        first = self.resumed(rec)
        original = path / 'original.txt'
        base = original.read_bytes()
        original.write_bytes(b'one')
        (path / 'prior').write_bytes(b'one')
        result = {}
        jobs.add_resume_delta(result, first)
        self.assertTrue(set(jobs.CONVERGENCE_OPTIONAL_FIELDS).isdisjoint(result))
        second = self.resumed(rec)

        def check(row, streak, files):
            self.assertEqual(row['previous_delta_files_count'], 2)
            self.assertEqual(row['consecutive_same_file_resumes'], streak)
            self.assertIs(row['consecutive_same_file_resumes_capped'], False)
            self.assertEqual(row['rework_hotspot_files'], files)
            self.assertNotIn('rework_pingpong_warning', row)

        check(jobs.inspect_candidate(args), 0, [])
        (path / 'other').write_bytes(b'two')
        check(jobs.inspect_candidate(args), 1, [])
        original.write_bytes(base)  # Historical inspection will omit this restored hotspot.
        with mock.patch.object(worktree, '_live_delta_bytes', wraps=worktree._live_delta_bytes) as scan:
            result = {}
            jobs.add_resume_delta(result, second)
            check(result, 2, ['original.txt'])
            scan.assert_called_once()
        for history in ({}, dict(since_snapshot=first['snapshot_ref'])):
            page = jobs.inspect_candidate(dict(args, list_limit=1, list_offset=1, **history))
            self.assertEqual(page['delta_files'], ['prior' if history else 'other'])
            check(page, 2, ['original.txt'])

    def test_convergence_scope_isolation_and_inspection_budget(self):
        repo, _, rec, path = self.candidate(['original.txt', 'allowed'])
        args = dict(repo_path=str(repo), worktree_path=str(path))
        self.resumed(rec)
        original = path / 'original.txt'
        original.write_bytes(b'one')
        second = self.resumed(rec, allowed_paths=['allowed'])
        worktree.git(path, 'add', 'original.txt')
        promoted = jobs.inspect_candidate(args)
        self.assertTrue(promoted['resume_scope_ok'])
        self.assertEqual(promoted['rework_hotspot_files'], ['original.txt'])
        original.write_bytes(b'outside')
        with mock.patch.object(worktree, 'rework_convergence', side_effect=RuntimeError) as failed:
            result = dict(ok=True)
            jobs.add_resume_delta(result, second)
            for row in (result, jobs.inspect_candidate(args)):
                self.assertTrue(row['ok'])
                self.assertFalse(row['resume_scope_ok'])
                self.assertEqual(row['delta_files'], ['original.txt'])
                self.assertEqual(row['delta_out_of_scope_files'], ['original.txt'])
                self.assertTrue(set(jobs.CONVERGENCE_OPTIONAL_FIELDS).isdisjoint(row))
            self.assertEqual(failed.call_count, 2)
            with self.assertRaisesRegex(runner.BridgeError, 'identity changed'):
                jobs.add_resume_delta({}, dict(second, base_sha='0' * 40))
            def mutate_and_fail(*a, **kw):
                original.write_bytes(b'concurrent edit')
                raise RuntimeError
            failed.side_effect = mutate_and_fail
            with self.assertRaisesRegex(runner.BridgeError, 'mutated'):
                jobs.inspect_candidate(args)
        oversized = dict(rework_hotspot_files=['first', '界' * 12000], rework_pingpong_warning='x' * 501)
        with mock.patch.object(worktree, 'rework_convergence', return_value=dict(oversized)):
            inspected = jobs.inspect_candidate(args)
        for row in (inspected, jobs.compact_result(oversized)):
            self.assertEqual(row['rework_hotspot_files'], ['first'])
            self.assertIs(row['rework_hotspot_files_truncated'], True)
            self.assertEqual(len(row['rework_pingpong_warning']), 500)
            self.assertNotIn('rework_hotspot_files_count', row)

    def test_invalid_output_limits_precede_creation_and_resume(self):
        args = dict(repo_path=str(self.root), prompt='write')
        resume = dict(args, resume_worktree=str(self.root / 'tree'), expected_digest='sha256:' + 'a' * 64)
        with mock.patch.object(worktree, 'create') as create, mock.patch.object(worktree, 'prepare_resume') as prepare:
            for key in ('AI_BRIDGE_MAX_DIAG_BYTES', 'AI_BRIDGE_MAX_ANSWER_BYTES'):
                with self.subTest(key=key), mock.patch.dict(os.environ, {key: 'invalid'}):
                    for request in (args, resume):
                        with self.assertRaisesRegex(runner.BridgeError, key):
                            jobs.start('codex', request, '')
            create.assert_not_called()
            prepare.assert_not_called()

    def test_mutation_preserves_engine_failure(self):
        context = dict(cwd=str(self.root), extra={}, before=dict(candidate_digest='before'),
                       digest_target='uncommitted', digest_ref=None)
        for failure in (dict(ok=False, error_kind='engine', error='engine failed'), dict(timed_out=True),
                        dict(unsettled=True), dict(error_kind='sandbox-mismatch'), dict(review='  ')):
            result = dict(ok=True, review='private')
            result.update(failure)
            with self.subTest(failure=failure), mock.patch.object(jobs, '_run_read_engine', return_value=result), \
                    mock.patch.object(worktree, 'candidate_digest', return_value=dict(candidate_digest='after')):
                row = jobs.run_review(context, '')
                self.assertFalse(row['ok'])
                self.assertTrue(row['candidate_mutated'])
                self.assertTrue(set(jobs.INVALIDATED_REVIEW_FIELDS).isdisjoint(row))
                for key, value in failure.items():
                    self.assertEqual(row[key], value)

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

    def test_rolling_merge_base_drift_narrowed_resume_and_merged_cleanup(self):
        repo, git = self.repo()
        root = str(repo)
        trees = str(repo / 'ignored')
        a = worktree.create(root, worktree_root=trees, allowed_paths=['a.py'])
        b = worktree.create(root, worktree_root=trees, allowed_paths=['b.py', 'c.py'])
        self.assertEqual(a['base_sha'], b['base_sha'])
        path = Path(b['worktree_path'])
        (Path(a['worktree_path']) / 'a.py').write_text('A\n')
        self.commit_fixture(Path(a['worktree_path']))
        (path / 'b.py').write_text('initial B\n')
        git('merge', '--no-ff', '-m', 'M1', a['branch_name'])
        m1 = git('rev-parse', 'HEAD')
        self.assertEqual(git('rev-parse', 'HEAD^1'), b['base_sha'])
        args = dict(repo_path=root, resume_worktree=str(path), prompt='narrowed rework',
                    expected_digest=self.digest(b), allowed_paths=['c.py'])
        with mock.patch.object(jobs, '_launch_worker'):
            resumed = jobs.start('codex', args, '')
        self.assertEqual(resumed['base_sha'], b['base_sha'])
        (path / 'c.py').write_text('resumed B\n')
        candidate = dict(repo_path=root, worktree_path=str(path))
        inspected = jobs.inspect_candidate(candidate)
        self.assertTrue(inspected['scope_ok'] and inspected['resume_scope_ok'])
        self.assertEqual(inspected['resume_allowed_paths'], ['c.py'])
        self.assertEqual(inspected['delta_files'], ['c.py'])
        with mock.patch.dict(os.environ, {'AI_BRIDGE_ALLOW_FULL_ACCESS': '1'}):
            approval = jobs.approve_candidate(dict(candidate, expected_digest=inspected['candidate_digest'], note='GO'))
        self.assertTrue(approval['approved'])
        b_head = self.commit_fixture(path)
        git('merge', '--no-ff', '-m', 'M2', b['branch_name'])
        self.assertEqual(git('show', '-s', '--format=%P', 'HEAD'), m1 + ' ' + b_head)
        self.assertEqual(git('merge-base', m1, b_head), b['base_sha'])
        self.assertTrue(worktree.cleanup(root, str(path), b['branch_name'], merged_only=True)['cleaned'])
        self.assertFalse(path.exists())
        self.assertEqual(git('status', '--porcelain'), '')

    def test_rolled_back_landing_then_narrowed_resume(self):
        self.exercise_rolled_back_landing(['b.py'])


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

    def test_soft_cap_resume_with_unavailable_display_count(self):
        repo, _, rec, path = self.candidate()
        args = dict(repo_path=str(repo), resume_worktree=str(path), prompt='rework')
        def run(*a, **kw):
            kw['on_spawn'](999999)
            (path / 'original.txt').write_text('changed')
            return dict(ok=True, answer='done')
        update = jobs.update
        def refresh(jid, **fields):
            if 'changed_files_count' in fields:
                raise OSError('display unavailable')
            return update(jid, **fields)
        with mock.patch.dict(os.environ, AI_BRIDGE_REWORK_CAP='0'), \
                mock.patch.object(runner, 'run_engine', side_effect=run), \
                mock.patch.object(jobs, 'identity', return_value='fixture'), \
                mock.patch.object(jobs, 'cli_group_state', return_value='dead'), \
                mock.patch.object(jobs, 'changed_count', side_effect=TimeoutError) as count, \
                mock.patch.object(jobs, 'update', side_effect=refresh):
            self.resumed(rec)
            (path / 'original.txt').write_text('one')
            self.resumed(rec)
            (path / 'original.txt').write_text('two')
            row = test_bridge.run_job('codex_write', dict(args, expected_digest=self.digest(rec)))
            count.assert_not_called()
        self.assertEqual(row['status'], 'done')
        self.assertIs(row['model_launch_entered'], True)
        self.assertIs(jobs.load(row['job_id'])['model_launch_entered'], True)
        final = worktree.read_state_json(jobs.job_path(row['job_id']).with_suffix('.result.json'))
        self.assertIs(final['model_launch_entered'], True)
        self.assertIn('stats_warning', row)
        self.assertEqual(row['changed_files_count'], 1)
        self.assertIn('rework_cap_warning', row)
        self.assertEqual(row['consecutive_same_file_resumes'], 3)
        self.assertEqual(row['rework_hotspot_files'], ['original.txt'])
        warning = row['rework_pingpong_warning']
        self.assertIn('3', warning)
        self.assertIn('1', warning)
        self.assertNotIn('original.txt', warning)
        jid = row['job_id']
        with jobs.dispatch_locked():
            jobs.record_recent(jid)  # The in-process fixture skips _launch_worker.
        surfaces = [jobs.job_path(jid).read_text(), jobs.recent_index_path().read_text(),
                    Path(row['log_path']).read_text(), watch.render(read_only=True), watch.render(once=True)]
        for surface in surfaces:
            self.assertFalse(any(key in surface for key in jobs.CONVERGENCE_OPTIONAL_FIELDS))
            self.assertNotIn('original.txt', surface)
            self.assertNotIn(warning, surface)
        with mock.patch.dict(os.environ, AI_BRIDGE_REWORK_CAP='5'):
            self.assertTrue(jobs.status(row['job_id'])['ok'])
            self.assertEqual(jobs.inspect_candidate(dict(repo_path=str(repo), worktree_path=str(path)))['resume_count'], 3)

    def test_lingering_progress_monitor_does_not_fail_completed_write(self):
        repo, _, rec, path = self.candidate()
        args = dict(repo_path=str(repo), resume_worktree=str(path), prompt='rework')
        scan_started = threading.Event()
        release_scan = threading.Event()
        real_wait = threading.Event.wait
        real_join = threading.Thread.join

        def slow_count(_record):
            scan_started.set()
            release_scan.wait(timeout=10)
            return 1

        def run(*a, **kw):
            kw['on_spawn'](999999)
            (path / 'original.txt').write_text('changed-during-monitor')
            self.assertTrue(scan_started.wait(timeout=5), 'monitor scan never started')
            return dict(ok=True, answer='done')

        def fast_monitor_wait(self_ev, timeout=None):
            if timeout == 1:
                return real_wait(self_ev, 0.01)
            return real_wait(self_ev, timeout)

        def fast_monitor_join(self_thread, timeout=None):
            if timeout == 5:
                return real_join(self_thread, 0.05)
            return real_join(self_thread, timeout)

        monotonic_calls = [0.0]

        def fast_monotonic():
            monotonic_calls[0] += 10.0
            return monotonic_calls[0]

        try:
            with mock.patch.object(runner, 'run_engine', side_effect=run), \
                    mock.patch.object(jobs, 'identity', return_value='fixture'), \
                    mock.patch.object(jobs, 'cli_group_state', return_value='dead'), \
                    mock.patch.object(jobs, 'changed_count', side_effect=slow_count), \
                    mock.patch.object(jobs.time, 'monotonic', side_effect=fast_monotonic), \
                    mock.patch.object(threading.Event, 'wait', fast_monitor_wait), \
                    mock.patch.object(threading.Thread, 'join', fast_monitor_join):
                row = test_bridge.run_job('codex_write', dict(args, expected_digest=self.digest(rec)))
        finally:
            release_scan.set()
        self.assertEqual(row['status'], 'done')
        self.assertTrue(row['ok'])
        self.assertEqual(row['changed_files_count'], 1)
        self.assertIn('candidate_digest', row)
        self.assertIn('stats_warning', row)
        self.assertTrue(jobs.status(row['job_id'])['ok'])

    def test_allowed_paths_cannot_widen_and_staged_only_out_of_scope_detected(self):
        repo, _, rec, path = self.candidate(['a.py', 'b.py'])
        scope = jobs._resume_scope

        def mutate(*args, **kwargs):
            result = scope(*args, **kwargs)
            with (path / 'a.py').open('a') as stream:
                stream.write('external edit\n')
            return result

        with mock.patch.object(jobs, '_resume_scope', side_effect=mutate):
            for check in (lambda: jobs.inspect_candidate(dict(repo_path=str(repo), worktree_path=str(path))),
                          lambda: jobs._candidate_snapshot(str(path), worktree.owned_manifest(str(repo), str(path)))):
                with self.subTest(check=check), self.assertRaisesRegex(runner.BridgeError, 'mutated'):
                    check()
        with self.assertRaises(runner.BridgeError):
            self.resumed(rec, allowed_paths=['a.py', 'other.py'])
        (path / 'a.py').write_text('v1\n')
        (path / 'b.py').write_text('v1\n')
        worktree.git(path, 'add', 'a.py')
        # Pre-resume staged edit untouched during narrowed resume must not cause a false positive.
        snap = self.resumed(rec, allowed_paths=['b.py'])
        self.assertEqual(snap['allowed_paths'], ['a.py', 'b.py'])
        self.assertEqual(snap['resume_allowed_paths'], ['b.py'])
        clean = worktree.delta_files(path, snap['snapshot_ref'], allowed_paths=['b.py'])
        self.assertEqual(clean['delta_files'], [])
        self.assertEqual(clean['delta_out_of_scope_count'], 0)
        # Stage a tamper in out-of-scope a.py, then restore working bytes: staged-only edit must be caught.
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

    def test_committed_out_of_scope_missing_index_parent_and_readonly_inspect_no_objects(self):
        repo, _, rec, path = self.candidate(['a.py', 'b.py'])
        (path / 'a.py').write_text('initial round')
        snap = self.resumed(rec, allowed_paths=['b.py'])
        # Commit out-of-scope change to a.py, then restore working tree & index to pre-resume state.
        (path / 'a.py').write_text('committed outside')
        worktree.git(path, 'add', 'a.py')
        subprocess.run(['git', '-C', str(path), '-c', 'user.name=T', '-c', 'user.email=t@t',
                        'commit', '-m', 'oos'], check=True, stdout=subprocess.DEVNULL)
        worktree.git(path, 'rm', '--cached', 'a.py')
        (path / 'a.py').write_text('initial round')
        # Read-only inspect_candidate and delta_files must write zero objects into .git/objects.
        obj_dir = repo / '.git' / 'objects'
        (path / 'untracked_inspect_probe.txt').write_text('do not persist object\n')
        before_objs = sorted(str(p.relative_to(obj_dir)) for p in obj_dir.rglob('*') if p.is_file())
        candidate = dict(repo_path=str(repo), worktree_path=str(path))
        inspected = jobs.inspect_candidate(candidate)
        self.assertFalse(inspected['resume_scope_ok'])
        self.assertIn('a.py', inspected['delta_out_of_scope_files'])
        worktree.delta_files(str(path), snap['snapshot_ref'], allowed_paths=['b.py'])
        after_objs = sorted(str(p.relative_to(obj_dir)) for p in obj_dir.rglob('*') if p.is_file())
        self.assertEqual(after_objs, before_objs)
        # Missing index-snapshot parent must fail closed rather than silently skipping staged edits.
        with mock.patch.object(worktree, '_snapshot_index_parent', side_effect=runner.BridgeError('missing parent')):
            with self.assertRaises(runner.BridgeError):
                worktree.delta_files(str(path), snap['snapshot_ref'], allowed_paths=['b.py'])

    def test_non_ancestor_head_with_snapshot_content(self):
        self.exercise_rejected_commit(orphan=True)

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
        git('symbolic-ref', 'HEAD', 'refs/heads/' + rec['branch_name'])
        with self.assertRaisesRegex(runner.BridgeError, 'HEAD|current'):
            worktree.cleanup(str(repo), str(path), rec['branch_name'], merged_only=True)
        self.assertTrue(path.exists())
        self.assertEqual(mp.read_bytes(), original)
        self.assertEqual(git('rev-parse', snap['snapshot_ref']), snap['snapshot_sha'])


if __name__ == '__main__':
    unittest.main()
