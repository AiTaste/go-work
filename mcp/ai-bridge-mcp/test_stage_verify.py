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
from concurrent.futures import ThreadPoolExecutor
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
        os.environ['AI_BRIDGE_CODEX_BIN'] = sys.executable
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
        if data['mode'] not in ('land', 'verify'):
            data.pop('run_kind', None)
        jobs.atomic(jobs.job_path(data['job_id']), data)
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

    def test_disjoint_terminal_results_do_not_mask_ambiguous_jobs(self):
        repo, _, path, _ = self.external_candidate()
        other, _ = self.repo('other')
        with self.subTest(receipt='disjoint read'):
            jobs.atomic(jobs.job_path(self.jid), dict(job_id=self.jid, mode='ask', cwd=str(other),
                                                     status='done', launch_pending=True))
            self.assertEqual(jobs.active_host_job_for_repo(repo), (None, None))
        with self.subTest(receipt='conflicting common directory'):
            self.receipt(status='done', launch_pending=True, repo_path=str(repo), git_common_dir=str(other / '.git'))
            with self.assertRaisesRegex(runner.BridgeError, 'corrupt or contradictory job receipt'):
                jobs.active_host_job_for_repo(repo)
        self.receipt(status='done', repo_path=str(other), worktree_path=str(other))
        for corrupt in (False, True):
            if corrupt:
                jobs.job_path(self.jid).with_suffix('.result.json').write_text('{')
            with self.unchanged_state():
                self.assertEqual(self.status(repo)['reasons'], ['owned_worktree'])
                self.assertTrue(jobs.inspect_candidate(dict(repo_path=str(repo), worktree_path=path))['ok'])
            self.assertIsNone(jobs.active_job_for_worktree(path))
        jobs.atomic(jobs.job_path(self.jid), dict(jobs.load(self.jid), launch_pending=True))
        self.assertEqual(self.status(repo)['state'], 'unknown')
        with self.assertRaises(runner.BridgeError):
            jobs.active_job_for_worktree(path)

    def test_corrupt_receipts_override_busy_including_symlink_fifo_and_oversize(self):
        repo, _ = self.repo()
        self.receipt(repo_path=str(repo), worktree_path=str(repo))
        other = 'b' * 32
        path = jobs.job_path(other)
        valid = json.dumps(dict(job_id=other, status='failed', engine='codex', mode='ask',
                                cwd=str(repo), recent_events=[])).encode()
        path.write_bytes(valid)
        self.assertEqual(self.status(repo)['state'], 'busy')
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


    def landing_fixture(self, repo):
        candidate = worktree.create(str(repo))
        path = candidate['worktree_path']

        def approve():
            digest = worktree.candidate_digest(path, 'base', candidate['base_sha'])['candidate_digest']
            jobs.approve_candidate(dict(repo_path=str(repo), worktree_path=path, expected_digest=digest, note='GO'))
            return dict(repo_path=str(repo), prompt='land W2A', candidate_worktrees=[path], expected_digests=[digest])

        return approve

    def test_nested_vs_external_sibling_landing_and_read_matrix(self):
        repo, _ = self.repo()
        approve = self.landing_fixture(repo)
        b = worktree.create(str(repo))['worktree_path']
        with mock.patch.object(worktree, 'uid_tmp_root', return_value=self.root):
            external = worktree.create(str(repo), worktree_root=str(self.root / 'trees'))['worktree_path']
        ask = dict(cwd=str(repo), prompt='read')
        verify = dict(repo_path=str(repo), prompt='verify', run_kind='verify')
        task = dict(mode='task', worktree_path=b, owned_worktrees=[b])
        review = dict(mode='review', cwd=b, owned_worktrees=[b], owned_worktree=b, worktree_path='')
        land = approve()
        worktree.begin_run(b)
        with mock.patch.object(jobs, 'worker_state', return_value='alive'), mock.patch.object(jobs, '_launch_worker'):
            for flag in ('manifest_release_pending', 'resume_rollback_pending'):
                with self.subTest(verify_pending=flag), mock.patch.object(runner, 'run_engine') as engine, \
                        mock.patch.object(jobs, 'cli_group_state', return_value='dead'):
                    self.receipt(repo_path=str(repo), full_access=False, status='failed', **task, **{flag: True})
                    with self.assertRaisesRegex(runner.BridgeError, 'repository root'):
                        jobs.start_land('codex', verify, '')
                    host = self.receipt(job_id='c' * 32, repo_path=str(repo), worktree_path=str(repo))
                    jobs.land_worker(host['job_id'], verify, threading.Event())
                    engine.assert_not_called()
                    row = jobs.view(jobs.load(host['job_id']))
                    self.assertEqual(row['status'], 'failed')
                    self.assertIn('conflicting active job ' + self.jid, row['error'])
            for case, fields, request, error in (
                    ('verify', task, verify, 'repository root'),
                    ('unsettled', dict(task, status='unsettled'), land, 'repository root'),
                    ('pending', dict(task, manifest_release_pending=True), land, 'repository root'),
                    ('rollback', dict(task, status='failed', resume_rollback_pending=True), land, 'repository root'),
                    ('candidate', dict(mode='task', worktree_path=land['candidate_worktrees'][0]), land, 'candidate worktree'),
                    ('root ask', dict(mode='ask', cwd=str(repo), worktree_path=''), land, 'repository root'),
                    ('root review', dict(mode='review', cwd=str(repo), worktree_path=''), land, 'repository root'),
                    ('escaping cwd', dict(task, cwd=str(repo)), land, 'repository root'),
                    ('mixed roots', dict(review, owned_worktrees=[b, external]), land, 'repository root'),
                    ('traversal', dict(task, owned_worktree=str(Path(b) / '..' / Path(b).name)), land, 'repository root'),
                    ('non-idle review', review, land, 'repository root')):
                with self.subTest(case=case):
                    self.receipt(repo_path=str(repo), full_access=False, **fields)
                    with self.assertRaisesRegex(runner.BridgeError, error):
                        jobs.start_land('codex', request, '')
                    if case == 'unsettled':
                        with self.assertRaisesRegex(runner.BridgeError, self.jid):
                            jobs.start_ask('codex', ask, '')
            for case, fields in (('nested task', task), ('external task', dict(mode='task', worktree_path=external)),
                                 ('nested review', review)):
                with self.subTest(case=case):
                    if case == 'nested review':
                        worktree.end_run(b)
                    self.receipt(repo_path=str(repo), full_access=False, **fields)
                    if case == 'nested task':
                        with mock.patch.object(jobs, 'pid_alive', return_value=True):
                            status = jobs.workspace_status(dict(repo_path=str(repo)))
                        self.assertEqual(status['state'], 'busy')
                        self.assertIn(self.jid, status['active_jobs'])
                    else:
                        land = approve()
                    self.assertTrue(jobs.start_ask('codex', ask, '')['ok'])
                    self.assertTrue(jobs.start_land('codex', land, '')['ok'])

    def test_landing_backfill_before_supervisor_recheck_and_cleanup_blocked(self):
        repo, git = self.repo()
        approve = self.landing_fixture(repo)
        b = worktree.create(str(repo))
        payloads = {}

        def publish(jid, data, payload, engine):
            jobs.atomic(jobs.job_path(jid), dict(data, worker_pid=12345, worker_identity='fixture'))
            payloads[jid] = payload

        with mock.patch.object(jobs, '_launch_worker', side_effect=publish), \
                mock.patch.object(jobs, 'worker_state', return_value='alive'), \
                mock.patch.object(jobs, 'cli_group_state', return_value='dead'), \
                mock.patch.object(runner, 'run_engine', return_value=dict(ok=True, answer='landed')) as engine:
            request = approve()
            ap = jobs._approval_path(request['candidate_worktrees'][0])
            tracked = repo / 'tracked.txt'
            original = tracked.read_bytes()
            tracked.write_bytes(b'dirty')
            with self.assertRaisesRegex(runner.BridgeError, 'tracked changes'):
                jobs.start_land('codex', request, '')
            self.assertEqual(worktree.read_state_json(ap)['state'], 'available')
            tracked.write_bytes(original)
            with mock.patch.dict(os.environ, AI_BRIDGE_REQUIRED_PROCESS='fixture'), \
                    mock.patch.object(pc, 'process_name_running', return_value=False):
                with self.assertRaisesRegex(runner.BridgeError, 'required background process'):
                    jobs.start_land('codex', request, '')
                self.assertEqual(worktree.read_state_json(ap)['state'], 'available')
            for reason in ('cancel', 'crash', 'missing process'):
                jid = jobs.start_land('codex', request, '')['job_id']
                self.assertEqual(worktree.read_state_json(ap)['reserved_by'], jid)
                if reason == 'cancel':
                    jobs.update(jid, cancel_requested=True)
                    jobs.land_worker(jid, payloads[jid], threading.Event())
                elif reason == 'missing process':
                    with mock.patch.dict(os.environ, AI_BRIDGE_REQUIRED_PROCESS='fixture'), \
                            mock.patch.object(pc, 'process_name_running', return_value=False):
                        jobs.land_worker(jid, payloads[jid], threading.Event())
                    self.assertIn('required background process', jobs.view(jobs.load(jid))['error'])
                else:
                    with mock.patch.object(jobs, 'worker_state', return_value='dead'), \
                            mock.patch.object(jobs, 'worker_group_state', return_value='dead'):
                        jobs.reconcile(jid)
                self.assertEqual(worktree.read_state_json(ap)['state'], 'available')
                engine.assert_not_called()
            land = jobs.start_land('codex', request, '')
            jid = land['job_id']
            backfill = jobs.start('codex', dict(repo_path=str(repo), prompt='W3', base_ref=land['base_sha']), '')
            self.assertIn(repo, Path(backfill['worktree_path']).parents)
            for mode in ('land', 'verify'):
                for status in ('running', 'unsettled'):
                    with self.subTest(mode=mode, status=status):
                        jobs.update(jid, mode=mode, status=status)
                        with self.assertRaisesRegex(runner.BridgeError, 'host job ' + jid):
                            worktree.cleanup(str(repo), b['worktree_path'], b['branch_name'])
                        if mode == 'verify':
                            with self.assertRaisesRegex(runner.BridgeError, 'active verify job ' + jid):
                                jobs.start('codex', dict(repo_path=str(repo), prompt='fresh-during-verify',
                                                         base_ref=land['base_sha']), '')
                            b_dig = worktree.candidate_digest(b['worktree_path'], 'base', b['base_sha'])['candidate_digest']
                            with self.assertRaisesRegex(runner.BridgeError, 'active verify job ' + jid):
                                jobs.start('codex', dict(repo_path=str(repo), prompt='resume-during-verify',
                                                         resume_worktree=b['worktree_path'], expected_digest=b_dig), '')
            jobs.update(jid, mode='land', status='running')
            def blocked(*args, **kwargs):
                self.assertEqual(worktree.read_state_json(ap)['consumed_by'], jid)
                kwargs['on_spawn'](12345)
                return dict(ok=True, answer='landing_status: blocked')
            engine.side_effect = blocked
            with mock.patch.object(jobs, 'identity', return_value='fixture'):
                jobs.land_worker(jid, payloads[jid], threading.Event())
            self.assertEqual(worktree.read_state_json(ap)['state'], 'consumed')
            engine.assert_called_once()
            self.assertEqual(jobs.load(jid)['status'], 'done')

            cleanup_args = (str(repo), b['worktree_path'], b['branch_name'])
            mp = worktree.manifest_path(b['worktree_path'])
            before = worktree._read_manifest_file(mp)
            self.receipt(mode='task', status='failed', full_access=False, manifest_release_pending=True,
                         repo_path=str(repo), worktree_path=b['worktree_path'], branch_name=b['branch_name'])
            with self.assertRaisesRegex(runner.BridgeError, 'candidate recovery pending'):
                worktree.cleanup(*cleanup_args)
            self.assertEqual(worktree._read_manifest_file(mp), before)
            self.assertTrue(Path(b['worktree_path']).is_dir())
            self.assertFalse(jobs.reconcile(self.jid).get('manifest_release_pending'))

            request = approve()
            in_cleanup, allow_finish = threading.Event(), threading.Event()
            land_waiting, land_entered = threading.Event(), threading.Event()
            nested = worktree._nested_owned_worktree
            dispatch, count = jobs.dispatch_locked, jobs.running_count

            def pause_cleanup(path):
                in_cleanup.set()
                self.assertTrue(allow_finish.wait(10))
                return nested(path)

            def waiting():
                if in_cleanup.is_set():
                    land_waiting.set()
                return dispatch()

            def entered():
                land_entered.set()
                self.assertEqual(worktree._read_manifest_file(mp)['state'], 'removed')
                return count()

            with mock.patch.object(worktree, '_nested_owned_worktree', side_effect=pause_cleanup), \
                    mock.patch.object(jobs, 'dispatch_locked', side_effect=waiting), \
                    mock.patch.object(jobs, 'running_count', side_effect=entered), \
                    ThreadPoolExecutor(max_workers=2) as pool:
                cleanup = pool.submit(worktree.cleanup, *cleanup_args)
                try:
                    self.assertTrue(in_cleanup.wait(10))
                    landing = pool.submit(jobs.start_land, 'codex', request, '')
                    self.assertTrue(land_waiting.wait(10))
                    self.assertFalse(land_entered.wait(0.2))
                finally:
                    allow_finish.set()
                self.assertTrue(cleanup.result()['cleaned'])
                jid = landing.result()['job_id']
                self.assertTrue(land_entered.is_set())

            # Interrupted keep_worktree=False auto-cleanup: manifest is already removed before terminal write.
            rem_id = 'd' * 32
            self.receipt(job_id=rem_id, mode='task', status='failed', full_access=False,
                         manifest_release_pending=True, repo_path=str(repo),
                         worktree_path=b['worktree_path'], branch_name=b['branch_name'], base_sha=b['base_sha'])
            # Uncertain removal (directory still present) must fail closed and keep pending recovery.
            Path(b['worktree_path']).mkdir()
            self.assertTrue(jobs.reconcile(rem_id).get('manifest_release_pending'))
            Path(b['worktree_path']).rmdir()
            # Once directory and registration are proven absent, reconcile drains pending recovery cleanly.
            self.assertFalse(jobs.reconcile(rem_id).get('manifest_release_pending'))
            self.assertIsNone(jobs.active_job_for_worktree(str(repo), exclude_job_id=jid,
                                                           reject_pending_recovery=True,
                                                           ignore_running_owned_subworktrees=True))

            # Change HEAD only after the supervisor has scanned for overlap.
            scan = jobs.active_job_for_worktree

            def drift(*args, **kwargs):
                result = scan(*args, **kwargs)
                head = git('commit-tree', git('write-tree'), '-p', 'HEAD', '-m', 'target drift')
                git('update-ref', 'HEAD', head, land['base_sha'])
                return result

            with mock.patch.object(jobs, 'active_job_for_worktree', side_effect=drift):
                jobs.land_worker(jid, payloads[jid], threading.Event())
            engine.assert_called_once()
            self.assertEqual(jobs.load(jid)['status'], 'failed')
            self.assertIn('target repository HEAD changed', jobs.view(jobs.load(jid))['error'])
            self.assertEqual(worktree.read_state_json(ap)['state'], 'available')
            jid = jobs.start_land('codex', request, '')['job_id']
            jobs.update(jid, launch_pending=True)
            with mock.patch.object(jobs, 'worker_state', return_value='dead'), \
                    mock.patch.object(jobs, 'worker_group_state', return_value='dead'):
                jobs.reconcile(jid)
            self.assertNotEqual(worktree.read_state_json(ap)['state'], 'available')

    def test_resume_drains_stale_landing_reservation(self):
        repo, _ = self.repo()
        request = self.landing_fixture(repo)()
        path, digest = request['candidate_worktrees'][0], request['expected_digests'][0]
        with mock.patch.object(jobs, '_launch_worker') as launch:
            jid = jobs.start_land('codex', request, '')['job_id']
            data = launch.call_args.args[1]
            jobs.atomic(jobs.job_path(jid), dict(data, status='failed', approval_release_pending=True))
            # A retained snapshot changes the generation without changing either digest.
            worktree.prepare_resume(str(repo), path, digest)
            args = dict(repo_path=str(repo), prompt='resume', resume_worktree=path, expected_digest=digest)
            self.assertEqual(jobs.start('codex', args, '')['resume_count'], 2)
            self.assertFalse(jobs.load(jid).get('approval_release_pending'))
            self.assertEqual(worktree.read_state_json(jobs._approval_path(path))['state'], 'invalidated')

    def test_host_receipt_variants_selection_and_spans(self):
        block = """- **landing_status**: "landed"
* `acceptance_verdict`: pass
block_cause: 'n/a'
---
# internal comment
remote_side_effects: "none"
run_kind: `verify`
new_base_sha: unchanged
merged_tracks: #11
candidates_restored: n/a
checks:
  - "a=pass"
  - 'b=pass'
- **checks**: a=pass; b=pass
...
  artifact_paths: "a#1"
    b#2
blockers_or_anomalies: none""".replace('\n', '\r\n')
        raw = 'x' * 12000 + '\n~~~yaml\n' + block + '\n  ~~~\nchecks: see above'
        parsed, receipt, start, end = jobs._parse_host_receipt_detail(raw, expected_run_kind='verify')
        self.assertTrue(parsed['receipt_valid'], parsed)
        self.assertEqual(raw[start:end], block)
        self.assertEqual(receipt['checks'], 'a=pass; b=pass')
        self.assertEqual(receipt['merged_tracks'], '#11')
        self.assertEqual(receipt['artifact_paths'], 'a#1 b#2')
        compact = jobs.compact_result(dict(summary=raw, receipt_valid=True))
        self.assertIn(block, compact['summary'])
        self.assertTrue(jobs.parse_host_receipt(block + '\nNote\nchecks: see above')['receipt_valid'])
        aside = jobs.parse_host_receipt(block + '\nNote\nchecks: ""')
        self.assertTrue(aside['receipt_valid'], aside)
        self.assertEqual(aside['receipt'], receipt)
        for tail in ('landing_status: blocked',
                     'landing_status: blocked\nmissing_authorization: credentialed\nremote_side_effects: none',
                     'checks: remote verification blocked\nmissing_authorization: remote-read',
                     'checks: remote verification blocked\n**missing_authorization:** remote-read',
                     'missing_authorization: remote-read'):
            with self.subTest(tail=tail):
                final = jobs.parse_host_receipt(block + '\nFinal authorization check\n' + tail)
                self.assertFalse(final['receipt_valid'])
                self.assertIn('run_kind', final['receipt_missing_fields'])
                if 'landing_status' in tail:
                    self.assertEqual(final['receipt']['landing_status'], 'blocked')
                else:
                    self.assertIn('landing_status', final['receipt_missing_fields'])
                    self.assertNotEqual(final['receipt'].get('landing_status'), 'landed')
                if 'remote_side_effects' in tail:
                    self.assertEqual(final['receipt']['remote_side_effects'], 'none')
                    self.assertEqual(final['receipt_fields_present'], 2)
        colon_inside = block.replace('- **landing_status**:', '- **landing_status:**').replace('* `acceptance_verdict`:', '* `acceptance_verdict:`')
        self.assertTrue(jobs.parse_host_receipt(colon_inside, expected_run_kind='verify')['receipt_valid'])
        for inline in ('missing_authorization: credentialed', 'missing_authorization:\r\n  - remote-read',
                       'missing_authorization: ""'):
            with self.subTest(contradictory_inline=inline):
                bad = jobs.parse_host_receipt(block.replace('remote_side_effects:', inline + '\r\nremote_side_effects:'))
                self.assertFalse(bad['receipt_valid'])
                self.assertIn('landing_status', bad['receipt_invalid_fields'])
                self.assertNotIn('', bad['receipt_invalid_fields'])
        for benign in ('none', 'n/a'):
            with self.subTest(benign_missing_auth=benign):
                ok = jobs.parse_host_receipt(block.replace('remote_side_effects:',
                                                           f'missing_authorization: {benign}\r\nremote_side_effects:'))
                self.assertTrue(ok['receipt_valid'], ok)
                self.assertTrue(jobs.parse_host_receipt(block + f'\nNote\nmissing_authorization: {benign}')['receipt_valid'])
        blocked = block.replace('"landed"', 'blocked').replace("block_cause: 'n/a'", 'block_cause: env')
        for key in ('missing_authorization', '- **missing_authorization**', '* `missing_authorization`'):
            with self.subTest(auxiliary_key=key):
                complete = blocked.replace('remote_side_effects:', key + ': credentialed\r\n'
                                           '  approval required\r\nremote_side_effects:')
                blocks = list(jobs._receipt_blocks(complete, set(server.RECEIPT_FIELDS)))
                self.assertEqual(len(blocks), 1)
                parsed, selected, left, right = jobs._parse_host_receipt_detail(complete)
                self.assertTrue(parsed['receipt_valid'], parsed)
                self.assertEqual(complete[left:right], complete)
                self.assertNotIn('missing_authorization', selected)
                self.assertEqual(selected['remote_side_effects'], 'none')
        for suffix in ('\nlanding_status: blocked\nchecks: incomplete', '\n```\nchecks: partial\n```'):
            final = jobs.parse_host_receipt(raw + '\nFinal' + suffix)
            self.assertFalse(final['receipt_valid'])
            self.assertIn('run_kind', final['receipt_missing_fields'])
        for old, new, key in (
                ('a=pass; b=pass', 'a=pass', 'checks'),
                ('#11', '""', 'merged_tracks'),
                ('#11', '', 'merged_tracks'),
                ('"landed"', '"landed\'', 'landing_status'),
                ('`verify`', 'verify\n  extra', 'run_kind'),
                ('"none"', 'none\n  - push', 'remote_side_effects')):
            with self.subTest(new=new):
                broken = jobs.parse_host_receipt(block.replace(old, new))
                self.assertIn(key, broken['receipt_invalid_fields'])
        row = self.run_verify(runner_result=dict(ok=True, answer=block, answer_truncated=True))
        self.assertTrue(row['receipt_valid'] and row['summary_truncated'])
        self.assertFalse(row.get('receipt_truncated'))

    def test_receipt_physical_limits(self):
        def parse(padding):
            return jobs.parse_host_receipt('checks:\n' + padding + '  - ok\nrun_kind: verify',
                                           fields=('checks', 'run_kind'))
        self.assertTrue(parse('#\n\n' * 38 + '---\n')['receipt_valid'])
        self.assertIn('receipt_too_large', parse('#\n\n' * 39)['receipt_invalid_fields'])
        size = len('checks:\n#\n  - ok\nrun_kind: verify')
        padding = '#' + 'é' * ((16384 - size) // 2) + '\n'
        self.assertTrue(parse(padding)['receipt_valid'])
        self.assertIn('receipt_too_large', parse('#' + padding + '\n')['receipt_invalid_fields'])

    def test_host_limits_before_preflight_and_cancel_after_recovery(self):
        with mock.patch.dict(os.environ, AI_BRIDGE_MAX_ANSWER_BYTES='1'), \
                mock.patch.object(jobs, '_launch_worker') as launch:
            with self.assertRaisesRegex(runner.BridgeError, 'AI_BRIDGE_MAX_ANSWER_BYTES'):
                jobs.start_land('codex', dict(repo_path=str(self.root), run_kind='verify'), '')
            launch.assert_not_called()
        for graceful in (True, False):
            self.receipt(mode='land', run_kind='landing', status='failed', approval_release_pending=True)
            with mock.patch.object(jobs, '_release_reservations', return_value=True) as release:
                row = jobs.cancel(self.jid, graceful=graceful)
            release.assert_called_once()
            self.assertNotIn('approval_release_pending', row)
            self.assertEqual(row['status'], 'failed')

    def test_host_receipt_and_tracked_limits(self):
        values = dict(landing_status='landed', acceptance_verdict='pass', block_cause='n/a',
                      remote_side_effects='none', run_kind='verify', new_base_sha='unchanged',
                      merged_tracks='none', candidates_restored='n/a', checks='ok', blockers_or_anomalies='none')
        block = '\n\n\n'.join(k + ': ' + v for k, v in values.items())
        def parse(**changes):
            return jobs.parse_host_receipt('\n'.join(k + ': ' + v for k, v in dict(values, **changes).items()))

        for changes, invalid in (
                (dict(run_kind='landing', landing_status='blocked', remote_side_effects='push'),
                 ['block_cause', 'remote_side_effects']),
                (dict(landing_status='rolled_back'), ['acceptance_verdict', 'landing_status']),
                (dict(run_kind='landing', landing_status='remote_failed'), ['acceptance_verdict']),
                (dict(remote_side_effects='push'), ['remote_side_effects']),
                (dict(new_base_sha='abc1234; def5678'), ['new_base_sha']),
                (dict(new_base_sha='abc1234, def5678'), ['new_base_sha']),
                (dict(new_base_sha='abc1234 def5678'), ['new_base_sha'])):
            parsed = parse(**changes)
            self.assertFalse(parsed['receipt_valid'])
            self.assertEqual(parsed['receipt_invalid_fields'], invalid)
        for sha in ('abc1234', 'unchanged', 'n/a'):
            self.assertTrue(parse(new_base_sha=sha)['receipt_valid'])
        self.assertTrue(parse(landing_status='blocked', block_cause='env', remote_side_effects=' NONE ')['receipt_valid'])
        self.assertTrue(parse(run_kind='landing', acceptance_verdict='fail')['receipt_valid'])
        raw = 'run_kind: landing\n' + 'x' * 50000 + '\n```text\n' + block + '\n```\nClosing note.'
        row = self.run_verify(runner_result=dict(ok=True, answer=raw))
        self.assertTrue(row['summary_truncated'] and row['receipt_valid'])
        self.assertFalse(row.get('receipt_truncated'))
        self.assertEqual(set(row['receipt']), set(server.RECEIPT_FIELDS))
        self.assertEqual(row['receipt']['key_metrics'], 'n/a')
        long_block = block.replace('checks: ok', 'checks: ' + 'x' * 9000)
        compact = jobs.compact_result(dict(summary=long_block, receipt_valid=True))
        self.assertTrue(compact['receipt_valid'] and compact['summary_truncated'])
        self.assertEqual(len(compact['receipt']['checks']), 9000)
        self.assertFalse(jobs.parse_host_receipt(long_block + 'x' * 9000)['receipt_valid'])
        for text, key in ((block.replace('pass', 'nonsense'), 'acceptance_verdict'),
                          (block.replace('verify', 'landing'), 'run_kind'),
                          (block + '\nlanding_status: blocked', 'landing_status')):
            parsed = jobs.parse_host_receipt(text, expected_run_kind='verify')
            self.assertFalse(parsed['receipt_valid'])
            self.assertIn(key, parsed['receipt_invalid_fields'])
        with mock.patch.object(jobs, 'MAX_RESULT_BYTES', 1500):
            compact = jobs.compact_result(dict(summary=raw, receipt_valid=True, diff_stat='d' * 5000))
            self.assertTrue(compact['receipt_valid'])
            self.assertEqual(compact['receipt'], row['receipt'])
        repo = self.root / 'repo'
        with mock.patch.dict(os.environ, AI_BRIDGE_MAX_SUBMODULE_DEPTH='5', AI_BRIDGE_MAX_DIGEST_BYTES='1048576'):
            jobs._tracked_tree_snapshot(repo, depth=5)
            with self.assertRaisesRegex(runner.BridgeError, 'AI_BRIDGE_MAX_SUBMODULE_DEPTH'):
                jobs._tracked_tree_snapshot(repo, depth=6)
            (repo / 'tracked.txt').write_bytes(b'x' * 1048576)
            with self.assertRaisesRegex(runner.BridgeError, 'need at least .*AI_BRIDGE_MAX_DIGEST_BYTES'):
                jobs.tracked_tree_snapshot(repo)

    def test_verify_working_tree_mutation_fails_closed(self):
        row = self.run_verify(lambda repo, git: (repo / 'tracked.txt').write_text('changed'))
        self.assert_violation(row)
        self.assertFalse(row['head_mutated'])

    def test_graceful_pause_refuses_symlink_and_cancel_checks_engine_ownership(self):
        self.receipt()
        target = self.root / 'do-not-touch'
        target.write_text('unchanged')
        test_bridge.file_link(jobs.pause_path(self.jid), target)
        with self.assertRaises((OSError, runner.BridgeError)):
            jobs.cancel(self.jid, 'codex', graceful=True, drain_sec=0)
        self.assertEqual(target.read_text(), 'unchanged')
        self.assertNotIn('pause_requested', jobs.load(self.jid))
        jobs.pause_path(self.jid).unlink()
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

    def test_snapshot_rejects_unmerged_index(self):
        repo, git = self.repo()
        sha = git('rev-parse', 'HEAD:tracked.txt')
        subprocess.run(['git', '-C', str(repo), 'update-index', '--index-info'],
                       input=('0 ' + '0' * 40 + '\ttracked.txt\n100644 ' + sha + ' 1\ttracked.txt\n').encode(),
                       check=True, env=worktree.safe_git_env())
        with self.assertRaises(runner.BridgeError):
            jobs.tracked_tree_snapshot(repo)


if __name__ == '__main__':
    unittest.main()
