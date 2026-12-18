"""Stage/verify regression coverage. AsyncStageVerifyTests requires native process inspection.

Sandbox: python3 -m unittest -v test_stage_verify.StageVerifyTests
Host:    python3 -m unittest -v test_stage_verify.py
All subprocess engines below are owned Python fixtures; no model CLI is invoked.
"""
import json
import contextlib
import hashlib
import io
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
import platform_compat as pc
import runner
import server
import test_bridge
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
        if pc.IS_WINDOWS:
            env.update({k: v for k, v in pc.windows_essential_env().items() if not k.endswith('_PROXY')})
            env.update(PATH=runner.default_path(), TEMP=str(self.root), TMP=str(self.root),
                       USERPROFILE=str(self.root), GIT_CONFIG_NOSYSTEM='1', GIT_CONFIG_GLOBAL=pc.DEVNULL_PATH)
        patch = mock.patch.dict(os.environ, env, clear=True)
        patch.start()
        self.addCleanup(patch.stop)
        for module in (runner, worktree):
            patch = mock.patch.object(module, 'STATE', self.root / 'state')
            patch.start()
            self.addCleanup(patch.stop)
        self.jid = 'a' * 32

    def repo(self, name='repo'):
        repo = self.root / name
        repo.mkdir()
        def git(*args):
            return subprocess.check_output(['git', '-C', str(repo), *args],
                                           stderr=subprocess.PIPE, env=worktree.safe_git_env()).decode().strip()
        git('init')
        git('checkout', '-b', 'main')
        git('config', 'user.email', 'fixture@localhost')
        git('config', 'user.name', 'Stage Fixture')
        (repo / 'tracked.txt').write_bytes(b'base\n')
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


