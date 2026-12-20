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


class StageVerifyTests(_Fixture):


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


    def landing_candidates(self, repo):
        rec = worktree.create(str(repo), 'main', 'ai-bridge/receipt-cand')
        self.addCleanup(worktree.cleanup, str(repo), rec['worktree_path'], rec['branch_name'])
        st = worktree.stats(rec)
        return [{'worktree_path': rec['worktree_path'], 'branch_name': rec['branch_name'],
                 'base_sha': rec['base_sha'], 'candidate_digest': st['candidate_digest'],
                 'content_digest': st['content_digest']}]


    def test_verify_working_tree_mutation_fails_closed(self):
        row = self.run_verify(lambda repo, git: (repo / 'tracked.txt').write_text('changed'))
        self.assert_violation(row)
        self.assertFalse(row['head_mutated'])


if __name__ == '__main__':
    unittest.main()