class WorkspaceStatusTests(_Fixture):
    def status(self, repo):
        return server.execute('workspace_status', dict(repo_path=str(repo)))

    @contextlib.contextmanager
    def unchanged_state(self):
        def inventory():
            entries = {}
            for p in [runner.STATE, *runner.STATE.rglob('*')]:
                st = p.stat()
                content = None
                if p.is_file():
                    # Win32 mandatory locks prevent reading even from this process.
                    content = ('lock', st.st_size) if pc.IS_WINDOWS and p.suffix == '.lock' else p.read_bytes()
                entries[p] = (st.st_mtime_ns, st.st_mode, st.st_size, content)
            return entries
        before = inventory()
        with mock.patch.object(jobs, 'reconcile', side_effect=AssertionError('unexpected reconcile')), \
                mock.patch.object(runner, 'private_dir', side_effect=AssertionError('unexpected private_dir')):
            yield
        self.assertEqual(inventory(), before)

    def external_candidate(self):
        repo, git = self.repo()
        with mock.patch.object(worktree, 'uid_tmp_root', return_value=self.root):
            rec = worktree.create(str(repo), worktree_root=str(self.root / 'trees'))
        return repo, git, rec['worktree_path'], rec['branch_name']

    def test_orphan_status_requires_absent_directory_registration_branch_and_refs(self):
        repo, git, path, branch = self.external_candidate()
        mp = worktree.manifest_path(path)
        pre_resume = json.loads(mp.read_text())
        digest = worktree.candidate_digest(path, 'base', pre_resume['base_sha'])['candidate_digest']
        ref = worktree.prepare_resume(str(repo), path, digest)['snapshot_ref']
        rec = json.loads(mp.read_text())

        def check(state):
            with self.unchanged_state():
                row = self.status(repo)
            self.assertEqual(row['state'], state, row)
            if state == 'unknown':
                self.assertIn('worktree:' + path, row['blocking_items'])
            else:
                self.assertEqual(row['owned_worktrees'], [path] if state == 'busy' else [])
                self.assertNotIn('blocking_items', row)
                self.assertNotIn('blocking_items_truncated', row)

        git('worktree', 'remove', '--force', path)
        git('branch', '-D', branch)
        check('busy')
        rec.pop('snapshot_oids')
        mp.write_text(json.dumps(rec))
        check('unknown')
        git('update-ref', '-d', ref)
        git('symbolic-ref', ref, 'refs/heads/nowhere')
        check('unknown')
        git('symbolic-ref', '--delete', ref)
        check('idle')
        # Unlisted snapshot ref surviving a mid-resume crash must never report idle (unknown on legacy manifest, busy on fresh manifest).
        head = git('rev-parse', 'HEAD')
        unlisted = worktree.SNAPSHOT_REF_PREFIX + worktree._snapshot_key(rec) + '/9'
        git('update-ref', unlisted, head)
        try:
            check('unknown')
            mp.write_text(json.dumps(pre_resume))
            check('busy')
        finally:
            git('update-ref', '-d', unlisted)
            mp.write_text(json.dumps(rec))
        check('idle')
        rec['snapshot_refs'] = ['invalid']
        mp.write_text(json.dumps(rec))
        check('unknown')

    def test_orphan_registration_branch_broken_symlink_and_unverifiable_path(self):
        repo, git, path, branch = self.external_candidate()
        Path(path).rename(self.root / 'moved')
        git('update-ref', '-d', 'refs/heads/' + branch)
        self.assertEqual(self.status(repo)['state'], 'busy')
        with self.assertRaises(runner.BridgeError):
            worktree.cleanup(str(repo), path, branch)
        git('worktree', 'prune', '--expire=now')
        git('branch', branch)
        self.assertEqual(self.status(repo)['state'], 'busy')
        with self.assertRaises(runner.BridgeError):
            worktree.cleanup(str(repo), path, branch)
        git('branch', '-D', branch)
        real_lstat = os.lstat
        real_git = worktree.git
        def denied(p, *args, **kwargs):
            if str(p) == path:
                raise PermissionError('secret detail')
            return real_lstat(p, *args, **kwargs)
        def failed(root, *args):
            if args[0] == 'branch':
                raise runner.BridgeError('secret detail')
            return real_git(root, *args)
        for patch in (mock.patch.object(os, 'lstat', side_effect=denied),
                      mock.patch.object(worktree, 'git', side_effect=failed)):
            with patch:
                row = self.status(repo)
            self.assertEqual(row['state'], 'unknown')
            self.assertEqual(row['blocking_items'], ['worktree:' + path])
        test_bridge.directory_link(Path(path), self.root / 'missing')
        self.assertEqual(self.status(repo)['state'], 'unknown' if pc.IS_WINDOWS else 'busy')
        self.assertEqual(json.loads(worktree.manifest_path(path).read_text())['state'], 'active')

    def test_orphan_activity_keeps_external_target_owned_and_blocks_cleanup(self):
        repo, git, path, branch = self.external_candidate()
        git('worktree', 'remove', '--force', path)
        git('branch', '-D', branch)
        def check():
            with self.unchanged_state():
                row = self.status(repo)
            self.assertEqual(row['state'], 'busy')
            self.assertEqual(row['owned_worktrees'], [path])
            self.assertTrue(row['active_jobs'])
            with self.assertRaises(runner.BridgeError):
                worktree.cleanup(str(repo), path, branch)
            self.assertEqual(json.loads(worktree.manifest_path(path).read_text())['state'], 'active')
        with jobs.active_sync_review(str(Path(path).parent), 'codex'):
            check()
        for mode in ('land', 'verify'):
            self.receipt(mode=mode, repo_path=str(repo), worktree_path=str(repo), worker_pid=os.getpid())
            with self.subTest(mode=mode), self.assertRaisesRegex(runner.BridgeError, 'active or unsettled job'):
                worktree.cleanup(str(repo), path, branch)
        # A parent verification target covers an absent worktree even without an explicit candidate.
        self.receipt(mode='verify', worker_pid=os.getpid())
        with mock.patch.object(jobs, 'worker_state', return_value='alive'):
            check()
        for status in ('running', 'unsettled'):
            self.receipt(mode='review', cwd=path + '/child', repo_path=None, worktree_path='',
                         status=status, worker_pid=os.getpid(), launch_pending=True)
            with mock.patch.object(jobs, 'worker_state', return_value='alive'):
                check()

    def test_sibling_task_does_not_reclaim_or_block_cleanup_of_missing_worktree(self):
        repo, git = self.repo()
        root = str(repo / 'local' / 'worktrees.noindex')
        old = worktree.create(str(repo), worktree_root=root)
        sibling = worktree.create(str(repo), worktree_root=root)['worktree_path']
        path, branch = old['worktree_path'], old['branch_name']
        git('worktree', 'remove', '--force', path)
        git('branch', '-D', branch)
        self.receipt(mode='task', repo_path=str(repo), worktree_path=sibling, cwd=sibling, worker_pid=os.getpid())
        with self.unchanged_state():
            row = self.status(repo)
        self.assertEqual(row['state'], 'busy')
        self.assertEqual(row['active_jobs'], [self.jid])
        self.assertEqual(row['owned_worktrees'], [sibling])
        with mock.patch.object(jobs, 'worker_state', return_value='alive'):
            self.assertTrue(worktree.cleanup(str(repo), path, branch)['cleaned'])
        self.assertEqual(json.loads(worktree.manifest_path(path).read_text())['state'], 'removed')
        self.assertTrue(Path(sibling).is_dir())

    def test_blocking_items_are_bounded_sorted_and_locator_only(self):
        repo, _ = self.repo()
        with mock.patch.object(worktree, 'repository', side_effect=PermissionError('secret')):
            self.assertEqual(self.status(repo)['blocking_items'], ['repo:' + str(repo)])
        with mock.patch.object(jobs, '_landing_lock_status', side_effect=PermissionError('secret')):
            self.assertEqual(self.status(repo)['blocking_items'], ['landing_lock:main'])
        for directory, kind, control in (('worktrees', 'manifest', '\n'), ('jobs', 'job', '\t'),
                                         ('sync-reviews', 'sync_review', '\r')):
            filename = 'bad' + control + 'file.json'
            self.assertEqual(jobs._blocking_item(kind, filename), kind + ':badfile.json')
            if pc.IS_WINDOWS:
                filename = 'bad_' + kind + '.json'
            (runner.private_dir(runner.STATE / directory) / filename).write_text('secret')
        row = self.status(repo)
        items = row['blocking_items']
        self.assertEqual([v.split(':')[0] for v in items], ['job', 'manifest', 'sync_review'])
        self.assertTrue(all(v.isprintable() and 'secret' not in v and len(v) <= 256 for v in items))
        self.assertNotIn('blocking_items_truncated', row)
        ids = ['%032x' % i for i in range(25)]
        jobs.atomic(runner.STATE / 'jobs' / 'recent.json', ids[::-1] + ids)
        with self.unchanged_state():
            row = self.status(repo)
        self.assertEqual(row['blocking_items'], ['job:' + jid for jid in ids[:20]])
        self.assertTrue(row['blocking_items_truncated'])

    def test_disjoint_terminal_history_is_read_only_for_status_and_inspect(self):
        repo, _, path, _ = self.external_candidate()
        idle, _ = self.repo('idle')
        other = str(self.root / 'other')
        jp = jobs.job_path(self.jid)
        rp = jp.with_suffix('.result.json')
        jobs.record_recent(self.jid)

        def check():
            with self.unchanged_state():
                self.assertEqual(self.status(idle)['state'], 'idle')
                self.assertEqual(self.status(repo)['state'], 'busy')
                self.assertTrue(server.execute('candidate_inspect', dict(repo_path=str(repo), worktree_path=path))['ok'])

        self.receipt(status='done', repo_path=other, worktree_path=other)
        check()
        rp.write_text('{')
        records = jobs._workspace_records
        with mock.patch.object(jobs, '_workspace_records', side_effect=lambda *args: reversed(list(records(*args)))):
            check()
        jobs.atomic(rp, dict(ok=False, terminal_status='failed'))
        check()
        self.receipt(status='done', repo_path=other, worktree_path=other, ok=False)
        check()
        jp.rename(self.root / 'archived')
        for locator in (dict(repo_path=other), dict(candidates=[dict(worktree_path=other)])):
            jobs.atomic(rp, dict(ok=False, terminal_status='failed', **locator))
            check()

    def test_inspect_classifies_blockers_without_leaking_private_metadata(self):
        repo, _, path, _ = self.external_candidate()
        jp = jobs.job_path(self.jid)
        rp = jp.with_suffix('.result.json')
        self.receipt(repo_path=str(repo), worktree_path=path, status='done', title='secret')
        args = dict(repo_path=str(repo), worktree_path=path)

        def blocked(*causes):
            with self.unchanged_state(), self.assertRaises(runner.BridgeError) as caught:
                server.execute('candidate_inspect', args)
            self.assertEqual(str(caught.exception),
                             'corrupt or unreadable job state; manual reconciliation required (' +
                             ', '.join(sorted(causes)) + ')')

        blocked('missing_result')
        rp.write_text('secret')
        blocked('unreadable_result')
        jobs.atomic(rp, dict(ok=False, terminal_status='failed'))
        blocked('invalid_pair')
        self.receipt(repo_path=str(repo), worktree_path='secret', status='done')
        blocked('invalid_paths')
        jobs.atomic(jobs.job_path('b' * 32), dict(job_id='b' * 32, status='secret',
                                                repo_path=str(repo), worktree_path=path))
        jobs.record_recent('c' * 32)
        blocked('invalid_paths', 'invalid_metadata', 'recent_orphan')
        jp.write_text('secret')
        blocked('unreadable_job', 'invalid_metadata', 'recent_orphan')

    def test_inspect_terminal_sibling_isolated_from_result_damage_only(self):
        repo, _ = self.repo()
        path = worktree.create(str(repo))['worktree_path']
        self.assertIn(repo, Path(path).parents)
        sibling = str(Path(path).with_name('old-sibling'))
        args = dict(repo_path=str(repo), worktree_path=path)
        jp = jobs.job_path(self.jid)
        rp = jp.with_suffix('.result.json')
        task = dict(job_id=self.jid, status='done', repo_path=str(repo), worktree_path=sibling)
        review = dict(task, mode='review', cwd=sibling, worktree_path='')
        jobs.atomic(jp, task)
        for missing in (True, False):
            if not missing:
                rp.write_text('unreadable')
            with self.subTest(missing=missing), self.unchanged_state():
                self.assertTrue(server.execute('candidate_inspect', args)['ok'])
                self.assertEqual(self.status(repo)['state'], 'unknown')
        jobs.atomic(rp, dict(ok=False, terminal_status='failed'))

        for row in (task, review, dict(task, mode='task', owned_worktrees=[sibling])):
            jobs.atomic(jp, row)
            with self.subTest(row=row), self.unchanged_state():
                self.assertTrue(server.execute('candidate_inspect', args)['ok'])
                self.assertEqual(self.status(repo)['state'], 'unknown')
                with self.assertRaises(runner.BridgeError):
                    jobs._readonly_active_job_for_worktree(path, repo_path=str(repo))

        for edits in (dict(mode='verify'), dict(mode='land'), dict(mode='unknown'),
                      dict(full_access=True), dict(status='running'), dict(status='unsettled'),
                      dict(launch_pending=True), dict(ok=False), dict(unsettled=True),
                      dict(worktree_path=path), dict(owned_worktree=str(Path(path).parent)),
                      dict(owned_worktrees=[path]), dict(candidates=[dict(worktree_path=path)]),
                      dict(cwd=path), dict(cwd='relative'), dict(repo_path=str(repo.parent))):
            jobs.atomic(jp, dict(task, **edits))
            with self.subTest(edits=edits), self.unchanged_state(), self.assertRaises(runner.BridgeError):
                server.execute('candidate_inspect', args)

    def test_inspect_terminal_landing_requires_disjoint_explicit_targets(self):
        repo, _ = self.repo()
        path = worktree.create(str(repo))['worktree_path']
        sibling = str(Path(path).with_name('prior-candidate'))
        args = dict(repo_path=str(repo), worktree_path=path)
        jp = jobs.job_path(self.jid)
        rp = jp.with_suffix('.result.json')
        land = dict(job_id=self.jid, status='done', mode='land', worktree_path=str(repo),
                    repo_path=str(repo), candidates=[dict(worktree_path=sibling)])
        jobs.atomic(rp, dict(summary='legacy'))
        for row in (land, dict(land, full_access=True, run_kind='landing', owned_worktrees=[sibling])):
            jobs.atomic(jp, row)
            with self.subTest(row=row), self.unchanged_state():
                self.assertTrue(server.execute('candidate_inspect', args)['ok'])
                self.assertEqual(self.status(repo)['state'], 'unknown')
                with self.assertRaises(runner.BridgeError):
                    jobs._readonly_active_job_for_worktree(path, repo_path=str(repo))

        for edits in (dict(mode='verify'), dict(run_kind='verify'), dict(candidates=[]),
                      dict(candidates=[{}]), dict(candidates=[dict(worktree_path='relative')]),
                      dict(candidates=[dict(worktree_path=sibling), dict(worktree_path=path)]),
                      dict(worktree_path=sibling), dict(cwd=path), dict(owned_worktrees=[str(repo)]),
                      dict(owned_worktree=str(Path(path) / 'sub')), dict(manifest_release_pending=True)):
            jobs.atomic(jp, dict(land, **edits))
            with self.subTest(edits=edits), self.unchanged_state(), self.assertRaises(runner.BridgeError):
                server.execute('candidate_inspect', args)
        jobs.atomic(jp, land)
        for result in (dict(launch_pending=True), dict(unsettled=True), dict(terminal_status='running'),
                       dict(cwd=path), dict(worktree_path='relative'), dict(owned_worktrees=[str(repo)])):
            jobs.atomic(rp, result)
            with self.subTest(result=result), self.unchanged_state(), self.assertRaises(runner.BridgeError):
                server.execute('candidate_inspect', args)

    def test_failed_and_cancelled_jobs_can_settle_without_a_result(self):
        repo, _ = self.repo()
        for status, extra in (('failed', dict(reconciled_crash=True)),
                              ('failed', dict(settled_from_unsettled=True)), ('cancelled', {})):
            self.receipt(status=status, phase=status, repo_path=str(repo), worktree_path=str(repo), **extra)
            with self.subTest(status=status, extra=extra), self.unchanged_state():
                self.assertEqual(self.status(repo)['state'], 'idle')

    def test_unproven_terminal_history_blocks_both_status_and_inspect(self):
        repo, _, path, _ = self.external_candidate()
        jp = jobs.job_path(self.jid)
        rp = jp.with_suffix('.result.json')
        other = str(self.root / 'other')
        def check():
            with self.unchanged_state():
                with self.assertRaises(runner.BridgeError):
                    server.execute('candidate_inspect', dict(repo_path=str(repo), worktree_path=path))
                row = self.status(repo)
            self.assertEqual(row['state'], 'unknown')
            self.assertIn('unsafe_jobs', row['reasons'])
            self.assertEqual(row['blocking_items'], ['job:' + self.jid])

        self.receipt(status='done', repo_path=str(repo), worktree_path=path)
        check()
        for status in ('failed', 'cancelled', 'timed_out'):
            with self.subTest(status=status):
                self.receipt(status=status, repo_path=str(repo), worktree_path=path)
                rp.write_text('{')
                check()
                jobs.atomic(rp, dict(ok=True, terminal_status='done'))
                check()
        self.receipt(status='done', repo_path=str(repo), worktree_path=path)
        rp.write_text('{')
        check()
        jobs.atomic(rp, dict(ok=False, terminal_status='failed'))
        check()
        jobs.atomic(rp, dict(ok=True, cwd=other))
        jp.write_text('{')
        check()
        jobs.atomic(jp, dict(job_id=self.jid, status='done'))
        check()
        for invalid in (dict(cwd=''), dict(owned_worktrees=['relative']),
                        dict(candidates=[dict(worktree_path=None)])):
            self.receipt(status='done', repo_path=other, worktree_path=other, **invalid)
            check()
        jp.rename(self.root / 'archived')
        for data in ({}, dict(cwd=path), dict(cwd=other, repo_path=None), dict(cwd=other, unsettled=True),
                     dict(cwd=other, terminal_status='unsettled'), dict(cwd=other, candidates=[{}])):
            jobs.atomic(rp, dict(ok=True, **data))
            check()
        jobs.atomic(rp, dict(ok=False, cwd=other, launch_pending=True))
        check()
        rp.write_text('{')
        check()
        rp.rename(self.root / 'archived-result')
        jobs.record_recent(self.jid)
        check()

    def test_running_dead_unsettled_and_terminal_receipts_are_observed_without_writes(self):
        repo, _ = self.repo()
        for status, pid in (('running', os.getpid()), ('running', 999999), ('unsettled', 999999), ('done', 999999)):
            with self.subTest(status=status, pid=pid):
                self.receipt(repo_path=str(repo), worktree_path=str(repo), status=status, worker_pid=pid)
                jobs.progress_path(self.jid).write_text('{"stage":"waiting"}')
                jobs.record_recent(self.jid)
                if status == 'done':
                    jobs.atomic(jobs.job_path(self.jid).with_suffix('.result.json'), dict(ok=True, terminal_status='done'))
                def inventory():
                    return {p: (p.stat().st_mtime_ns, p.stat().st_mode, p.read_bytes() if p.is_file() else None)
                            for p in runner.STATE.rglob('*')}
                before = inventory()
                with mock.patch.object(jobs, 'reconcile', side_effect=AssertionError('unexpected reconcile')), \
                        mock.patch.object(runner, 'private_dir', side_effect=AssertionError('unexpected private_dir')):
                    row = self.status(repo)
                self.assertEqual(inventory(), before)
                self.assertEqual(row['state'], 'idle' if status == 'done' else 'busy')
                self.assertEqual(row['active_jobs'], [] if status == 'done' else [self.jid])
                if status == 'running' and pid == 999999:
                    self.assertIn('needs_reconcile', row['reasons'])

    def test_review_jobs_match_only_target_repo_or_its_external_candidates(self):
        repo, _ = self.repo()
        self.receipt(mode='review', repo_path=None, worktree_path='', cwd=str(self.root / 'repo-other'),
                     owned_worktree=None)
        self.assertEqual(self.status(repo)['state'], 'idle')
        self.receipt(mode='review', repo_path=None, worktree_path='', cwd=str(repo / 'sub'))
        self.assertEqual(self.status(repo)['active_jobs'], [self.jid])
        with mock.patch.object(worktree, 'uid_tmp_root', return_value=self.root):
            rec = worktree.create(str(repo), worktree_root=str(self.root / 'trees'))
        wt = rec['worktree_path']
        self.receipt(mode='review', repo_path=None, worktree_path='', cwd=wt, owned_worktrees=[wt])
        self.assertEqual(self.status(repo)['active_jobs'], [self.jid])
        self.receipt(mode='land', candidates=[dict(worktree_path=wt)])
        self.assertEqual(self.status(repo)['active_jobs'], [self.jid])

    def test_corrupt_receipts_override_busy_including_symlink_fifo_and_oversize(self):
        repo, _ = self.repo()
        self.receipt(repo_path=str(repo), worktree_path=str(repo))
        other = 'b' * 32
        path = jobs.job_path(other)
        valid = json.dumps(dict(job_id=other, status='done')).encode()
        for raw in (b'{', b'[]', b'\xff', b'{}', valid + b' ' * (1024 * 1024),
                    json.dumps(dict(job_id=self.jid, status='done')).encode(),
                    json.dumps(dict(job_id=other, status='running')).encode(),
                    json.dumps(dict(job_id=other, status=[])).encode()):
            path.write_bytes(raw)
            self.assertEqual(self.status(repo)['state'], 'unknown')
        path.rename(self.root / 'old')
        if not pc.IS_WINDOWS:
            os.mkfifo(path)
            self.assertEqual(self.status(repo)['state'], 'unknown')
            path.rename(self.root / 'pipe')
        (self.root / 'old').write_bytes(valid)
        test_bridge.file_link(path, self.root / 'old')
        self.assertEqual(self.status(repo)['state'], 'unknown')
        self.assertTrue(path.is_symlink())

    def test_unknown_on_incomplete_dead_job_or_unreadable_or_unsafe_jobs_dir(self):
        repo, _ = self.repo()
        receipt = self.receipt(repo_path=str(repo), worktree_path=str(repo))
        path = jobs.job_path(self.jid)
        receipt.pop('recent_events')
        jobs.atomic(path, receipt)
        row = self.status(repo)
        self.assertEqual(row['state'], 'unknown')
        self.assertIn('needs_reconcile', row['reasons'])
        self.receipt(status='done')
        if not pc.IS_WINDOWS:
            real_open = os.open
            def unreadable(name, flags, *args, **kwargs):
                if name == path.name:
                    raise PermissionError
                return real_open(name, flags, *args, **kwargs)
            with mock.patch.object(os, 'open', side_effect=unreadable):
                self.assertEqual(self.status(repo)['state'], 'unknown')
            path.parent.chmod(0o770)
            self.assertEqual(self.status(repo)['state'], 'unknown')
            self.assertEqual(path.parent.stat().st_mode & 0o777, 0o770)

        else:
            with mock.patch.object(pc.PinnedDir, 'read_regular_file', side_effect=PermissionError):
                self.assertEqual(self.status(repo)['state'], 'unknown')
            with mock.patch.object(pc, 'verify_owner', side_effect=PermissionError):
                self.assertEqual(self.status(repo)['state'], 'unknown')
    def test_deleted_unrelated_repo_does_not_block_workspace_status(self):
        repo, _ = self.repo()
        path = self.root / 'other-tree'
        mp = worktree.manifest_path(path)
        record = dict(repo_path=str(self.root / 'other'), worktree_path=str(path), branch_name='ai-bridge/foo',
                      state='active', run_id='foo', base_sha='a' * 40)
        for metadata in (dict(snapshot_refs=[], snapshot_oids={}), dict(snapshot_refs=['refs/ai-bridge-snap/foo/1'])):
            mp.write_text(json.dumps(dict(record, **metadata)))
            with self.subTest(metadata=metadata), self.unchanged_state():
                self.assertEqual(self.status(repo)['state'], 'idle')

    def test_corrupt_snapshot_metadata_in_other_manifest_is_unknown(self):
        repo, _ = self.repo()
        path = self.root / 'other-tree'
        mp = worktree.manifest_path(path)
        record = dict(repo_path=str(self.root / 'other'), worktree_path=str(path), branch_name='ai-bridge/foo',
                      state='active', run_id='foo', base_sha='a' * 40)
        for metadata in (dict(snapshot_refs=['refs/ai-bridge-snap/foo/1'], snapshot_oids=[]),
                         dict(snapshot_refs=[], resume_count=1),
                         dict(snapshot_refs=['invalid']), dict(snapshot_refs={})):
            mp.write_text(json.dumps(dict(record, **metadata)))
            with self.subTest(metadata=metadata):
                row = self.status(repo)
                self.assertEqual(row['state'], 'unknown')
                self.assertEqual(row['blocking_items'], ['worktree:' + str(path)])

    def test_owned_candidate_and_its_own_repository_are_busy_until_removed(self):
        repo, _ = self.repo()
        with mock.patch.object(worktree, 'uid_tmp_root', return_value=self.root):
            rec = worktree.create(str(repo), worktree_root=str(self.root / 'trees'))
        path = rec['worktree_path']
        mp = worktree.manifest_path(path)
        before = mp.read_bytes()
        for target in (repo, path):
            row = self.status(target)
            self.assertEqual(row['state'], 'busy')
            self.assertEqual(row['owned_worktrees'], [path])
        self.assertEqual(mp.read_bytes(), before)
        self.assertFalse((runner.STATE / 'jobs').exists())
        worktree.cleanup(str(repo), path, rec['branch_name'])
        self.assertEqual(self.status(repo)['state'], 'idle')

    def test_unsafe_manifest_or_state_directory_never_reports_idle(self):
        repo, _ = self.repo()
        outside = self.root / 'outside'
        outside.mkdir()
        for name in ('state', 'worktrees', 'jobs', 'parent'):
            with self.subTest(name=name):
                root = self.root / name
                if name == 'parent':
                    test_bridge.directory_link(root, outside)
                    state = root / 'sub'
                elif name == 'state':
                    test_bridge.directory_link(root, outside)
                    state = root
                else:
                    state = root
                    state.mkdir(mode=0o700)
                    test_bridge.directory_link(state / name, outside)
                with mock.patch.object(runner, 'STATE', state), mock.patch.object(worktree, 'STATE', state):
                    self.assertEqual(self.status(repo)['state'], 'unknown')
        self.assertEqual(list(outside.iterdir()), [])

    def test_invalid_manifests_fail_closed_even_outside_repo(self):
        repo, _ = self.repo()
        mp = worktree.manifest_path(self.root / 'unrelated')
        for raw in ('{', '[]', '{}', '{"state":"active"}', ' ' * (1024 * 1024) + '{}'):
            mp.write_text(raw)
            self.assertEqual(self.status(repo)['state'], 'unknown')
        real = self.root / 'manifest'
        mp.rename(real)
        test_bridge.file_link(mp, real)
        self.assertEqual(self.status(repo)['state'], 'unknown')
        self.assertTrue(mp.is_symlink())

    def test_idle_and_depth_guard_leave_absent_state_absent_even_through_server(self):
        repo, _ = self.repo()
        os.environ.pop('AI_BRIDGE_ALLOW_FULL_ACCESS')
        with mock.patch.dict(os.environ, {'AI_BRIDGE_DEPTH': '1'}), self.assertRaises(runner.BridgeError):
            jobs.workspace_status(dict(repo_path=str(repo)))
        sink = io.BytesIO()
        bridge = server.Server('agy', server.Transport(io.BytesIO(), sink))
        bridge.call(1, 'workspace_status', {'repo_path': str(repo)}, threading.Event())
        row = json.loads(json.loads(sink.getvalue())['result']['content'][0]['text'])
        self.assertEqual(row, dict(ok=True, state='idle', repo_path=str(repo), branch='main',
                                   landing_lock_present=False, active_jobs=[], owned_worktrees=[], reasons=[]))
        self.assertFalse(runner.STATE.exists())
        self.assertFalse((repo / 'local').exists())
        with self.assertRaises(runner.BridgeError):
            self.status(repo / '.git')

    def test_landing_lock_uses_main_root_and_exact_branch_and_detached_is_busy(self):
        repo, git = self.repo()
        sibling = self.root / 'linked'
        git('worktree', 'add', '-b', 'topic/one', str(sibling))
        slug = hashlib.sha256(b'topic/one').hexdigest()
        lock = repo / 'local' / 'locks' / ('landing-' + slug + '.lock')
        lock.mkdir(parents=True)
        self.assertEqual(self.status(repo)['state'], 'idle')
        row = self.status(sibling)
        self.assertEqual((row['branch'], row['state'], row['landing_lock_present']), ('topic/one', 'busy', True))
        git('checkout', '--detach')
        row = self.status(repo)
        self.assertEqual((row['branch'], row['state'], row['landing_lock_present']), (None, 'busy', True))
        self.assertTrue(lock.is_dir())
        self.assertFalse(runner.STATE.exists())

    @unittest.skipIf(pc.IS_WINDOWS, 'POSIX ownership and permission bits')
    def test_landing_lock_owner_with_shared_group_umask(self):
        lock = self.root / 'landing.lock'
        owner = lock / 'owner'
        old_mask = os.umask(0o002)
        try:
            lock.mkdir()
            owner.write_bytes(b'owner_token=shared\n')
        finally:
            os.umask(old_mask)
        self.assertEqual(lock.stat().st_mode & 0o777, 0o775)
        self.assertEqual(owner.stat().st_mode & 0o777, 0o664)
        self.assertEqual(jobs._read_lock_owner(lock), 'shared')
        with mock.patch.object(os, 'getuid', return_value=os.getuid() + 1):
            self.assertIsNone(jobs._read_lock_owner(lock))
        owner.chmod(0o666)
        self.assertIsNone(jobs._read_lock_owner(lock))
        owner.chmod(0o664)
        owner.write_bytes(b'owner_token=shared\n' + b'x' * 4096)
        self.assertIsNone(jobs._read_lock_owner(lock))
        owner.rename(lock / 'target')
        (lock / 'target').write_bytes(b'owner_token=shared\n')
        owner.symlink_to('target')
        self.assertIsNone(jobs._read_lock_owner(lock))

    def test_under_lock_owner_token_and_ambiguous_bare_branch_hashing(self):
        repo, git = self.repo()
        # Ambiguous branch+tag `foo` AND literal branch `refs/heads/foo` must hash exact bare branch names.
        git('tag', 'foo')
        git('checkout', '-b', 'foo')
        foo_slug = hashlib.sha256(b'foo').hexdigest()
        # Missing lock when lock_owner_token is supplied MUST fail closed to busy (never idle!).
        missing = server.execute('workspace_status', dict(repo_path=str(repo), lock_owner_token='tok-123'))
        self.assertEqual((missing['state'], missing['landing_lock_present'], missing['landing_lock_owned']),
                         ('busy', False, False))
        self.assertIn('landing_lock_missing', missing['reasons'])
        lock = repo / 'local' / 'locks' / ('landing-' + foo_slug + '.lock')
        lock.mkdir(parents=True)
        # Canonical metadata-bearing owner format with `owner_token=<token>` must verify cleanly.
        (lock / 'owner').write_text('session=s1\npid=123\nowner_token=tok-123\n')
        # Without owner token -> busy; wrong token -> busy; matching token -> idle + landing_lock_owned=True.
        self.assertEqual(self.status(repo)['state'], 'busy')
        wrong = server.execute('workspace_status', dict(repo_path=str(repo), lock_owner_token='wrong'))
        self.assertEqual((wrong['state'], wrong['landing_lock_owned']), ('busy', False))
        owned = server.execute('workspace_status', dict(repo_path=str(repo), lock_owner_token='tok-123'))
        self.assertEqual((owned['branch'], owned['state'], owned['landing_lock_present'], owned['landing_lock_owned']),
                         ('foo', 'idle', True, True))
        # Literal branch named `refs/heads/foo` must hash `refs/heads/foo`, never stripped to `foo`.
        git('checkout', '-b', 'refs/heads/foo')
        row = self.status(repo)
        self.assertEqual((row['branch'], row['state']), ('refs/heads/foo', 'idle'))
        lit_slug = hashlib.sha256(b'refs/heads/foo').hexdigest()
        lit_lock = repo / 'local' / 'locks' / ('landing-' + lit_slug + '.lock')
        lit_lock.mkdir(parents=True)
        (lit_lock / 'owner').write_text('tok-lit\n')
        self.assertEqual(self.status(repo)['state'], 'busy')
        lit_owned = server.execute('workspace_status', dict(repo_path=str(repo), lock_owner_token='tok-lit'))
        self.assertEqual((lit_owned['state'], lit_owned['landing_lock_owned']), ('idle', True))

    def test_parent_jobs_aliases_orphan_results_and_create_failed_never_false_idle(self):
        repo, git = self.repo()
        # Parent directory job must make child repo busy (symmetric ancestry).
        self.receipt(mode='review', repo_path=None, worktree_path='', cwd=str(repo.parent))
        self.assertEqual(self.status(repo)['state'], 'busy')
        self.assertEqual(self.status(repo)['active_jobs'], [self.jid])
        jobs.job_path(self.jid).unlink()
        # Orphan unsettled .result.json must report unknown.
        other = 'c' * 32
        jobs.record_recent(other)
        jobs.atomic(jobs.job_path(other).with_suffix('.result.json'),
                    dict(ok=False, terminal_status='unsettled', unsettled=True))
        self.assertEqual(self.status(repo)['state'], 'unknown')
        jobs.job_path(other).with_suffix('.result.json').unlink()
        (runner.STATE / 'jobs' / 'recent.json').unlink()
        # Malformed landing receipt with non-string repo_path must report unknown.
        self.receipt(mode='land', repo_path=[], worktree_path=str(repo), status='done')
        self.assertEqual(self.status(repo)['state'], 'unknown')
        jobs.job_path(self.jid).unlink()
        # Pathless terminal receipt AND contradictory done + unsettled result pair must report unknown.
        jobs.atomic(jobs.job_path(self.jid), dict(job_id=self.jid, status='done', mode='land'))
        self.assertEqual(self.status(repo)['state'], 'unknown')
        self.receipt(repo_path=str(repo), worktree_path=str(repo), status='done')
        jobs.atomic(jobs.job_path(self.jid).with_suffix('.result.json'),
                    dict(ok=False, terminal_status='unsettled', unsettled=True))
        self.assertEqual(self.status(repo)['state'], 'unknown')
        jobs.job_path(self.jid).unlink()
        jobs.job_path(self.jid).with_suffix('.result.json').unlink()
        # create_failed with surviving registered worktree must report busy, not idle.
        with mock.patch.object(worktree, 'uid_tmp_root', return_value=self.root):
            rec = worktree.create(str(repo), worktree_root=str(self.root / 'trees'))
        mp = worktree.manifest_path(rec['worktree_path'])
        m = json.loads(mp.read_text())
        m['state'] = 'create_failed'
        mp.write_text(json.dumps(m))
        self.assertEqual(self.status(repo)['state'], 'busy')

    def test_binary_stdio_crlf_handshake_tools_and_workspace(self):
        repo, _ = self.repo()
        for framing in ('ndjson', 'content-length'):
            with self.subTest(framing=framing):
                requests = io.BytesIO()
                transport = server.Transport(io.BytesIO(), requests)
                transport.framing = framing
                transport.send(dict(jsonrpc='2.0', id=1, method='initialize',
                                    params=dict(protocolVersion=server.VERSIONS[0])))
                transport.send(dict(jsonrpc='2.0', method='notifications/initialized'))
                transport.send(dict(jsonrpc='2.0', id=2, method='tools/list'))
                transport.send(dict(jsonrpc='2.0', id='检查', method='tools/call',
                                    params=dict(name='workspace_status', arguments=dict(repo_path=str(repo)))))
                payload = requests.getvalue()
                if framing == 'ndjson':
                    payload = payload.replace(b'\n', b'\r\n')
                proc = subprocess.run([sys.executable, server.__file__, '--mode', 'codex'],
                                      input=payload, capture_output=True, check=True, timeout=30)
                self.assertNotIn(b'\r\r\n', proc.stdout)
                if framing == 'ndjson':
                    self.assertNotIn(b'\r', proc.stdout)
                response = server.Transport(io.BytesIO(proc.stdout), io.BytesIO())
                self.assertEqual(response.read()['result']['serverInfo']['version'], '1.11.0')
                self.assertIn('workspace_status', [t['name'] for t in response.read()['result']['tools']])
                reply = response.read()
                self.assertEqual(reply['id'], '检查')
                self.assertEqual(json.loads(reply['result']['content'][0]['text'])['state'], 'idle')
                self.assertIs(response.read(), server.EOF)
                self.assertFalse(runner.STATE.exists())

    def test_readonly_inspection_rejects_redirected_workspace_and_candidate(self):
        repo, _, path, _ = self.external_candidate()
        alias = self.root / 'redirect'
        test_bridge.directory_link(alias, Path(path))
        with self.unchanged_state():
            self.assertTrue(jobs.inspect_candidate(dict(repo_path=str(repo), worktree_path=path))['ok'])
            with self.assertRaises(runner.BridgeError):
                jobs.inspect_candidate(dict(repo_path=str(repo), worktree_path=str(alias)))
            if pc.IS_WINDOWS:
                self.assertEqual(self.status(alias)['state'], 'unknown')
                self.assertTrue(jobs._paths_same_entry(path, path.swapcase()))
                self.assertTrue(jobs._paths_overlap(Path(path) / 'child', path.swapcase()))

    def test_end_to_end_initialize_then_workspace_status_writes_zero_state(self):
        repo, _ = self.repo()
        sink = io.BytesIO()
        bridge = server.Server('codex', server.Transport(io.BytesIO(), sink))
        bridge.dispatch(dict(jsonrpc='2.0', id=1, method='initialize', params=dict(protocolVersion='2025-11-25')))
        bridge.dispatch(dict(jsonrpc='2.0', method='notifications/initialized', params={}))
        bridge.call(2, 'workspace_status', {'repo_path': str(repo)}, threading.Event())
        self.assertFalse(runner.STATE.exists())
        replies = [json.loads(line) for line in sink.getvalue().decode().splitlines()]
        self.assertEqual(replies[0]['result']['serverInfo']['version'], '1.11.0')
        payload = json.loads(replies[1]['result']['content'][0]['text'])
        self.assertEqual(payload['state'], 'idle')

    def test_sync_review_lock_probe_is_nonblocking_and_read_only(self):
        repo, _ = self.repo()
        with jobs.active_sync_review(str(repo), 'codex') as tracker:
            rec = tracker.rec.copy()
            with mock.patch.object(jobs, '_ACTIVE_SYNC_REVIEWS', set()), self.unchanged_state():
                self.assertEqual(self.status(repo)['state'], 'busy')
        base = runner.STATE / 'sync-reviews' / rec['review_id']
        os.close(pc.open_lock_file(base.with_suffix('.lock')))
        jobs.atomic(base.with_suffix('.json'), rec)
        with self.unchanged_state():
            self.assertEqual(self.status(repo)['state'], 'idle')

    def test_r3_workspace_aliases_sync_review_receipt_pairs_and_strict_tokens(self):
        repo, _ = self.repo()
        # Case-insensitive filesystem alias check (when OS treats repo and REPO as samefile).
        alt_case = repo.parent / repo.name.upper()
        if str(alt_case) != str(repo) and alt_case.exists() and os.path.samefile(repo, alt_case):
            self.receipt(mode='review', repo_path=None, worktree_path='', cwd=str(alt_case))
            ws = self.status(repo)
            self.assertEqual(ws['state'], 'busy')
            self.assertIn(self.jid, ws['active_jobs'])
            jobs.job_path(self.jid).unlink()
        # Synchronous review must be visible to workspace_status while executing.
        observed = []
        def fake_run_review(ctx, contract, **kw):
            observed.append(self.status(repo))
            return dict(ok=True, review='GO')
        with mock.patch.object(jobs, 'run_review', side_effect=fake_run_review):
            test_bridge.review_result('codex', dict(cwd=str(repo)))
        self.assertEqual(len(observed), 1)
        self.assertEqual(observed[0]['state'], 'busy')
        self.assertTrue(observed[0]['active_jobs'])
        self.assertEqual(self.status(repo)['state'], 'idle')
        # Contradictory terminal receipt pairs and dangling recent.json must report unknown (and unverified in view).
        for jst, term, okv in (('done', 'failed', True), ('done', 'cancelled', True), ('timed_out', 'unsettled', False)):
            with self.subTest(job=jst, term=term, ok=okv):
                self.receipt(repo_path=str(repo), worktree_path=str(repo), status=jst, phase=jst)
                jobs.atomic(jobs.job_path(self.jid).with_suffix('.result.json'),
                            dict(ok=okv, terminal_status=term))
                self.assertEqual(self.status(repo)['state'], 'unknown')
                if jst == 'done':
                    v = jobs.view(jobs.load(self.jid))
                    self.assertFalse(v['ok'])
                    self.assertTrue(v.get('result_unverified'))
                jobs.job_path(self.jid).unlink()
                jobs.job_path(self.jid).with_suffix('.result.json').unlink()
        jobs.record_recent('d' * 32)
        self.assertEqual(self.status(repo)['state'], 'unknown')
        (runner.STATE / 'jobs' / 'recent.json').unlink()
        # Lock token grammar must reject leading/trailing whitespace at both request and owner-file boundaries.
        slug = hashlib.sha256(b'main').hexdigest()
        lock = repo / 'local' / 'locks' / ('landing-' + slug + '.lock')
        lock.mkdir(parents=True)
        (lock / 'owner').write_text('owner_token= session-A\n')
        self.assertEqual(server.execute('workspace_status', dict(repo_path=str(repo), lock_owner_token='session-A'))['state'], 'busy')
        with self.assertRaises(runner.BridgeError):
            server.execute('workspace_status', dict(repo_path=str(repo), lock_owner_token=' session-A'))


class StageVerifyTests(_Fixture):
    def test_progress_add_dir_gating_for_both_sandboxed_engines(self):
        progress = jobs.progress_path(self.jid)
        for engine in ('codex', 'claude'):
            invoke = getattr(runner, engine + '_exec')
            for write, full, supplied in ((True, False, True), (False, False, True),
                                           (True, True, True), (True, False, False)):
                with self.subTest(engine=engine, write=write, full=full, supplied=supplied), \
                        mock.patch.dict(os.environ, {'AI_BRIDGE_PROGRESS_FILE': str(progress) if supplied else ''}), \
                        mock.patch.object(runner, 'run_cli', return_value=(
                            {'ok': True}, {'stdout': '{"result":"GO"}', 'stderr': ''})) as run:
                    invoke('fixture', str(self.root), 10, write=write, full_access=full)
                    args = run.call_args.args[1]
                    self.assertEqual('--add-dir' in args, write and not full and supplied)
                    if '--add-dir' in args:
                        self.assertEqual(args[args.index('--add-dir') + 1], str(progress.parent))
                        self.assertNotIn(str(runner.STATE / 'jobs'), args)

    def test_progress_directory_validation_refuses_redirects_and_permissions(self):
        good = jobs.progress_path(self.jid)
        for raw in (str(jobs.job_path(self.jid)), str(self.root / 'progress.json'),
                    str(good.parent / '..' / self.jid / 'progress.json'),
                    str(good).replace(self.jid, 'Z' * 32)):
            with mock.patch.dict(os.environ, {'AI_BRIDGE_PROGRESS_FILE': raw}):
                self.assertIsNone(runner._validated_progress_dir())
        target = self.root / 'outside'
        target.mkdir(mode=0o700)
        redirected = runner.STATE / 'progress' / ('b' * 32)
        test_bridge.directory_link(redirected, target)
        with mock.patch.dict(os.environ, {'AI_BRIDGE_PROGRESS_FILE': str(redirected / 'progress.json')}):
            self.assertIsNone(runner._validated_progress_dir())
        if not pc.IS_WINDOWS:
            good.parent.chmod(0o755)
            with mock.patch.dict(os.environ, {'AI_BRIDGE_PROGRESS_FILE': str(good)}):
                self.assertIsNone(runner._validated_progress_dir())
            good.parent.chmod(0o700)
            good.symlink_to(target / 'secret')
            with mock.patch.dict(os.environ, {'AI_BRIDGE_PROGRESS_FILE': str(good)}):
                self.assertIsNone(runner._validated_progress_dir())
        else:
            with self.subTest('reparse progress file'):
                test_bridge.file_link(good, target / 'secret')
                with mock.patch.dict(os.environ, {'AI_BRIDGE_PROGRESS_FILE': str(good)}):
                    self.assertIsNone(runner._validated_progress_dir())
        for engine in ('codex', 'claude'):
            with mock.patch.dict(os.environ, {'AI_BRIDGE_PROGRESS_FILE': str(redirected / 'progress.json')}), \
                    mock.patch.object(runner, 'run_cli', return_value=(
                        {'ok': True}, {'stdout': '{"result":"GO"}', 'stderr': ''})) as run:
                getattr(runner, engine + '_exec')('fixture', str(self.root), 10, write=True)
                self.assertNotIn('--add-dir', run.call_args.args[1])

    def test_progress_cleanup_all_leftovers_without_symlink_traversal_or_dispatch_dos(self):
        self.receipt()
        directory = jobs.progress_dir(self.jid)
        (directory / 'progress.json.tmp').write_text('temporary')
        nested = directory / 'nested' / 'deep'
        nested.mkdir(parents=True)
        (nested / 'file').write_text('leftover')
        if not pc.IS_WINDOWS:
            os.mkfifo(str(directory / 'fifo'))
        target = self.root / 'keep'
        target.mkdir()
        (target / 'data').write_text('untouched')
        if pc.IS_WINDOWS:
            (directory / 'leftover').touch()
        else:
            (directory / 'link').symlink_to(target, target_is_directory=True)
        jobs._finish(self.jid, dict(ok=True, summary='done'), 'done', threading.Event())
        self.assertFalse(directory.exists())
        self.assertEqual((target / 'data').read_text(), 'untouched')
        self.assertEqual(jobs.running_count(), 0)
        repo, _ = self.repo()
        with mock.patch.object(jobs, '_launch_worker') as launch:
            row = jobs.start_review('codex', {'cwd': str(repo)}, '')
        self.assertEqual(row['status'], 'running')
        launch.assert_called_once()

    def test_progress_cleanup_error_cannot_brick_finish_reconcile_or_dispatch(self):
        self.receipt()
        directory = jobs.progress_dir(self.jid)
        (directory / 'temp').write_text('leftover')
        with mock.patch.object(jobs, '_empty_progress_dir', side_effect=OSError('fixture permission error')):
            jobs._finish(self.jid, dict(ok=True), 'done', threading.Event())
            self.assertEqual(jobs.reconcile(self.jid)['status'], 'done')
            self.assertEqual(jobs.running_count(), 0)
        jobs._clear_signals(self.jid)
        self.assertFalse(directory.exists())

    def test_snapshot_binds_nested_bytes_and_refuses_directory_redirect(self):
        repo, git = self.repo()
        folder = repo / 'nested'
        folder.mkdir()
        path = folder / 'data.bin'
        path.write_bytes(b'one\0')
        git('add', '.')
        git('commit', '-m', 'tracked bytes')
        before = jobs.tracked_tree_snapshot(repo)
        path.write_bytes(b'two\0')
        self.assertNotEqual(before, jobs.tracked_tree_snapshot(repo))
        folder.rename(self.root / 'moved')
        test_bridge.directory_link(folder, self.root / 'moved')
        with self.assertRaises(runner.BridgeError):
            jobs.tracked_tree_snapshot(repo)

    def test_snapshot_hashes_raw_crlf_even_when_git_normalizes_it(self):
        repo, git = self.repo()
        (repo / '.gitattributes').write_text('tracked.txt text\n')
        git('add', '.')
        git('commit', '-m', 'attributes')
        git('config', 'core.autocrlf', 'true')
        before = jobs.tracked_tree_snapshot(repo)
        (repo / 'tracked.txt').write_bytes(b'base\r\n')
        self.assertEqual(git('diff'), '')
        self.assertNotEqual(before, jobs.tracked_tree_snapshot(repo))

    def test_snapshot_special_file_symlink_parent_and_byte_budget_fail_closed(self):
        repo, git = self.repo()
        (repo / 'dir').mkdir()
        (repo / 'dir' / 'file').write_text('tracked')
        git('add', '.')
        git('commit', '-m', 'directory')
        if not pc.IS_WINDOWS:
            (repo / 'tracked.txt').unlink()
            os.mkfifo(str(repo / 'tracked.txt'))
            with self.assertRaisesRegex(runner.BridgeError, 'special file'):
                jobs.tracked_tree_snapshot(repo)
            (repo / 'tracked.txt').unlink()
            (repo / 'tracked.txt').write_bytes(b'base\n')
        (repo / 'dir').rename(repo / 'saved')
        test_bridge.directory_link(repo / 'dir', repo / 'saved')
        with self.assertRaisesRegex(runner.BridgeError, 'symlink|unsafe parent'):
            jobs.tracked_tree_snapshot(repo)
        if pc.IS_WINDOWS:
            (repo / 'dir').rmdir()
        else:
            (repo / 'dir').unlink()
        (repo / 'saved').rename(repo / 'dir')
        with mock.patch.object(worktree, 'MAX_DIGEST_BYTES', 1):
            with self.assertRaisesRegex(runner.BridgeError, 'size limit'):
                jobs.tracked_tree_snapshot(repo)

    def test_snapshot_initialized_submodule_dirty_bytes_and_recursion_limits(self):
        repo, git = self.repo()
        sub = repo / 'sub'
        sub.mkdir()
        def subgit(path, *args):
            return subprocess.check_output(['git', '-C', str(path), *args],
                env=worktree.safe_git_env(), stderr=subprocess.PIPE).decode().strip()
        def initialize(path):
            subgit(path, 'init')
            subgit(path, 'checkout', '-b', 'main')
            subgit(path, 'config', 'user.email', 'fixture@localhost')
            subgit(path, 'config', 'user.name', 'Fixture')
            (path / 'file').write_text('base\n')
            subgit(path, 'add', '.')
            subgit(path, 'commit', '-m', 'base')
            return subgit(path, 'rev-parse', 'HEAD')
        sha = initialize(sub)
        git('update-index', '--add', '--cacheinfo', '160000,' + sha + ',sub')
        git('commit', '-m', 'gitlink')
        clean = jobs.tracked_tree_snapshot(repo)
        (sub / 'untracked.log').write_text('local artifact')
        self.assertEqual(clean, jobs.tracked_tree_snapshot(repo))
        (sub / 'file').write_text('dirty one\n')
        before = jobs.tracked_tree_snapshot(repo)
        (sub / 'file').write_text('dirty two\n')
        self.assertNotEqual(before, jobs.tracked_tree_snapshot(repo))
        current = sub
        for _ in range(4):
            child = current / 'child'
            child.mkdir()
            sha = initialize(child)
            subgit(current, 'update-index', '--add', '--cacheinfo', '160000,' + sha + ',child')
            current = child
        with self.assertRaisesRegex(runner.BridgeError, 'depth limit'):
            jobs.tracked_tree_snapshot(repo)
        with pc.open_pinned_dir(repo) as pin:
            st = repo.stat()
            fid = pin.identity if pc.IS_WINDOWS else (st.st_dev, st.st_ino)
        with self.assertRaisesRegex(runner.BridgeError, 'cycle'):
            jobs._tracked_tree_snapshot(repo, seen={fid})

    def test_snapshot_gitlink_empty_missing_nonempty_and_tracked_type_changes(self):
        repo, git = self.repo()
        sha = git('rev-parse', 'HEAD')
        git('update-index', '--add', '--cacheinfo', '160000,' + sha + ',sub')
        before = jobs.tracked_tree_snapshot(repo)
        (repo / 'sub').mkdir()
        empty = jobs.tracked_tree_snapshot(repo)
        self.assertNotEqual(before, empty)
        (repo / 'sub' / 'uninitialized').write_text('not a submodule')
        with self.assertRaisesRegex(runner.BridgeError, 'nonempty uninitialized'):
            jobs.tracked_tree_snapshot(repo)
        git('update-index', '--force-remove', 'sub')
        original = jobs.tracked_tree_snapshot(repo)
        (repo / 'tracked.txt').unlink()
        deleted = jobs.tracked_tree_snapshot(repo)
        self.assertNotEqual(original, deleted)
        (repo / 'tracked.txt').mkdir()
        directory = jobs.tracked_tree_snapshot(repo)
        self.assertNotEqual(deleted, directory)
        (repo / 'tracked.txt').rmdir()
        if not pc.IS_WINDOWS:
            (repo / 'tracked.txt').symlink_to('first')
            first = jobs.tracked_tree_snapshot(repo)
            (repo / 'tracked.txt').unlink()
            (repo / 'tracked.txt').symlink_to('other')
            self.assertNotEqual(first, jobs.tracked_tree_snapshot(repo))

        else:
            test_bridge.directory_link(repo / 'tracked.txt', repo / 'sub')
            with self.assertRaisesRegex(runner.BridgeError, 'junction'):
                jobs.tracked_tree_snapshot(repo)
    def test_snapshot_binds_raw_bytes_despite_clean_git_stat_cache(self):
        repo, git = self.repo()
        path = repo / 'tracked.txt'
        path.write_bytes(b'original\n')
        old = time.time_ns() - 10_000_000_000
        os.utime(str(path), ns=(old, old))
        git('add', '.')
        git('commit', '-m', 'original')
        git('config', 'core.trustctime', 'false')
        git('update-index', '--refresh')
        before = jobs.tracked_tree_snapshot(repo)
        st = path.stat()
        path.write_bytes(b'tampered\n')
        os.utime(str(path), ns=(st.st_atime_ns, st.st_mtime_ns))
        self.assertEqual(git('diff'), '')
        self.assertNotEqual(before, jobs.tracked_tree_snapshot(repo))

    def setUp(self):
        super().setUp()
        # Catch accidental ps dependencies in this entire sandbox-safe class.
        patch = mock.patch.object(jobs, 'identity', side_effect=AssertionError('ps forbidden in StageVerifyTests'))
        patch.start()
        self.addCleanup(patch.stop)

    def test_progress_paths_and_valid_fields(self):
        self.assertEqual(jobs.progress_path(self.jid), runner.STATE / 'progress' / self.jid / 'progress.json')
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
        with self.subTest('symlink progress file'):
            test_bridge.file_link(path, target)
            self.assertEqual(jobs.read_progress_file(self.jid), {})
            self.assertEqual(target.read_text(), '{"stage":"secret"}')
        # Use distinct job IDs so no removal is needed to exercise file kinds.
        if not pc.IS_WINDOWS:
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
        if pc.IS_WINDOWS:
            with mock.patch.object(pc, '_read_windows', wraps=pc._read_windows) as read:
                self.assertEqual(jobs.read_progress_file(self.jid), {'stage': 'test'})
            self.assertEqual(read.call_args.args[1], jobs.PROGRESS_FILE_MAX_BYTES)
            return
        real_open = os.open
        with mock.patch.object(jobs.os, 'open', wraps=real_open) as opened:
            self.assertEqual(jobs.read_progress_file(self.jid), {'stage': 'test'})
        flags = next(call.args[1] for call in opened.call_args_list if call.args[0] == 'progress.json')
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
        for category, epoch in (('/private/command SECRET', 1), ('test', True), ('test', float('nan')),
                                (['git'], 1), ({}, 1), (1, 1), (True, 1), (None, 1)):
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

    def test_operator_resource_settings_stop_at_worker(self):
        settings = {'AI_BRIDGE_NICE': '5', 'AI_BRIDGE_BUILD_JOBS': '3'}
        self.assertTrue(settings.keys().isdisjoint(jobs.worker_env('codex', self.jid)))
        for full_access in ('0', '1'):
            with mock.patch.dict(os.environ, settings, AI_BRIDGE_ALLOW_FULL_ACCESS=full_access):
                worker = jobs.worker_env('codex', self.jid)
            self.assertEqual({k: worker.get(k) for k in settings}, settings)
            with mock.patch.dict(os.environ, worker, clear=True):
                cli = runner.minimal_env(1, engine='codex', extra=runner.full_access_env_extra())
                self.assertTrue(settings.keys().isdisjoint(cli))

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

    def test_missing_verify_snapshot_is_flagged_on_crash_or_cancel(self):
        with mock.patch.object(jobs, 'worker_state', return_value='dead'), \
             mock.patch.object(jobs, 'worker_group_state', return_value='dead'), \
             mock.patch.object(jobs, 'cli_group_state', return_value='dead'):
            for i, settle in enumerate((jobs.reconcile, jobs.cancel)):
                for j, initial in enumerate(('running', 'unsettled')):
                    self.jid = '%032x' % (10 * i + j)
                    self.receipt(status=initial)
                    row = settle(self.jid)
                    self.assertEqual(row['status'], 'failed')
                    result = jobs.status(self.jid)
                    audit = json.loads(Path(result['log_path']).read_bytes())
                    for receipt in (row, jobs.load(self.jid), result, audit):
                        self.assertIs(receipt['ok'], False)
                        self.assertIs(receipt['verify_mutation_detected'], True)
                        self.assertIs(receipt['tracked_tree_mutated'], True)
                        self.assertEqual(receipt['error'], 'verify-only run terminated before post-verify '
                                         'snapshot completed; mutation could not be ruled out')

    def test_windows_cancel_waits_for_post_verify_publication(self):
        win = mock.Mock(wraps=pc, IS_WINDOWS=True)
        win.process_identity.return_value = ('alive', dict(pid=81, uid='fixture', started='win:1'))
        win.query_job_object_pids.return_value = ('dead', [])
        def publish(delay):
            self.assertEqual(delay, .05)
            self.assertTrue(jobs.load(self.jid)['cancel_requested'])
            jobs._finish(self.jid, dict(ok=False, verify_mutation_detected=False, tracked_tree_mutated=False,
                                        post_verify_head='b' * 40), 'cancelled', threading.Event())
        with mock.patch.object(jobs, 'pc', win), mock.patch.object(time, 'sleep', side_effect=publish) as sleep:
            self.receipt(worker_pid=81, worker_identity=jobs._win_birth(win.process_identity.return_value[1]))
            row = jobs.cancel(self.jid)
        sleep.assert_called_once()
        win.settle_process_tree.assert_not_called()
        self.assertEqual(row['status'], 'cancelled')
        self.assertIs(row['verify_mutation_detected'], False)
        self.assertEqual(row['post_verify_head'], 'b' * 40)

    def test_windows_verify_grace_timeout_fails_closed(self):
        win = mock.Mock(wraps=pc, IS_WINDOWS=True)
        win.process_identity.return_value = ('alive', dict(pid=81, uid='fixture', started='win:1'))
        win.query_job_object_pids.return_value = ('dead', [])
        elapsed = [0.]
        def tick(delay):
            elapsed[0] += delay
        def terminate(pid, **kwargs):
            self.assertGreaterEqual(elapsed[0], 30)
            win.process_identity.return_value = ('dead', None)
            return 'dead'
        win.settle_process_tree.side_effect = terminate
        with mock.patch.object(jobs, 'pc', win), mock.patch.object(time, 'monotonic', side_effect=lambda: elapsed[0]), \
             mock.patch.object(time, 'sleep', side_effect=tick):
            self.receipt(worker_pid=81, worker_identity=jobs._win_birth(win.process_identity.return_value[1]))
            row = jobs.cancel(self.jid)
        self.assertEqual(row['status'], 'cancelled')
        self.assertIs(row['ok'], False)
        self.assertIs(row['verify_mutation_detected'], True)
        self.assertIs(row['tracked_tree_mutated'], True)
        self.assertIn('mutation could not be ruled out', row['error'])
        self.assertEqual(jobs.load(self.jid)['error'], row['error'])

    def test_cancel_schema_validation_and_route(self):
        for engine in runner.ENGINES:
            spec = next(t for t in server.TOOLS if t['name'] == engine + '_cancel')
            props = spec['inputSchema']['properties']
            self.assertFalse(props['graceful']['default'])
            self.assertEqual(props['drain_sec']['default'], 30)
            for value in (0, .3, 30, 120):
                server.validate(spec, dict(job_id=self.jid, graceful=True, drain_sec=value))
            for value in (True, False, -1, 121, float('nan'), float('inf'), '30'):
                with self.assertRaises(runner.BridgeError):
                    server.validate(spec, dict(job_id=self.jid, drain_sec=value))
            with mock.patch.object(jobs, 'cancel', return_value={}) as cancel:
                server.execute(engine + '_cancel', dict(job_id=self.jid, graceful=True, drain_sec=.3))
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
        before = jobs.job_path(self.jid).read_bytes()
        for action in ('status', 'cancel'):
            for engine in set(runner.ENGINES) - {'codex'}:
                with self.subTest(engine=engine, action=action), self.assertRaisesRegex(runner.BridgeError, 'ownership'):
                    server.execute(engine + '_' + action, dict(job_id=self.jid))
                self.assertEqual(jobs.job_path(self.jid).read_bytes(), before)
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
            if pc.IS_WINDOWS:
                pc.verify_owner(jobs.pause_path(self.jid), is_dir=False)
            else:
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
             mock.patch.object(jobs, 'worker_state', side_effect=['alive', 'dead', 'dead', 'dead']), \
             mock.patch.object(jobs, 'status', side_effect=lambda *a: jobs.view(jobs.load(self.jid))), \
             mock.patch.object(jobs.os, 'kill') as kill:
            row = jobs.cancel(self.jid, 'codex', graceful=True, drain_sec=0)
        self.assertTrue(jobs.load(self.jid)['cancel_requested'])
        if pc.IS_WINDOWS:
            kill.assert_not_called()
        else:
            kill.assert_called_once_with(999999, signal.SIGTERM)
        self.assertTrue(row['graceful_cancel'])
        self.assertFalse(row['graceful_drained'])

    def test_immediate_cancel_never_writes_pause(self):
        self.receipt(worker_ready=True)
        with mock.patch.object(jobs, 'worker_state', side_effect=['alive', 'dead', 'dead', 'dead']), \
             mock.patch.object(jobs, 'status', return_value={}), mock.patch.object(jobs.os, 'kill'):
            jobs.cancel(self.jid, 'codex')
        self.assertTrue(jobs.load(self.jid)['cancel_requested'])
        self.assertFalse(jobs.pause_path(self.jid).exists())

    def test_graceful_pause_refuses_symlink(self):
        self.receipt()
        target = self.root / 'do-not-touch'
        target.write_text('unchanged')
        test_bridge.file_link(jobs.pause_path(self.jid), target)
        with self.assertRaises((OSError, runner.BridgeError)):
            jobs.cancel(self.jid, 'codex', graceful=True, drain_sec=0)
        self.assertEqual(target.read_text(), 'unchanged')
        self.assertNotIn('pause_requested', jobs.load(self.jid))

    def test_verify_schema_and_full_access_tool_counts(self):
        self.assertEqual(len(server.tools_for('codex')), 9)
        self.assertEqual(len(server.tools_for('all')), 26)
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
                self.assertEqual(jobs.active_job_for_worktree(str(self.root / 'different')), expected)
                self.assertIsNone(jobs.active_job_for_worktree(str(self.root.with_name(self.root.name + '-sibling'))))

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
        if pc.IS_WINDOWS:
            git('update-index', '--chmod=+x', 'tracked.txt')
        else:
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
            for option in ('core.fileMode=false' if pc.IS_WINDOWS else 'core.fileMode=true', '--ignore-submodules=untracked', '--no-ext-diff', '--no-textconv'):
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
                context = dict(engine=data['engine'], cwd=data['cwd'], model=data['model'],
                               effort=data['reasoning_effort'], timeout_sec=data['timeout_sec'])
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

    def test_background_log_failure_still_publishes_task_error(self):
        self.receipt(mode='task', run_kind=None, full_access=False)
        record = dict(worktree_path=str(self.root), repo_path=str(self.root))
        with mock.patch.object(worktree, 'hold_lease', side_effect=runner.BridgeError('private-lease')), \
                mock.patch.object(worktree, 'stats', return_value={}), \
                mock.patch.object(jobs, 'changed_count', return_value=0), \
                mock.patch.object(runner, 'metadata', side_effect=RuntimeError('private-log')) as log:
            jobs.worker(self.jid, dict(mode='task', record=record, keep_worktree=True), threading.Event())
        log.assert_called_once_with('background-task', mock.ANY)
        row = jobs.status(self.jid, engine='codex')
        self.assertEqual((row['status'], row['terminal_status']), ('failed', 'failed'))
        self.assertFalse(row['ok'])
        self.assertIn('background runner failed', row['error'])
        self.assertIn('log_warning', row)
        self.assertNotIn('log_path', row)
        self.assertNotIn('private-', repr(row))

    def test_full_access_end_log_failure_invalidates_success_and_keeps_evidence(self):
        repo = str(self.root)
        before = dict(head_sha='a' * 40)
        summary = '\n'.join(field + ': value' for field in server.RECEIPT_FIELDS)
        self.assertTrue(jobs.parse_host_receipt(summary)['receipt_valid'])
        candidate = dict(worktree_path=str(self.root / 'candidate'), branch_name='ai-bridge/test',
                         base_sha=before['head_sha'], content_digest='sha256:' + '1' * 64,
                         candidate_digest='sha256:' + '2' * 64)
        for mode, mutate in (('land', False), ('verify', False), ('verify', True)):
            self.receipt(mode=mode, run_kind='landing' if mode == 'land' else 'verify',
                         candidates=[candidate] if mode == 'land' else [], pre_verify_snapshot=before)
            after = dict(head_sha='b' * 40) if mutate else before
            with self.subTest(mode=mode, mutate=mutate), \
                    mock.patch.object(jobs, '_exact_bare_branch', return_value='main'), \
                    mock.patch.object(jobs, '_lease_candidates', return_value=[]), \
                    mock.patch.object(worktree, 'owned_manifest', return_value=candidate), \
                    mock.patch.object(jobs, '_candidate_snapshot', return_value=candidate), \
                    mock.patch.object(jobs, 'tracked_tree_snapshot', return_value=after), \
                    mock.patch.object(worktree, 'git', return_value=after['head_sha']), \
                    mock.patch.object(jobs, 'cli_group_state', return_value='dead'), \
                    mock.patch.object(runner, 'run_engine', return_value=dict(
                        ok=True, answer=summary, log_path='engine-only')) as run, \
                    mock.patch.object(runner, 'metadata', side_effect=OSError('private-log')) as log:
                jobs.worker(self.jid, dict(mode=mode, repo_path=repo, prompt='fixture'), threading.Event())
                run.assert_called_once()
                log.assert_called_once_with('full-access-' + mode, mock.ANY)
                row = jobs.status(self.jid, engine='codex')
                self.assertEqual((row['status'], row['terminal_status']), ('failed', 'failed'))
                self.assertFalse(row['ok'])
                self.assertFalse(row['receipt_valid'])
                self.assertFalse(row.get('receipt_truncated'))
                self.assertNotIn('result_unverified', row)
                self.assertNotIn('log_path', row)
                self.assertIn('audit', row['log_warning'])
                self.assertNotIn('private-log', repr(row))
                if mode == 'verify':
                    self.assertEqual(row['verify_mutation_detected'], mutate)
                    self.assertEqual(row['post_verify_head'], after['head_sha'])
                if mutate:
                    self.assert_violation(row)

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
        self.assertEqual(row['summary'], 'verified')
        self.assertFalse(row['receipt_valid'])
        self.assertEqual(row['receipt_missing_fields'], list(server.RECEIPT_FIELDS))
        self.assertEqual(len(row['receipt_missing_fields']), 16)
        self.assertEqual(row['receipt_fields_present'], 0)
        self.assertFalse(row['verify_mutation_detected'])
        self.assertFalse(row['head_mutated'])
        self.assertFalse(row['tracked_tree_mutated'])
        self.assertEqual(row['pre_verify_head'], row['post_verify_head'])

    def landing_candidates(self, repo):
        rec = worktree.create(str(repo), 'main', 'ai-bridge/receipt-cand')
        self.addCleanup(worktree.cleanup, str(repo), rec['worktree_path'], rec['branch_name'])
        st = worktree.stats(rec)
        return [{'worktree_path': rec['worktree_path'], 'branch_name': rec['branch_name'],
                 'base_sha': rec['base_sha'], 'candidate_digest': st['candidate_digest'],
                 'content_digest': st['content_digest']}]

    def test_verify_and_landing_cli_environments(self):
        repo, _ = self.repo()
        candidates = self.landing_candidates(repo)
        key = 'PYTHONDONTWRITEBYTECODE'
        forwarded = {'SSH_AUTH_SOCK': 'fixture.sock', 'SSH_AGENT_PID': '123', 'OPERATOR_VAR': 'fixture'}

        def execute(argv, *args, **kwargs):
            if '-o' in argv:
                Path(argv[argv.index('-o') + 1]).write_text('done')
            return {'ok': True}, {'stdout': '{"result":"done"}', 'stderr': ''}

        for engine in ('codex', 'claude'):
            for kind, expected in (('verify', '1'), ('verify', '0'), ('landing', None)):
                mode = 'verify' if kind == 'verify' else 'land'
                host = dict(forwarded, AI_BRIDGE_FULL_ACCESS_PASS_ENV='OPERATOR_VAR')
                if expected == '0':
                    host.update(PYTHONDONTWRITEBYTECODE='0', AI_BRIDGE_FULL_ACCESS_PASS_ENV=key + ',OPERATOR_VAR')
                with self.subTest(engine=engine, kind=kind, expected=expected), mock.patch.dict(os.environ, host):
                    self.receipt(engine=engine, mode=mode, run_kind=kind, repo_path=str(repo),
                                 worktree_path=str(repo), candidates=candidates if mode == 'land' else [])
                    env = jobs.worker_env(engine, self.jid)
                    if expected != '0':
                        self.assertNotIn(key, env)
                    with mock.patch.dict(os.environ, env, clear=True), \
                            mock.patch.object(runner, 'resolve_binary', return_value=sys.executable), \
                            mock.patch.object(runner, '_execute', side_effect=execute) as spawn, \
                            mock.patch.object(jobs, 'cli_group_state', return_value='dead'):
                        jobs.worker(self.jid, dict(mode=mode, repo_path=str(repo), prompt='fixture'), threading.Event())
                    self.assertEqual(jobs.load(self.jid)['status'], 'done')
                    spawn.assert_called_once()
                    child = spawn.call_args.args[3]
                    self.assertEqual(child.get(key), expected)
                    for name in (*forwarded, 'AI_BRIDGE_PROGRESS_FILE', 'AI_BRIDGE_PAUSE_FILE'):
                        self.assertEqual(child[name], env[name])

    def test_landing_reports_complete_host_receipt_without_altering_summary(self):
        repo, _ = self.repo()
        cands = self.landing_candidates(repo)
        self.receipt(repo_path=str(repo), worktree_path=str(repo), branch_name='main',
                     mode='land', run_kind='landing', candidates=cands)
        summary = '\n'.join(field + ': value' for field in server.RECEIPT_FIELDS)
        with mock.patch.object(runner, 'run_engine', return_value=dict(ok=True, answer=summary)), \
                mock.patch.object(jobs, 'cli_group_state', return_value='dead'):
            jobs.worker(self.jid, dict(mode='land', repo_path=str(repo), candidates=cands, prompt='fixture'),
                        threading.Event())
        row = jobs.view(jobs.load(self.jid))
        self.assertTrue(row['ok'])
        self.assertEqual(row['summary'], summary)
        self.assertTrue(row['receipt_valid'])
        self.assertEqual(row['receipt_missing_fields'], [])
        self.assertEqual(row['receipt_fields_present'], 16)

    def test_host_receipt_requires_distinct_nonempty_fields_on_their_own_lines(self):
        summary = 'checks: pass\nchecks: pass again\nnot run_kind: verify\nblock_cause:   \nother: none'
        summary += '\nrun_kind : verify\nblock_cause:missing separator'
        self.assertEqual(jobs.parse_host_receipt(summary, ('run_kind', 'checks', 'block_cause')),
                         dict(receipt_valid=False, receipt_missing_fields=['run_kind', 'block_cause'],
                              receipt_fields_present=1))
        self.assertEqual(jobs.parse_host_receipt(summary)['receipt_fields_present'], 1)

    def test_host_receipt_rejects_fenced_fragments_conflicts_and_oversized_loss(self):
        full = '\n'.join(f'{field}: ok' for field in server.RECEIPT_FIELDS)
        # Fenced example followed by prose -> invalid.
        self.assertFalse(jobs.parse_host_receipt(f'```text\n{full}\n```\n\nNothing ran.')['receipt_valid'])
        # Nested fences (4 backticks wrapping 3 backticks) -> invalid.
        self.assertFalse(jobs.parse_host_receipt(f'````markdown\n```\n{full}\n```\n````')['receipt_valid'])
        # Two fragments separated by a fenced block -> invalid (no splicing across fences).
        lines = full.splitlines()
        fenced_split = '\n'.join(lines[:8]) + '\n```\nignored\n```\n' + '\n'.join(lines[8:])
        self.assertFalse(jobs.parse_host_receipt(fenced_split)['receipt_valid'])
        # 21-line block with conflicting first field -> invalid (never silently drop line 1).
        self.assertFalse(jobs.parse_host_receipt('landing_status: blocked\n' + 'extra: 1\n' * 4 + full)['receipt_valid'])
        # Oversized fenced block whose opening fence would be clipped by compaction MUST stay invalid.
        fenced_long = '```text\n' + ('log ' * 2500) + '\n' + full
        comp_fenced = jobs.compact_result(dict(ok=True, summary=fenced_long, **jobs.parse_host_receipt(fenced_long)))
        self.assertFalse(comp_fenced['receipt_valid'])
        # Valid 5,000-char receipt after long preamble preserves full receipt inside SUMMARY_LIMIT.
        med_receipt = '\n'.join(f'{field}: ' + ('v' * 280) for field in server.RECEIPT_FIELDS)
        comp_med = jobs.compact_result(dict(ok=True, summary=('pre ' * 2000) + '\n\n' + med_receipt,
                                            **jobs.parse_host_receipt(med_receipt)))
        self.assertTrue(comp_med['receipt_valid'])
        self.assertEqual(comp_med['receipt_fields_present'], 16)
        # Split fragments separated by prose -> invalid.
        split_text = '\n'.join(lines[:8]) + '\n\nSome prose paragraph.\n\n' + '\n'.join(lines[8:])
        self.assertFalse(jobs.parse_host_receipt(split_text)['receipt_valid'])
        # Conflicting duplicate key -> invalid.
        self.assertFalse(jobs.parse_host_receipt(full + '\nlanding_status: blocked')['receipt_valid'])
        # Long preamble + 16-line receipt: tail preservation keeps all 16 fields recoverable.
        long_preamble = ('log line ' * 1200) + '\n\n' + full
        compacted = jobs.compact_result(dict(ok=True, summary=long_preamble, **jobs.parse_host_receipt(long_preamble)))
        self.assertLessEqual(len(compacted['summary']), jobs.SUMMARY_LIMIT)
        self.assertTrue(compacted['summary_truncated'])
        self.assertTrue(compacted['receipt_valid'])
        self.assertEqual(compacted['receipt_fields_present'], 16)
        self.assertTrue(jobs.parse_host_receipt(compacted['summary'])['receipt_valid'])
        # Oversized receipt whose own lines exceed SUMMARY_LIMIT cannot attest missing fields as valid.
        huge_receipt = '\n'.join(f'{field}: ' + ('x' * 560) for field in server.RECEIPT_FIELDS)
        compacted_huge = jobs.compact_result(dict(ok=True, summary=huge_receipt, **jobs.parse_host_receipt(huge_receipt)))
        self.assertTrue(compacted_huge['summary_truncated'])
        self.assertFalse(compacted_huge['receipt_valid'])
        self.assertTrue(compacted_huge.get('receipt_truncated'))
        self.assertEqual(compacted_huge['receipt_fields_present'],
                         jobs.parse_host_receipt(compacted_huge['summary'])['receipt_fields_present'])
        # R3-1A-P1-01 & R3-2-P1-02/03: compaction cannot flip blocked->landed; 7900-char & fenced preamble stay valid.
        blocked_lines = ['landing_status: blocked', 'notes: previous landing_status: landed'] + [
            f'{f}: ' + ('v' * 504) for f in server.RECEIPT_FIELDS if f != 'landing_status']
        r7880 = '\n'.join(blocked_lines)
        c7880 = jobs.compact_result(dict(ok=True, summary=('pre ' * 200) + '\n\n' + r7880,
                                         **jobs.parse_host_receipt(r7880)))
        self.assertTrue(c7880['receipt_valid'])
        self.assertEqual(jobs._parse_host_receipt_detail(c7880['summary'])[1]['landing_status'], 'blocked')
        fenced_pre = '```text\n' + ('a' * 5000) + '\n```\n\n' + ('b' * 5000) + '\n\n' + full
        cfp = jobs.compact_result(dict(ok=True, summary=fenced_pre, **jobs.parse_host_receipt(fenced_pre)))
        self.assertTrue(cfp['receipt_valid'])
        self.assertEqual(cfp['receipt_fields_present'], 16)
        # Strict grammar rejects list-indented fences, colon prose splits, malformed lines, extra conflicts, and ':'.
        indented_list = '-   ```text\n' + '\n'.join('    ' + ln for ln in full.splitlines())
        split_colon = '\n'.join(lines[:8]) + '\nIt is 12:30 already.\n' + '\n'.join(lines[8:])
        for bad in (indented_list, split_colon, full + '\nlanding_status:blocked',
                    full + '\nextra: a\nextra: b', full + '\n:'):
            self.assertFalse(jobs.parse_host_receipt(bad)['receipt_valid'])
        # Lossless paths (no mid-path 300-char slicing) and aggregate serialized-byte budget < MAX_STATE_BYTES.
        p301_a, p301_b = 'a' * 300 + '1', 'a' * 300 + '2'
        nonutf = worktree.encode_path_json(b'\xff' * 151)
        res_p = jobs.compact_result(dict(ok=True, summary='ok', changed_files=[p301_a, p301_b, nonutf]))
        self.assertEqual(res_p['changed_files'], [p301_a, p301_b, nonutf])
        huge_inv = ['\x01' * 250 + f'{i:04d}' for i in range(200)]
        big = jobs.compact_result(dict(ok=True, summary='ok', changed_files=huge_inv, allowed_paths=huge_inv,
                                       out_of_scope_files=huge_inv, delta_files=huge_inv))
        self.assertLessEqual(len(json.dumps(big, ensure_ascii=False, allow_nan=False).encode('utf-8')),
                             worktree.MAX_STATE_BYTES)
        self.assertTrue(any(big.get(k + '_truncated') for k in ('changed_files', 'allowed_paths',
                                                                'out_of_scope_files', 'delta_files')))
        # Finite epoch subtraction overflow (-1e308 to +1e308) must stay finite 0.0 and valid JSON.
        self.receipt(status='done', phase='done', started_epoch=-1e308, finished_epoch=1e308)
        v_fin = jobs.view(jobs.load(self.jid))
        self.assertEqual(v_fin['elapsed_sec'], 0.0)
        json.dumps(v_fin, allow_nan=False)

    def test_r3_supervisor_loss_launch_pending_and_early_cli_pid_publication(self):
        repo, _ = self.repo()
        with mock.patch.object(worktree, 'uid_tmp_root', return_value=self.root):
            rec = worktree.create(str(repo), worktree_root=str(self.root / 'trees'))
        wt = rec['worktree_path']
        worktree.begin_run(wt)
        self.receipt(status='running', repo_path=str(repo), worktree_path=wt,
                     worker_pid=999999, worker_identity='dead-ident', cli_pid=22222, cli_identity='prep-ident')
        # POSIX cannot rule out an unpublished child. Windows can query the named Job.
        jobs._set_launch_pending(self.jid)
        worktree.begin_run(wt)
        cur = jobs.load(self.jid)
        self.assertTrue(cur['launch_pending'])
        self.assertNotIn('cli_pid', cur)
        with mock.patch.object(jobs, 'worker_state', return_value='dead'), \
             mock.patch.object(jobs, 'worker_group_state', return_value='dead'), \
             mock.patch.object(jobs, 'cli_group_state', return_value='dead'):
            self.assertEqual(jobs.reconcile(self.jid)['status'], 'failed' if pc.IS_WINDOWS else 'unsettled')
            if not pc.IS_WINDOWS:
                self.assertEqual(jobs.cancel(self.jid)['status'], 'unsettled')
                self.assertTrue(jobs.load(self.jid)['launch_pending'])
                self.assertEqual(worktree._read_manifest_file(worktree.manifest_path(wt))['state'], 'in_use')
        # _publish_cli_pid MUST persist cli_pid + manifest pgid BEFORE identity() executes.
        self.receipt(status='running', repo_path=str(repo), worktree_path=wt,
                     worker_pid=os.getpid(), worker_identity='uid pgid birth', launch_pending=True)
        seen_during_identity = {}
        def probe_identity(pid):
            seen_during_identity['job_cli_pid'] = jobs.load(self.jid).get('cli_pid')
            seen_during_identity['job_launch_pending'] = jobs.load(self.jid).get('launch_pending')
            seen_during_identity['manifest_pgid'] = json.loads(worktree.manifest_path(wt).read_text()).get('unsettled_pgid')
            return 'uid pgid birth'
        with mock.patch.object(jobs, 'identity', side_effect=probe_identity):
            jobs._publish_cli_pid(self.jid, 33333, wt)
        self.assertEqual(seen_during_identity, {'job_cli_pid': 33333, 'job_launch_pending': False, 'manifest_pgid': 33333})
        self.assertEqual(jobs.load(self.jid)['cli_identity'], 'uid pgid birth')

    def test_view_guards_overflow_epoch_and_malformed_stored_progress(self):
        self.receipt(status='running', started_epoch=10 ** 400, command_category='test',
                     command_started_epoch=10 ** 400, stage='BAD STAGE!!', stage_progress=True)
        row = jobs.view(jobs.load(self.jid))
        self.assertEqual(row['elapsed_sec'], 0.0)
        self.assertIsNone(row['command_category'])
        self.assertIsNone(row['command_elapsed_sec'])
        self.assertIsNone(row['stage'])
        self.assertIsNone(row['stage_progress'])
        # Progress callback must survive 1,100-level nested JSON RecursionError and continue processing valid events.
        seen = []
        prog = jobs.Progress(lambda phase, label: seen.append((phase, label)))
        prog((('[' * 1100) + (']' * 1100) + '\n').encode())
        prog((json.dumps({'type': 'turn.started'}) + '\n').encode())
        self.assertEqual(seen, [('thinking', 'thinking')])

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

    def test_action_lists_are_optional_and_validated_at_both_boundaries(self):
        args = dict(prompt='verify', repo_path=str(self.root), run_kind='verify')
        actions = {'push', 'remote-deploy', 'load-test', 'physical-device', 'credentialed', 'remote-read'}
        for engine in runner.FULL_ACCESS_ENGINES:
            spec = next(t for t in server.TOOLS if t['name'] == engine + '_land_full_access')
            for key in ('authorized_actions', 'required_actions'):
                rule = spec['inputSchema']['properties'][key]
                self.assertEqual(set(rule['items']['enum']), actions)
                self.assertEqual(rule.get('uniqueItems', False), key == 'required_actions')
                server.validate(spec, dict(args, **{key: sorted(actions)}))
                invalid_lists = [None, False, '', {}, 'remote-read', ['other'], [None], [[]],
                                 ['remote-read'] * (len(actions) + 1)]
                if key == 'required_actions':
                    invalid_lists.append(['remote-read'] * 2)
                for bad in invalid_lists:
                    invalid = dict(args, **{key: bad})
                    with self.subTest(key=key, bad=bad), self.assertRaises(runner.BridgeError):
                        server.validate(spec, invalid)
                    with self.subTest(key=key, direct=bad), mock.patch.object(worktree, 'repository') as repo:
                        with self.assertRaises(runner.BridgeError):
                            jobs.start_land(engine, invalid, server.VERIFY_CONTRACT)
                        repo.assert_not_called()

    def test_legacy_grants_normalized_without_inventing_requirements(self):
        repo, _ = self.repo()
        args = dict(prompt='verify', repo_path=str(repo), run_kind='verify',
                    authorized_actions=['load-test', 'credentialed', 'load-test'])
        with mock.patch.object(jobs, '_launch_worker') as launch:
            row = server.execute('codex_land_full_access', args)
            self.assertEqual(row['authorized_actions'], ['credentialed', 'load-test'])
            prompt = launch.call_args.args[2]['prompt']
            self.assertIn('Declared required_actions: not supplied', prompt)
            self.assertIn('Authorized external actions: credentialed, load-test\n', prompt)
            server.execute('codex_land_full_access', dict(args, required_actions=[], authorized_actions=[]))
            prompt = launch.call_args.args[2]['prompt']
            self.assertIn('Declared required_actions: []', prompt)
            self.assertIn('Authorized external actions: none', prompt)

    def test_invalid_resource_controls_precede_dispatch_and_worktree_changes(self):
        for key, bounds in (('AI_BRIDGE_NICE', '0..19'), ('AI_BRIDGE_BUILD_JOBS', '1..1024')):
            repo, git = self.repo(key)
            candidate, = self.landing_candidates(repo)
            path, digest = candidate['worktree_path'], candidate['candidate_digest']
            server.execute('candidate_approve', dict(repo_path=str(repo), worktree_path=path,
                                                     expected_digest=digest, note='GO fixture'))
            task = dict(repo_path=str(repo), prompt='fixture')
            resume = dict(task, resume_worktree=path, expected_digest=digest)
            land = dict(task, candidate_worktrees=[path], expected_digests=[digest])
            routes = (('codex_write', task), ('codex_read', dict(kind='ask', cwd=path, prompt='inspect')),
                      ('codex_read', dict(kind='review', cwd=path)),
                      ('codex_land_full_access', dict(task, run_kind='verify')), ('codex_land_full_access', land),
                      ('codex_write', resume))

            def snapshot():
                return (git('worktree', 'list', '--porcelain'), git('show-ref'),
                        jobs._approval_path(path).read_bytes(), worktree.manifest_path(path).read_bytes())

            before = snapshot()
            with mock.patch.dict(os.environ, {key: 'PRIVATE'}), \
                    mock.patch.object(jobs, 'dispatch_locked', wraps=jobs.dispatch_locked) as dispatch, \
                    mock.patch.object(worktree, 'hold_ancestor_leases', wraps=worktree.hold_ancestor_leases) as leases, \
                    mock.patch.object(jobs, '_launch_worker') as launch, mock.patch.object(runner, 'run_engine') as run:
                for name, args in routes:
                    with self.subTest(key=key, name=name, mode=args.get('run_kind'), resume=args is resume):
                        with self.assertRaises(runner.BridgeError) as error:
                            server.execute(name, args)
                        self.assertEqual(str(error.exception), f'{key} must be an ASCII decimal integer in {bounds}')
                with self.subTest(key=key):
                    self.assertEqual(snapshot(), before)
                    for call in (dispatch, leases, launch, run):
                        call.assert_not_called()

    def test_missing_authorization_precedes_candidate_access_and_job_creation(self):
        args = dict(prompt='private request', repo_path=str(self.root), candidate_worktrees=['/private/candidate'],
                    expected_digests=['sha256:' + '1' * 64], required_actions=['remote-read', 'push', 'credentialed'],
                    authorized_actions=['push'])
        with mock.patch.object(worktree, 'repository') as repo, mock.patch.object(jobs, '_lease_candidates') as lease, \
             mock.patch.object(jobs, '_approval_path') as approval, mock.patch.object(jobs, '_launch_worker') as launch:
            row = server.execute('codex_land_full_access', args)
            self.assertIs(row['ok'], False)
            self.assertIs(row['job_started'], False)
            self.assertEqual(row['error_code'], 'missing_authorization')
            self.assertEqual(row['missing_actions'], ['credentialed', 'remote-read'])
            self.assertTrue(row['error'])
            for private in (args['prompt'], args['repo_path'], args['candidate_worktrees'][0], args['expected_digests'][0]):
                self.assertNotIn(private, json.dumps(row))
            for probe in (repo, lease, approval, launch):
                probe.assert_not_called()
        self.assertFalse(runner.STATE.exists())

    def test_verify_remote_read_and_credentialed_are_independent(self):
        repo, _ = self.repo()
        args = dict(prompt='verify', repo_path=str(repo), run_kind='verify')
        both = ['credentialed', 'remote-read']
        with mock.patch.object(jobs, '_launch_worker') as launch:
            for i, action in enumerate(both):
                row = server.execute('claude_land_full_access', dict(args, required_actions=both,
                                                                    authorized_actions=[action]))
                self.assertEqual(row['missing_actions'], [both[1 - i]])
                self.assertIs(row['job_started'], False)
            launch.assert_not_called()
            for granted in ([], ['remote-read'], ['credentialed'], both):
                row = server.execute('claude_land_full_access', dict(args, required_actions=granted,
                                                                    authorized_actions=granted))
                self.assertTrue(row['ok'])
                self.assertEqual(row['authorized_actions'], granted)
            self.assertIn('Authorized external actions: credentialed, remote-read', launch.call_args.args[2]['prompt'])
        for contract in (server.LAND_CONTRACT, server.VERIFY_CONTRACT):
            for clause in ('authorized_actions', 'required_actions', 'remote-read', 'credentialed',
                           'Before expensive work', 'missing_authorization'):
                self.assertIn(clause, contract)

    def test_verify_forbids_remote_write_actions_and_aligns_contract(self):
        repo, _ = self.repo()
        for bad in (['push'], ['remote-deploy'], ['credentialed', 'remote-deploy']):
            with self.subTest(actions=bad), mock.patch.object(jobs, '_launch_worker') as launch:
                for key in ('authorized_actions', 'required_actions'):
                    with self.assertRaisesRegex(runner.BridgeError, 'verify forbids remote write actions'):
                        server.execute('codex_land_full_access', dict(
                            prompt='verify', repo_path=str(repo), run_kind='verify', **{key: bad}))
                launch.assert_not_called()
        with mock.patch.object(jobs, '_launch_worker') as launch:
            row = server.execute('codex_land_full_access', dict(
                prompt='verify', repo_path=str(repo), run_kind='verify',
                authorized_actions=['credentialed', 'load-test']))
        self.assertEqual(row['authorized_actions'], ['credentialed', 'load-test'])
        launch.assert_called_once()
        self.assertIn('Remote writes', server.VERIFY_CONTRACT)
        self.assertIn('already-merged worktrees', server.VERIFY_CONTRACT)

    def test_progress_supports_top_level_os_alias_state_dir(self):
        if not Path('/tmp').is_symlink():
            self.skipTest('/tmp is not a top-level OS symlink on this host')
        with tempfile.TemporaryDirectory(prefix='ai-bridge-tmp-alias-', dir='/tmp') as raw_tmp:
            unnormalized_state = Path('/tmp') / Path(raw_tmp).name / 'state'
            with mock.patch.object(runner, 'STATE', unnormalized_state), \
                    mock.patch.object(worktree, 'STATE', unnormalized_state):
                pdir = runner.private_dir(jobs.progress_dir(self.jid))
                pfile = pdir / 'progress.json'
                pfile.write_text('{"stage":"alias_ok","progress":88}')
                for env_val in (str(pfile), str(unnormalized_state / 'progress' / self.jid / 'progress.json')):
                    with mock.patch.dict(os.environ, {'AI_BRIDGE_PROGRESS_FILE': env_val}):
                        self.assertEqual(runner._validated_progress_dir(), pdir)
                self.assertEqual(jobs.read_progress_file(self.jid), {'stage': 'alias_ok', 'stage_progress': 88})
                jobs._clear_signals(self.jid)
                self.assertFalse(pdir.exists())


class CorePrerequisiteContractTests(_Fixture):
    def test_old_git_is_rejected_before_resolution_or_allocation(self):
        for version in ('git version 2.19.9', 'git version 1.9.5', 'git version 2.9.10.windows.1'):
            with self.subTest(version=version), \
                    mock.patch.object(worktree.subprocess, 'run', return_value=subprocess.CompletedProcess(
                        ['git', '--version'], 0, version, '')) as run, \
                    mock.patch.object(worktree, 'repository') as repo, \
                    mock.patch.object(worktree, 'default_worktree_root') as allocate:
                worktree._ensure_min_git_version.cache_clear()
                with self.assertRaisesRegex(runner.BridgeError, 'git >= 2.20 is required; found'):
                    worktree.create(str(self.root))
                run.assert_called_once()
                self.assertEqual(run.call_args.args[0], [worktree._git_binary(), '--version'])
                repo.assert_not_called()
                allocate.assert_not_called()
        worktree._ensure_min_git_version.cache_clear()

    def test_git_version_suffixes_and_cache(self):
        self.addCleanup(lambda: worktree._ensure_min_git_version.cache_clear())
        for version in ('git version 2.20.0', 'git version 2.39.5 (Apple Git-154)',
                        'git version 2.20.1.windows.1', 'git version 3.0.0'):
            with self.subTest(version=version), mock.patch.object(worktree.subprocess, 'run',
                    return_value=subprocess.CompletedProcess(['git', '--version'], 0, version, '')) as run:
                worktree._ensure_min_git_version.cache_clear()
                worktree._ensure_min_git_version()
                worktree._ensure_min_git_version()
                run.assert_called_once()
        for output, code in (('not a git version', 0), ('git version 2.40.0', 1)):
            worktree._ensure_min_git_version.cache_clear()
            with mock.patch.object(worktree.subprocess, 'run', return_value=subprocess.CompletedProcess(
                    ['git', '--version'], code, output, '')), self.assertRaises(runner.BridgeError):
                worktree._ensure_min_git_version()

    def test_land_and_verify_share_all_sixteen_receipt_fields(self):
        expected = ('landing_status', 'acceptance_verdict', 'block_cause', 'remote_side_effects', 'run_kind',
                    'new_base_sha', 'merged_tracks', 'candidates_restored', 'shared_manifest_sync', 'checks',
                    'harness_fixes', 'key_metrics', 'artifact_paths', 'harness_source', 'docs_updated',
                    'blockers_or_anomalies')
        for contract in (server.LAND_CONTRACT, server.VERIFY_CONTRACT):
            receipt = contract.split('no conflicting duplicate keys): ')[1].split('.')[0]
            self.assertEqual(tuple(receipt.split(', ')), expected)
        self.assertIn('run_kind: verify', server.VERIFY_CONTRACT)
        self.assertIn('docs_updated: local/ only', server.VERIFY_CONTRACT)
        self.assertIn('Do not merge, commit, change branches, or modify tracked files or index flags', server.VERIFY_CONTRACT)
        self.assertIn('Remote writes', server.VERIFY_CONTRACT)

    def test_cleanup_handoff_keeps_bridge_worktrees_for_depth_zero_leader(self):
        self.assertIn('leave clean, already-merged bridge worktrees intact for the Leader to remove via '
                      'worktree_cleanup(..., merged_only=True) after this landing settles with landing_status: landed '
                      '(at AI_BRIDGE_DEPTH=0, under a reacquired landing lock)',
                      server.LAND_CONTRACT)
        self.assertIn('remove clean, already-merged non-bridge worktrees via git worktree remove plus git branch -d',
                      server.LAND_CONTRACT)
        self.assertNotIn('manifest-owned snapshot refs', server.LAND_CONTRACT)
        self.assertIn('only ownership-checked cleanup of idle, already-merged worktrees under the landing lock is '
                      'permitted only for non-bridge worktrees inside verify (AI_BRIDGE_DEPTH=1)',
                      server.VERIFY_CONTRACT)

    def test_r4_receipt_truncation_container_fences_lock_grammar_and_byte_budget(self):
        # R4-1A-P1-01: Oversized 8011-char receipt ending with duplicate valid key must fail closed.
        base_fields = '\n'.join(f'{k}: ok' for k in server.RECEIPT_FIELDS[:-1])
        last_k = server.RECEIPT_FIELDS[-1]
        pad_len = 8000 - len(base_fields) - len(f'\n{last_k}: ')
        over_8011 = base_fields + f'\n{last_k}: ' + ('x' * pad_len) + '\nchecks: ok'
        self.assertEqual(len(over_8011), 8011)
        c1 = jobs.compact_result({'summary': over_8011, 'receipt_valid': True})
        self.assertIs(c1['receipt_valid'], False)
        self.assertIs(c1.get('receipt_truncated'), True)
        c2 = jobs.compact_result(c1)
        self.assertIs(c2['receipt_valid'], False)
        self.assertIs(c2.get('receipt_truncated'), True)
        # R4-1A-P1-02 & R4-2-P1-02: Container-prefixed fake closers must not expose fenced receipts.
        full_rcpt = '\n'.join(f'{k}: ok' for k in server.RECEIPT_FIELDS)
        for fake_closer in ('> ~~~', '- ~~~', '    ~~~'):
            parsed = jobs.parse_host_receipt(f'~~~text\n{fake_closer}\n{full_rcpt}\n')
            self.assertIs(parsed['receipt_valid'], False, fake_closer)
        comp_p = jobs.compact_result({'summary': '~~~text\n> ~~~\n' + ('a' * 9000) + '\n~~~\n\n' + full_rcpt, 'receipt_valid': True})
        self.assertIs(comp_p['receipt_valid'], True)
        self.assertIs(jobs.parse_host_receipt(comp_p['summary'])['receipt_valid'], True)
        # R4-1A-P1-09 & R4-2-P1-06: Unified lock owner grammar (no '=', reject bare CR).
        lock_dir = self.root / 'r4-owner-lock'
        lock_dir.mkdir()
        for raw, exp in ((b'owner_token=abc-123\n', 'abc-123'), (b'abc-123\n', 'abc-123'),
                         (b'owner_token=abc-123\r\n', 'abc-123'), (b'owner_token=q==\n', None),
                         (b'q==\n', None), (b'owner_token=q\r', None), (b'owner_token= q\n', None)):
            (lock_dir / 'owner').write_bytes(raw)
            self.assertEqual(jobs._read_lock_owner(lock_dir), exp, raw)
        # R4-1A-P1-11 & R4-2-P1-03: Aggregate byte postcondition + producer/scope truncation flags and counts.
        huge = {'ok': False, 'error': 'E' * worktree.MAX_STATE_BYTES,
                'changed_files': [f'f{i}.py' for i in range(200)], 'changed_files_count': 201,
                'ignored_new_entries': [f'i{i}' for i in range(20)], 'ignored_new_count': 21,
                'allowed_paths': ['a' * 200 for _ in range(400)]}
        comp = jobs.compact_result(huge)
        self.assertLessEqual(len(json.dumps(comp, ensure_ascii=False).encode('utf-8')), jobs.MAX_RESULT_BYTES)
        self.assertIs(comp.get('changed_files_truncated'), True)
        self.assertIs(comp.get('ignored_new_entries_truncated'), True)
        self.assertIs(comp.get('allowed_paths_truncated'), True)
        self.assertEqual(comp.get('allowed_paths_count'), 400)
        self.assertIn('merged bridge-owned worktrees are removed by the Leader via '
                      'worktree_cleanup(..., merged_only=True) at AI_BRIDGE_DEPTH=0, under a reacquired landing lock '
                      'after settlement (for landings with landing_status: landed)', server.VERIFY_CONTRACT)
        self.assertIn('never remove unmerged or active worktrees', server.VERIFY_CONTRACT)
        for contract in (server.LAND_CONTRACT, server.VERIFY_CONTRACT):
            self.assertIn('Never read or mutate private bridge state files or invoke bridge tools under '
                          'AI_BRIDGE_DEPTH=1', contract)


class AsyncStageVerifyTests(_Fixture):
    """Always discovered on Host; no opt-in environment variable or ps-based skip."""
    def test_detached_sandboxed_codex_task_gets_only_its_progress_directory(self):
        repo, _ = self.repo()
        fixture = self.root / 'sandboxed-fixture-cli'
        fixture.write_text('#!' + sys.executable + '\n' + '''
import json, os, sys, time
from pathlib import Path
args = sys.argv[1:]
progress = Path(os.environ['AI_BRIDGE_PROGRESS_FILE'])
assert args[args.index('-s') + 1] == 'workspace-write'
assert args[args.index('--add-dir') + 1] == str(progress.parent)
assert progress.parent.name == os.environ['AI_BRIDGE_JOB_ID']
assert progress.parent.parent.name == 'progress'
progress.with_suffix('.json.tmp').write_text(json.dumps({'stage': 'native_tests', 'progress': 100}))
progress.with_suffix('.json.tmp').replace(progress)
time.sleep(.5)
Path(args[args.index('-o') + 1]).write_text('sandboxed fixture completed')
''')
        fixture.chmod(0o700)
        os.environ['AI_BRIDGE_CODEX_BIN'] = str(test_bridge.fixture_cli(fixture))
        with mock.patch.object(worktree, 'uid_tmp_root', return_value=self.root), \
                mock.patch.object(worktree, 'default_worktree_root', return_value=self.root / 'trees'):
            row = server.execute('codex_write', dict(prompt='owned fixture only', repo_path=str(repo),
                                                        timeout_sec=30))
        self.jid = row['job_id']
        self.addCleanup(self.settle)
        deadline = time.monotonic() + 15
        while row['status'] == 'running' and time.monotonic() < deadline:
            row = jobs.status(self.jid, wait_sec=1)
        self.assertEqual(row['status'], 'done')
        self.assertTrue(row['ok'])
        self.assertEqual(row['stage'], 'native_tests')
        self.assertEqual(row['stage_progress'], 100)
        self.assertFalse((runner.STATE / 'progress' / self.jid).exists())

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
        os.environ['AI_BRIDGE_CODEX_BIN'] = str(test_bridge.fixture_cli(fixture))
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
        if pc.IS_WINDOWS:
            self.assertEqual(pc.query_job_object_pids(pc.job_object_name(self.jid)), ('dead', []))
        else:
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
        self.assertEqual(row['exit_code'], 1 if pc.IS_WINDOWS else -signal.SIGKILL)
        self.assertFalse(jobs.pid_alive(pid))
        self.assertFalse(jobs.pause_path(self.jid).exists())

    def test_detached_immediate_cancel_retains_semantics(self):
        repo, pid = self.launch()
        row = jobs.cancel(self.jid, 'codex')
        self.assertEqual(row['status'], 'cancelled', row)
        self.assertIs(row['verify_mutation_detected'], False)
        self.assertIs(row['tracked_tree_mutated'], False)
        self.assertFalse((repo / 'local' / 'observed_pause').exists())
        self.assertFalse(jobs.pid_alive(pid))

    def test_detached_verify_mutation_is_flagged(self):
        self.launch('mutate')
        row = jobs.status(self.jid, 10, 'codex')
        self.assertEqual(row['status'], 'failed', row)
        self.assertFalse(row['ok'])
        self.assertTrue(row['verify_mutation_detected'])
        self.assertTrue(row['tracked_tree_mutated'])

    def test_r4_workspace_enotdir_launch_pending_sync_review_and_impossible_pairs(self):
        repo, _ = self.repo()
        base_sha = worktree.git(str(repo), 'rev-parse', 'HEAD')
        # R4-1A-P1-04: _settle_launch_failure retains unsettled when launch_pending=True.
        jid = '1' * 32
        jdata = dict(job_id=jid, engine='codex', status='running', phase='running',
                     model='gpt-6.1-sol', reasoning_effort='high', started_at='2026-12-12T00:00:00Z',
                     repo_path=str(repo), worktree_path=str(repo), branch_name='main',
                     base_sha=base_sha, started_epoch=1.0, updated_at=1.0, launch_pending=True,
                     worker_pid=999999, worker_pgid=999999, recent_events=[], changed_files_count=0,
                     mode='verify', run_kind='verify')
        jobs.atomic(jobs.job_path(jid), jdata)
        fake_proc = mock.MagicMock(pid=999999)
        fake_proc.poll.return_value = 1
        with mock.patch.object(jobs, 'worker_group_state', return_value='dead'), \
             mock.patch.object(jobs, 'cli_group_state', return_value='dead'):
            jobs._settle_launch_failure(jid, fake_proc, 'fake-ident')
        self.assertEqual(jobs.load(jid)['status'], 'unsettled')
        self.assertNotEqual(jobs.workspace_status({'repo_path': str(repo)})['state'], 'idle')
        jobs.job_path(jid).unlink()
        # R4-1A-P1-05: Unsettled synchronous review persists record while child group is alive.
        with mock.patch.object(runner, 'run_engine', return_value={'ok': False, 'unsettled': True, 'unsettled_pgid': 33333, 'error': 'unsettled'}), \
             mock.patch.object(jobs, 'cli_group_state', return_value='alive'):
            res_rev = test_bridge.review_result('claude', {'cwd': str(repo), 'base': base_sha})
            self.assertTrue(res_rev.get('unsettled'))
            ws_rev = jobs.workspace_status({'repo_path': str(repo)})
            self.assertEqual(ws_rev['state'], 'busy')
            self.assertIn('active_job', ws_rev['reasons'])
        for f in (runner.STATE / 'sync-reviews').glob('*.json'):
            f.unlink()
        # R4-1A-P1-06 & 07: Missing/symlinked result on done job, string markers, terminal launch_pending, orphan failed+ok=True.
        jid2 = '2' * 32
        rpath2 = jobs.job_path(jid2).with_suffix('.result.json')
        done_rec = dict(jdata, job_id=jid2, status='done', phase='done', launch_pending=False)
        jobs.atomic(jobs.job_path(jid2), done_rec)
        v = jobs.view(done_rec)
        self.assertIs(v['ok'], False)
        self.assertIs(v.get('result_unverified'), True)
        self.assertEqual(jobs.workspace_status({'repo_path': str(repo)})['state'], 'unknown')
        ext = self.root / 'ext-res.json'
        ext.write_text(json.dumps({'ok': True, 'terminal_status': 'done', 'summary': 'ok'}))
        with self.subTest('symlinked result'):
            test_bridge.file_link(rpath2, ext)
            self.assertIs(jobs.view(done_rec)['ok'], False)
            rpath2.unlink()
        for jd, rd in (
            (dict(done_rec, status='cancelled', settled_from_unsettled='false'), {'ok': False, 'terminal_status': 'unsettled'}),
            (dict(done_rec, status='failed', reconciled_crash='false'), {'ok': False, 'terminal_status': 'unsettled'}),
            (dict(done_rec, status='done', launch_pending=True), {'ok': True, 'terminal_status': 'done'}),
        ):
            jobs.atomic(jobs.job_path(jid2), jd)
            jobs.atomic(rpath2, rd)
            ws_bad = jobs.workspace_status({'repo_path': str(repo)})
            self.assertEqual(ws_bad['state'], 'unknown')
            self.assertIn('unsafe_jobs', ws_bad['reasons'])
        jobs.job_path(jid2).unlink()
        jobs.atomic(rpath2, {'ok': True, 'terminal_status': 'failed'})
        self.assertEqual(jobs.workspace_status({'repo_path': str(repo)})['state'], 'unknown')
        rpath2.unlink()
        # R4-1A-P1-08: ENOTDIR in _fs_identity_chain fails closed as unsafe_jobs.
        reg = self.root / 'not-a-dir'
        reg.write_text('x')
        jid3 = '3' * 32
        jobs.atomic(jobs.job_path(jid3), dict(done_rec, job_id=jid3, status='running', phase='running',
                                              repo_path=str(reg / 'child'), worktree_path=str(reg / 'child')))
        ws_enotdir = jobs.workspace_status({'repo_path': str(repo)})
        self.assertEqual(ws_enotdir['state'], 'unknown')
        self.assertIn('unsafe_jobs', ws_enotdir['reasons'])
        jobs.job_path(jid3).unlink()

    def test_r5_container_exit_nbsp_contradictory_receipts_sync_review_and_budget(self):
        repo, _ = self.repo()
        # R5-1A-P1-03 & R5-2-P1-01: Blockquote/list container exit + ASCII-only closing fence (NBSP rejected).
        t1, o1 = jobs._scan_fences('> ```\n> quoted\n\n```\nreal_fenced\n')
        self.assertFalse(t1[2][3])
        self.assertTrue(t1[4][3])
        self.assertIsNotNone(o1)
        t2, o2 = jobs._scan_fences('- ```\n  in list\n\n```\nreal_fenced\n')
        self.assertTrue(t2[4][3])
        self.assertIsNotNone(o2)
        t3, o3 = jobs._scan_fences('```\ncode\n```\u00a0\nstill_fenced\n')
        self.assertTrue(t3[3][3])
        self.assertIsNotNone(o3)
        self.assertEqual(jobs._trailing_receipt_block('> ```\n> quoted\n\n```\nstatus: landed\n')[0], [])
        self.assertEqual(jobs._trailing_receipt_block('- ```\n  list\n\n```\nstatus: landed\n')[0], [])
        self.assertEqual(jobs._trailing_receipt_block('```\ncode\n```\u00a0\nstatus: landed\n')[0], [])
        entries, _, _, _ = jobs._trailing_receipt_block(
            '> ```\n> quoted\n\n```\nstatus: fake\n```\u00a0\nstatus: still_fake\n```\nstatus: landed\n')
        self.assertEqual(entries, ['status: landed'])
        # R5-1A-P1-05: Contradictory timed_out/ok/marker receipts fail closed; explicit reconciled_crash=False respected.
        for bad_res in (
            {'ok': True, 'timed_out': True},
            {'ok': False, 'terminal_status': 'done', 'timed_out': True},
            {'ok': True, 'terminal_status': 'done', 'timed_out': True},
        ):
            self.assertFalse(jobs._result_self_consistent(bad_res))
        ok_res = {'ok': True, 'terminal_status': 'done'}
        for bad_job in (
            {'status': 'done', 'launch_pending': 'yes'},
            {'status': 'done', 'reconciled_crash': 'no'},
            {'status': 'done', 'settled_from_unsettled': 1},
            {'status': 'done', 'launch_pending': True},
            {'status': 'failed', 'ok': False, 'reconciled_crash': False,
             'recent_events': ['supervisor exited without final receipt']},
        ):
            self.assertFalse(jobs._receipt_pair_valid(bad_job, ok_res))
        # R5-1A-P1-02 & P2-01: Active sync review blocks active_job_for_worktree; preflight/pre-spawn errors stay clean.
        rec = worktree.create(str(repo), 'main', 'ai-bridge/r5-sync')
        self.addCleanup(worktree.cleanup, str(repo), rec['worktree_path'], rec['branch_name'])
        wt = rec['worktree_path']
        with jobs.active_sync_review(wt, 'codex') as tracker:
            self.assertEqual(jobs.active_job_for_worktree(wt), tracker.rev_id)
            self.assertIsNone(jobs.active_job_for_worktree(wt, exclude_modes=('review',)))
        self.assertIsNone(jobs.active_job_for_worktree(wt))
        marked = []
        orig_mlp = jobs._SyncReviewTracker.mark_launch_pending
        def spy_mlp(tr):
            marked.append(True)
            return orig_mlp(tr)
        with mock.patch.object(jobs._SyncReviewTracker, 'mark_launch_pending', spy_mlp):
            with self.assertRaisesRegex(runner.BridgeError, 'candidate_digest mismatch'):
                test_bridge.review_result('codex', {'cwd': wt, 'instructions': 'review', 'expected_digest': 'sha256:' + '0' * 64})
        self.assertEqual(marked, [])
        with mock.patch.object(jobs._SyncReviewTracker, 'mark_launch_pending', spy_mlp), \
             mock.patch.object(runner, 'codex_exec', side_effect=runner.BridgeError('pre-spawn boom')):
            with self.assertRaisesRegex(runner.BridgeError, 'pre-spawn boom'):
                test_bridge.review_result('codex', {'cwd': wt, 'instructions': 'review'})
        self.assertEqual(marked, [True])
        sr_dir = runner.STATE / 'sync-reviews'
        self.assertEqual(list(sr_dir.iterdir()) if sr_dir.exists() else [], [])
        # R5-1A-P2-04, P2-05 & R7-1A-P2-05: True >MAX_RESULT_BYTES aggregate budget, malformed commits, & sticky review_truncated.
        huge_paths = [f'pkg/dir/file_{i:05d}_' + ('a' * 80) + '.py' for i in range(12000)]
        r_huge = {'ok': True, 'review': 'x' * 90000, 'changed_files': huge_paths, 'commits': {'a': 'x'}}
        self.assertGreater(len(json.dumps(r_huge).encode('utf-8')), jobs.MAX_RESULT_BYTES)
        c1 = jobs.compact_result(r_huge)
        self.assertTrue(c1['review_truncated'])
        self.assertEqual(c1['review_full_chars'], 90000)
        self.assertTrue(c1.get('changed_files_truncated'))
        self.assertLessEqual(len(json.dumps(c1).encode('utf-8')), jobs.MAX_RESULT_BYTES)
        c2 = jobs.compact_result(c1)
        self.assertTrue(c2['review_truncated'])
        self.assertEqual(c2['review_full_chars'], 90000)

    def test_r6_fences_linear_time_sync_launch_pending_and_cross_file_receipts(self):
        # R6-1A-P1-02 & R7-1A-P2-04: Production 16-field receipts under indented list continuation & Unicode \u2028 fail closed.
        fields = '\n'.join(f'{k}: ok' for k in server.RECEIPT_FIELDS)
        self.assertTrue(jobs.parse_host_receipt(fields + '\n', server.RECEIPT_FIELDS)['receipt_valid'])
        r_list = jobs.parse_host_receipt('- item\n\n  ~~~\n  example\n\n~~~\n' + fields + '\n', server.RECEIPT_FIELDS)
        self.assertIs(r_list['receipt_valid'], False)
        r_u2028 = jobs.parse_host_receipt('~~~\nfoo\u2028~~~\n' + fields + '\n', server.RECEIPT_FIELDS)
        self.assertIs(r_u2028['receipt_valid'], False)
        # R6-1A-P1-08: Linear runtime on repeated list-marker separator lines (no regex backtracking).
        t0 = time.monotonic()
        jobs.parse_host_receipt('-  ' * 5000)
        self.assertLess(time.monotonic() - t0, 0.25)
        # R6-1A-P1-03: Malformed non-bool launch_pending in sync-review record fails closed (never false idle).
        for bad_lp in (1, 'true'):
            rec = {'review_id': 'a' * 32, 'cwd': str(self.repo), 'pid': 99999999, 'launch_pending': bad_lp}
            self.assertTrue(jobs._sync_review_child_alive(rec))
        # R6-1A-P1-04: Cross-file contradictory reconciliation/timeout markers rejected on both job and result files.
        good_job = {'job_id': 'a' * 32, 'status': 'done', 'ok': True, 'engine': 'codex', 'mode': 'task', 'pid': os.getpid()}
        for bad_res in (
            {'ok': True, 'terminal_status': 'done', 'launch_pending': 1},
            {'ok': True, 'terminal_status': 'done', 'reconciled_crash': 'no'},
            {'ok': True, 'terminal_status': 'done', 'settled_from_unsettled': 1},
        ):
            self.assertFalse(jobs._result_self_consistent(bad_res))
            self.assertFalse(jobs._receipt_pair_valid(good_job, bad_res))
        bad_job_to = dict(good_job, timed_out=True, ok=True)
        self.assertFalse(jobs._job_meta_valid(bad_job_to))
        self.assertFalse(jobs._receipt_pair_valid(bad_job_to, {'ok': True, 'terminal_status': 'done'}))

    def test_tab_residuals_match_four_column_stops_for_containers_and_fences(self):
        for text, is_open in (
                ('- paragraph\n\n\t  ```\n\t  TARGET\n', False),
                ('- > \t```\n', False), ('>\t  ```\n', False), ('>\t ```\n', True),
                ('- \n  - \n\t  ```\n', True), ('- a\n  - b\n\t  ```\n', True),
                ('- a\n\t  > ```\n', False), ('- a\n\t  - ```\n', False),
                ('-\t  ```\n', False), ('- a\n  > b\n\t  > ```\n', False),
                ('>\t- a\n>\t  ```\n', True), ('- ```\n\t  ```\n', True),
                ('- ```\n\t ```\n', False), ('> ```\n>\t  ```\n', True)):
            with self.subTest(text=text):
                tagged, opened = jobs._scan_fences(text)
                expanded, expected = jobs._scan_fences(text.expandtabs(4))
                self.assertEqual(opened, expected)
                self.assertEqual(opened is not None, is_open)
                self.assertEqual([r[3] for r in tagged], [r[3] for r in expanded])
                for line, start, end, _ in tagged:
                    self.assertEqual(line, text[start:end])

    def test_tabbed_preamble_preserves_exact_receipt_span_and_compaction(self):
        fields = '\r\n'.join(f'{k}: ok' for k in server.RECEIPT_FIELDS)
        prefix = '- paragraph\n\n\t  ```\n\t  TARGET\n'
        for preamble in (prefix, prefix + '\t  long preamble\r\n' * 800):
            text = preamble + fields + '\r\n'
            pub, _, start, end = jobs._parse_host_receipt_detail(text)
            self.assertTrue(pub['receipt_valid'])
            self.assertEqual((start, end), (len(preamble), len(preamble) + len(fields)))
            result, truncated, lost = jobs._compact_summary(text, preserve_tail=True, receipt_span=(start, end))
            self.assertEqual(truncated, len(text) > jobs.SUMMARY_LIMIT)
            self.assertFalse(lost)
            self.assertTrue(result.rstrip().endswith(fields))
            self.assertTrue(jobs.parse_host_receipt(result)['receipt_valid'])

    def test_r7_list_indentation_compaction_receipt_invariants_and_unhashable(self):
        fields = '\n'.join(f'{k}: ok' for k in server.RECEIPT_FIELDS)
        # R7-1A-P1-01: Two-space list marker and nested list fence exit reject forged receipts.
        for prefix in ('-  item\n\n  ~~~\n', '- a\n  - b\n\n  ~~~\n  ex\n\n~~~\n'):
            r = jobs.parse_host_receipt(prefix + fields + '\n', server.RECEIPT_FIELDS)
            self.assertIs(r['receipt_valid'], False, prefix)
        # R7-1A-P2-03: Compaction preserves long quoted/list diagnostic preambles (>7000 chars) and receipt validity.
        for prefix in (
            '> ```\n' + ('> line of diagnostic text\n' * 600) + '> ```\n\n',
            '- item\n\n  ~~~\n' + ('  line of diagnostic text\n' * 600) + '  ~~~\n\n',
        ):
            full = prefix + fields
            pub, _, s0, s1 = jobs._parse_host_receipt_detail(full, server.RECEIPT_FIELDS)
            self.assertTrue(pub['receipt_valid'])
            deliv, trunc, rtrunc = jobs._compact_summary(full, preserve_tail=True, receipt_span=(s0, s1))
            self.assertTrue(trunc and not rtrunc)
            self.assertGreater(len(deliv), 7000)
            self.assertTrue(jobs.parse_host_receipt(deliv, server.RECEIPT_FIELDS)['receipt_valid'])
        # R7-1A-P1-02 & P2-02: Contradictory boolean markers across job/result and unhashable terminal_status fail closed.
        good_job = {'job_id': 'a' * 32, 'status': 'done', 'ok': True, 'engine': 'codex', 'mode': 'task', 'pid': os.getpid()}
        good_res = {'ok': True, 'terminal_status': 'done'}
        self.assertFalse(jobs._receipt_pair_valid(dict(good_job, reconciled_crash=True), good_res))
        self.assertFalse(jobs._receipt_pair_valid(good_job, dict(good_res, reconciled_crash=True)))
        self.assertFalse(jobs._receipt_pair_valid(dict(good_job, settled_from_unsettled=True), good_res))
        self.assertFalse(jobs._receipt_pair_valid(good_job, dict(good_res, settled_from_unsettled=True)))
        self.assertFalse(jobs._receipt_pair_valid(dict(good_job, status='failed', ok=False), {'ok': False, 'launch_pending': True}))
        self.assertFalse(jobs._receipt_pair_valid(dict(good_job, status='timed_out', ok=False),
                                                  {'ok': False, 'terminal_status': 'timed_out', 'timed_out': False}))
        self.assertFalse(jobs._result_self_consistent({'ok': True, 'terminal_status': ['done']}))

    def test_r8_blockquote_after_list_receipt_validation_and_byte_budget(self):
        fields = '\n'.join(f'{k}: ok' for k in server.RECEIPT_FIELDS)
        # R8-1A-P1-01 & R9-1A-03/04: Top-level quote, nested-list dedent quote, and thematic breaks reject forged receipts.
        trapped = '- checks completed\n\n> Diagnostic example\n\n  ~~~text\n' + fields + '\n'
        self.assertIs(jobs.parse_host_receipt(trapped, server.RECEIPT_FIELDS)['receipt_valid'], False)
        nested_indented = '- item\n  > quoted\n\n  ~~~\n' + '\n'.join('  ' + ln for ln in fields.splitlines()) + '\n'
        self.assertIs(jobs.parse_host_receipt(nested_indented, server.RECEIPT_FIELDS)['receipt_valid'], False)
        nested_then_top_gt = '- item\n  > quoted\n\n> top quote\n\n  ~~~\n' + fields + '\n'
        self.assertIs(jobs.parse_host_receipt(nested_then_top_gt, server.RECEIPT_FIELDS)['receipt_valid'], False)
        nested_dedent_gt = '- Checks\n  - Tests\n\n  > Note\n\n  ```text\n  output\n\n```\n' + fields + '\n'
        self.assertIs(jobs.parse_host_receipt(nested_dedent_gt, server.RECEIPT_FIELDS)['receipt_valid'], False)
        list_transition = '- Checks\n  - Tests\n\n  > Note\n\n  ~~~text\n  output\n\n1. Receipt example\n\n  ~~~yaml\n' + fields + '\n'
        self.assertIs(jobs.parse_host_receipt(list_transition, server.RECEIPT_FIELDS)['receipt_valid'], False)
        list_fence_to_gt = '- ~~~text\n  first output\n- ~~~\n  second output\n\n> Receipt example\n\n  ~~~yaml\n' + fields + '\n'
        self.assertIs(jobs.parse_host_receipt(list_fence_to_gt, server.RECEIPT_FIELDS)['receipt_valid'], False)
        list_nested_gt_fence = '- Diagnostics\n  > ~~~text\n  > output\n  > ~~~\n> Receipt example\n\n  ~~~yaml\n' + fields + '\n'
        self.assertIs(jobs.parse_host_receipt(list_nested_gt_fence, server.RECEIPT_FIELDS)['receipt_valid'], False)
        list_fence_inner_gt = '- ~~~text\n  > literal quote inside fence\n  ~~~\n\n' + fields + '\n'
        self.assertIs(jobs.parse_host_receipt(list_fence_inner_gt, server.RECEIPT_FIELDS)['receipt_valid'], True)
        # Strict O(N) runtime even on near-matching thematic break sequence.
        t0 = time.monotonic()
        jobs.parse_host_receipt(('-  ' * 5000) + 'a\n' + fields + '\n', server.RECEIPT_FIELDS)
        self.assertLess(time.monotonic() - t0, 0.25)
        for hr in ('* * *', '- - -', '___'):
            self.assertIs(jobs.parse_host_receipt(hr + '\n\n  ~~~\n' + fields + '\n', server.RECEIPT_FIELDS)['receipt_valid'], False, hr)
        nested_closed_by_dedent = '- item\n  > quoted\n\n  ~~~\n' + fields + '\n'
        self.assertIs(jobs.parse_host_receipt(nested_closed_by_dedent, server.RECEIPT_FIELDS)['receipt_valid'], True)
        valid_after_closed = '- checks completed\n\n> Diagnostic example\n\n  ~~~text\n  sample\n  ~~~\n\n' + fields + '\n'
        self.assertIs(jobs.parse_host_receipt(valid_after_closed, server.RECEIPT_FIELDS)['receipt_valid'], True)

        # R8-1A-P2-01, P2-02 & R9-1A-05: unsettled+launch_pending, explicit null rejection, and legacy v1.5.1 settled pairs.
        unsettled_meta = {'job_id': 'a' * 32, 'status': 'unsettled', 'ok': False, 'launch_pending': True,
                          'engine': 'codex', 'mode': 'task', 'pid': os.getpid()}
        self.assertTrue(jobs._job_meta_valid(unsettled_meta))
        self.assertFalse(jobs._job_meta_valid(dict(unsettled_meta, status='failed')))
        self.assertFalse(jobs._result_self_consistent({'ok': False, 'unsettled': None}))
        self.assertFalse(jobs._result_self_consistent({'ok': False, 'timed_out': None}))
        legacy_res = {'ok': False, 'unsettled': True, 'terminal_status': 'unsettled'}
        for st_val in ('failed', 'cancelled'):
            legacy_job = {'job_id': 'b' * 32, 'status': st_val, 'phase': st_val, 'engine': 'codex', 'mode': 'task', 'pid': os.getpid()}
            self.assertTrue(jobs._receipt_pair_valid(legacy_job, legacy_res), st_val)
            self.assertFalse(jobs._receipt_pair_valid(dict(legacy_job, ok=True), legacy_res), st_val)
            self.assertFalse(jobs._receipt_pair_valid(dict(legacy_job, settled_from_unsettled=False), legacy_res), st_val)

        # R8-1A-P2-04 & R9-1A-P2: True aggregate byte-budget enforcement (both patched cap and real 1 MiB cap on retained fields).
        heavy_raw = {
            'ok': True,
            'terminal_status': 'done',
            'review': '中' * 65536,  # ~196 KiB UTF-8, fits 65536 char cap alone
            'summary': '文' * 7500,  # ~22.5 KiB UTF-8
            'changed_files': [f'pkg/mod_{i:03d}/' + ('a' * 200) + '.py' for i in range(200)],
            'allowed_paths': [f'pkg/mod_{i:03d}/' + ('b' * 200) + '.py' for i in range(200)],
        }
        with mock.patch.object(jobs, 'MAX_RESULT_BYTES', 16384):
            with mock.patch.object(jobs, '_enforce_result_byte_budget', side_effect=lambda x: x):
                unbudgeted = jobs.compact_result(heavy_raw)
            self.assertGreater(len(json.dumps(unbudgeted, ensure_ascii=False).encode('utf-8')), 16384)
            budgeted = jobs.compact_result(heavy_raw)
            self.assertLessEqual(len(json.dumps(budgeted, ensure_ascii=False).encode('utf-8')), 16384)
            self.assertTrue(budgeted.get('changed_files_truncated'))
            self.assertTrue(budgeted.get('allowed_paths_truncated'))
            self.assertEqual(budgeted.get('allowed_paths_count'), 200)
            self.assertTrue(budgeted.get('review_truncated'))
        huge_retained = dict(heavy_raw, receipt_fields_present=['k' * 60000 for _ in range(20)])
        with mock.patch.object(jobs, '_enforce_result_byte_budget', side_effect=lambda x: x):
            unbudgeted_real = jobs.compact_result(huge_retained)
        self.assertGreater(len(json.dumps(unbudgeted_real, ensure_ascii=False).encode('utf-8')), jobs.MAX_RESULT_BYTES)
        bounded_real = jobs.compact_result(huge_retained)
        self.assertLessEqual(len(json.dumps(bounded_real, ensure_ascii=False).encode('utf-8')), jobs.MAX_RESULT_BYTES)


if __name__ == '__main__':
    unittest.main()
