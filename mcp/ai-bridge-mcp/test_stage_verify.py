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
import state_inspect
import test_bridge
import wait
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
        self.scope = state_inspect.local_execution_scope()
        if self.scope is None:
            self.scope = dict(platform='darwin', machine_scope='a' * 64, boot_scope='b' * 64)
            patch = mock.patch.object(state_inspect, 'local_execution_scope', return_value=self.scope)
            patch.start()
            self.addCleanup(patch.stop)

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
        data = dict(job_id=self.jid, engine='codex', status='running', phase='thinking', execution_scope=self.scope,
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
    def test_optional_convergence_receipt_fields(self):
        job = dict(status='done', resumed=True, resume_count=3)
        legacy = dict(ok=True, resumed=True, resume_count=3, terminal_status='done')
        valid = dict(legacy, consecutive_same_file_resumes=3, consecutive_same_file_resumes_capped=False,
                     previous_delta_files_count=2, rework_hotspot_files=['one'],
                     rework_hotspot_files_truncated=False, rework_pingpong_warning='Repeated changes')
        for result in (legacy, valid, jobs.compact_result(valid), dict(legacy, previous_delta_files_count=0)):
            self.assertTrue(jobs._result_self_consistent(result))
            self.assertTrue(jobs._receipt_pair_valid(job, result))
        for change in (dict(previous_delta_files_count=True), dict(previous_delta_files_count=-1),
                       dict(consecutive_same_file_resumes=3.0), dict(consecutive_same_file_resumes=4),
                       dict(consecutive_same_file_resumes_capped=0), dict(rework_hotspot_files_truncated=1),
                       dict(rework_hotspot_files=[None]), dict(rework_hotspot_files='one'),
                       dict(rework_hotspot_files=['a'] * 21), dict(rework_pingpong_warning='x' * 501),
                       dict(rework_pingpong_warning='bad\n'), dict(rework_pingpong_warning=1),
                       dict(consecutive_same_file_resumes=2)):
            with self.subTest(change=change):
                malformed = dict(valid, **change)
                self.assertFalse(jobs._result_self_consistent(malformed))
                self.assertFalse(jobs._receipt_pair_valid(job, malformed))
        self.assertFalse(jobs._receipt_pair_valid(job, dict(legacy, consecutive_same_file_resumes=1,
                                                            consecutive_same_file_resumes_capped=True)))
        with mock.patch.object(jobs, 'MAX_RESULT_BYTES', 512):
            small = jobs.compact_result(dict(valid, rework_hotspot_files=['x' * 800]))
            self.assertEqual(small['rework_hotspot_files'], [])
            self.assertTrue(small['rework_hotspot_files_truncated'])
            self.assertLessEqual(len(json.dumps(small).encode()), 512)
            self.assertTrue(jobs._receipt_pair_valid(job, small))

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

    def test_patch_lease_reverse_exclusion_and_read_only_observation(self):
        repo, git, path, branch = self.external_candidate()
        target = dict(repo_path=str(repo), worktree_path=path)
        digest = jobs.inspect_candidate(target)['candidate_digest']
        lease = jobs.prepare_patch(dict(target, expected_digest=digest, expected_resume_count=0))
        linked = self.root / 'linked'
        git('worktree', 'add', '-b', 'linked', str(linked))
        with self.unchanged_state():
            for root in (repo, linked):
                status = self.status(root)
                self.assertEqual(status['state'], 'busy')
                self.assertIn('patching_worktree', status['reasons'])
            row = jobs.inspect_candidate(target)
            self.assertEqual((row['status'], row['patch_id']), ('patching', lease['patch_id']))
            self.assertTrue(row['requires_independent_review'])
            self.assertFalse(row['scope_applicable'] or row['resume_scope_applicable'])
            self.assertNotIn('patch_token', json.dumps(row))
        with mock.patch.object(jobs, '_launch_worker') as launch:
            for kind in ('landing', 'verify'):
                with self.assertRaisesRegex(runner.BridgeError, 'patching'):
                    jobs.start_land('codex', dict(repo_path=str(linked), prompt='host', run_kind=kind), '')
            for merged in (True, False):
                with self.assertRaisesRegex(runner.BridgeError, 'active patch lease'):
                    worktree.cleanup(str(repo), path, branch, merged_only=merged)
            with self.assertRaisesRegex(runner.BridgeError, 'not idle'):
                jobs.start('codex', dict(repo_path=str(repo), resume_worktree=path,
                                         expected_digest=digest, prompt='work'), '')
            with self.assertRaisesRegex(runner.BridgeError, 'not idle'):
                jobs.approve_candidate(dict(target, expected_digest=digest, note='GO'))
            for review in (jobs.prepare_review, jobs.start_review):
                with self.assertRaisesRegex(runner.BridgeError, 'not idle'):
                    review('codex', dict(cwd=path), '')
            launch.assert_not_called()
        jobs.seal_patch(dict(target, patch_token=lease['patch_token']))
        self.assertNotIn('patching_worktree', self.status(repo)['reasons'])

    def test_patch_survives_reused_linked_origin_without_blocking_other_repos(self):
        repo, git = self.repo()
        linked = self.root / 'linked'
        git('worktree', 'add', '-b', 'linked', str(linked))
        with mock.patch.object(worktree, 'uid_tmp_root', return_value=self.root):
            lease = jobs.prepare_patch(dict(repo_path=str(linked), worktree_root=str(self.root / 'trees')))
        path = lease['worktree_path']
        target = dict(repo_path=str(repo), worktree_path=path)
        git('worktree', 'remove', str(linked))
        unrelated, _ = self.repo('linked')
        with self.assertRaisesRegex(runner.BridgeError, 'ownership manifest mismatch'):
            worktree.owned_manifest(str(unrelated), path, allow_patching=True)
        with self.unchanged_state():
            self.assertEqual(self.status(unrelated)['state'], 'idle')
            status = self.status(repo)
            self.assertEqual(status['state'], 'busy')
            self.assertIn('patching_worktree', status['reasons'])
            self.assertEqual(jobs.inspect_candidate(target)['patch_id'], lease['patch_id'])
        for verify in (False, True):
            jobs._check_host_conflicts(str(unrelated), verify=verify)
            with self.assertRaisesRegex(runner.BridgeError, 'patching'):
                jobs._check_host_conflicts(str(repo), verify=verify)
        sealed = jobs.seal_patch(dict(target, patch_token=lease['patch_token']))
        self.assertTrue(sealed['ok'])
        for verify in (False, True):
            jobs._check_host_conflicts(str(repo), verify=verify)
        self.assertTrue(worktree.cleanup(**target, branch_name=lease['branch_name'])['cleaned'])
        self.assertFalse(Path(path).exists() or git('branch', '--list', lease['branch_name']))

    def test_snapshot_review_survives_missing_and_reused_resume_origin(self):
        repo, git, path, branch = self.external_candidate()
        target = dict(repo_path=str(repo), worktree_path=path)
        linked = self.root / 'linked'
        latest = {}
        for count, action in enumerate(('seal', 'recover')):
            git('worktree', 'add', '--detach', str(linked))
            lease = jobs.prepare_patch(dict(target, repo_path=str(linked), expected_resume_count=count,
                                            expected_digest=jobs.inspect_candidate(target)['candidate_digest'], **latest))
            git('worktree', 'remove', str(linked))
            if action == 'recover':
                self.repo('linked')
            (Path(path) / 'tracked.txt').write_bytes(action.encode())
            live = jobs.inspect_candidate(target)
            args = (dict(patch_token=lease['patch_token']) if action == 'seal' else
                    dict(expected_patch_id=live['patch_id'], expected_digest=live['candidate_digest'],
                         recovery_reason='lost reply'))
            self.assertTrue(jobs.seal_patch(dict(target, action=action, **args))['ok'])
            ctx = jobs.prepare_review('codex', dict(cwd=path, since_snapshot=lease['snapshot_ref'],
                                                    expected_digest=live['candidate_digest']))
            with mock.patch.object(jobs, '_run_read_engine', return_value=dict(ok=True, review='fixture')):
                review = jobs.run_review(ctx, '', revalidate=True)
            self.assertTrue(review['ok'])
            self.assertEqual(review['snapshot_sha'], lease['snapshot_sha'])
            self.assertEqual(review['delta_files'], ['tracked.txt'])
            latest = dict(expected_latest_snapshot_oid=lease['snapshot_sha'])
        self.assertTrue(worktree.cleanup(**target, branch_name=branch)['cleaned'])

    def test_patch_prepare_host_guards(self):
        repo, git, path, _ = self.external_candidate()
        base = git('rev-parse', 'HEAD')
        create = dict(repo_path=str(repo))
        patch = dict(create, worktree_path=path, expected_resume_count=0,
                     expected_digest=jobs.inspect_candidate(dict(create, worktree_path=path))['candidate_digest'])
        with mock.patch.object(jobs, '_reconcile_for_dispatch', side_effect=jobs.load):
            for host in (dict(mode='verify'), dict(mode='land', status='unsettled'),
                         dict(mode='land', status='failed', approval_release_pending=True)):
                self.receipt(repo_path=str(repo), worktree_path=str(repo), base_sha=base, **host)
                for args in (dict(create, base_ref=base), patch):
                    with self.assertRaises(runner.BridgeError):
                        jobs.prepare_patch(args)
            self.receipt(repo_path=str(repo), worktree_path=str(repo), mode='land', base_sha=base,
                         candidates=[dict(worktree_path=path)])
            for args in (create, dict(create, base_ref='0' * 40), patch):
                with self.assertRaises(runner.BridgeError):
                    jobs.prepare_patch(args)
            sibling = jobs.prepare_patch(dict(create, base_ref=base))
            self.assertEqual(sibling['base_sha'], base)
            target = dict(create, worktree_path=sibling['worktree_path'])
            with jobs.dispatch_locked(), worktree.hold_ancestor_leases(sibling['worktree_path']):
                row = worktree.owned_manifest(str(repo), sibling['worktree_path'], allow_patching=True)
                self.assertFalse(worktree._abandon_unmodified_create_locked(str(repo), row))
            abandoned = jobs.seal_patch(dict(target, action='abandon', patch_token=sibling['patch_token']))
            self.assertTrue(abandoned['ok'] and abandoned['preserved'] and abandoned['deferred_for_active_host'])
            self.assertEqual((abandoned['cleaned'], abandoned['resume_count']), (False, 0))
            self.assertTrue(Path(sibling['worktree_path']).is_dir())
            self.assertEqual(git('rev-parse', sibling['branch_name']), base)
            idle = worktree.owned_manifest(str(repo), sibling['worktree_path'])
            self.assertEqual((idle['status'], idle['patch_origin']), ('idle', 'leader_patch'))
            self.assertTrue(idle['requires_independent_review'])
            self.assertNotIn('patch_token_hash', idle)

    def test_repo_root_is_not_private_state_and_managed_lock_lifecycle(self):
        repo, _ = self.repo()
        locks = repo / 'local/locks'
        locks.mkdir(parents=True)
        ordinary = (repo, locks.parent, locks)
        open_dir = pc.open_pinned_dir
        verify_handle = pc._verify_handle
        strict_paths = []
        explicit_state_bases = []

        def open_repo(path, **kwargs):
            if pc.paths_equal(path, repo):
                self.assertFalse(kwargs.get('verify_owner_check', False))
                if 'state_base' in kwargs:
                    explicit_state_bases.append(kwargs['state_base'])
                else:
                    self.assertFalse(kwargs.get('state_base', False))
            return open_dir(path, **kwargs)

        def strict(handle, *args, **kwargs):
            path = pc._final_path(handle)
            if path.startswith('\\\\?\\UNC\\'):
                path = '\\\\' + path[8:]
            elif path.startswith('\\\\?\\'):
                path = path[4:]
            self.assertFalse(any(pc.paths_equal(path, parent) for parent in ordinary))
            strict_paths.append((Path(path).name, kwargs.get('state_base')))
            return verify_handle(handle, *args, **kwargs)

        with mock.patch.object(pc, 'open_pinned_dir', side_effect=open_repo), \
                mock.patch.object(pc, '_verify_handle', side_effect=strict):
            self.assertEqual(worktree.main_worktree_root(str(repo)), repo)
            self.assertEqual(self.status(repo)['state'], 'idle')
            name = jobs._landing_name('main')
            with contextlib.ExitStack() as hold:
                identity = pc.acquire_landing_lock(repo, name, b'owner_token=abc\n', '.tmp', hold=hold)
                pc.verify_landing_lock(repo, name, identity, 'abc')
                self.assertEqual(self.status(repo)['state'], 'busy')
            pc.release_landing_lock(repo, name, identity, 'abc')
            status = self.status(repo)
            self.assertEqual((status['state'], status['active_jobs'], status['owned_worktrees']), ('idle', [], []))
        self.assertGreaterEqual(len(explicit_state_bases), 2)
        self.assertTrue(all(value is (not pc.IS_WINDOWS) for value in explicit_state_bases))
        if pc.IS_WINDOWS:
            for leaf in (name, '.tmp', 'owner'):
                self.assertIn((leaf, True), strict_paths)
        self.assertFalse((locks / name).exists())

    @unittest.skipIf(pc.IS_WINDOWS, 'POSIX permissions')
    def test_group_writable_repo_without_lock_parents_keeps_status_unknown(self):
        repo, _ = self.repo()
        repo.chmod(0o775)
        self.assertFalse((repo / 'local/locks').exists())
        status = self.status(repo)
        self.assertEqual(status['state'], 'unknown')
        self.assertIn('unsafe_landing_lock', status['reasons'])
        with self.assertRaises(PermissionError):
            pc.acquire_landing_lock(repo, jobs._landing_name('main'), b'owner_token=abc\n', '.tmp')
        self.assertFalse((repo / 'local').exists())

    def test_reparse_repo_or_lock_parent_keeps_status_unknown(self):
        repo, _ = self.repo()
        locks = repo / 'local/locks'
        locks.mkdir(parents=True)
        is_reparse = pc.is_reparse_point
        for bad in (repo, locks.parent, locks):
            with self.subTest(path=bad), mock.patch.object(
                    pc, 'is_reparse_point', side_effect=lambda path: pc.paths_equal(path, bad) or is_reparse(path)):
                with self.assertRaises(runner.BridgeError):
                    if bad == repo:
                        worktree.main_worktree_root(str(repo))
                    else:
                        worktree._reject_symlink_components(locks)
                status = self.status(repo)
                self.assertEqual(status['state'], 'unknown')
                self.assertTrue(status['landing_lock_present'])
                if bad == repo and pc.IS_WINDOWS:
                    self.assertEqual(status['reasons'], ['unsafe_repo'])
                    self.assertEqual(status['recovery_hint'],
                                     'Check repository access and local Git availability, then retry workspace_status.')
                else:
                    self.assertEqual(status['reasons'], ['landing_lock_present', 'unsafe_landing_lock'])
                    self.assertEqual(status['recovery_hint'],
                                     'Verify the landing lock owner and branch, and check the lock path for '
                                     'symlink/reparse points or Windows ACL/owner failures before retrying workspace_status.')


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
            self.assertEqual(jobs.active_host_job_for_repo(repo), (None, None))
            with self.assertRaisesRegex(runner.BridgeError, 'corrupt or contradictory job receipt'):
                jobs.active_host_job_for_repo(other)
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


class ManagedLockTests(_Fixture):
    def test_host_holds_lock_through_settlement_and_post_verification(self):
        repo, _ = self.repo()
        acquire, verify_lock = pc.acquire_landing_lock, jobs._verify_host_lock
        finish, release = jobs._finish, jobs._drain_landing_lock_release
        args = dict(repo_path=str(repo), prompt='check', run_kind='verify', require_managed_lock=True)
        for failure in (None, 'engine', 'post_verify'):
            events = []

            def acquire_held(*args, hold, **kwargs):
                identity = acquire(*args, hold=hold, **kwargs)
                events.append('acquire')
                hold.callback(events.append, 'close')
                return identity

            def check_lock(data):
                self.assertNotIn('close', events)
                verify_lock(data)
                if 'engine' in events:
                    self.assertIn('settle', events)
                    if failure == 'post_verify':
                        raise PermissionError('post-run verification failed')
                events.append('verify')

            def engine(*args, **kwargs):
                self.assertEqual(events, ['acquire', 'verify'])
                events.append('engine')
                if failure == 'engine':
                    raise runner.BridgeError('fixture engine failed')
                return dict(ok=False, answer='fixture')

            def settle(data):
                if 'engine' in events and 'finish' not in events:
                    self.assertNotIn('close', events)
                    events.append('settle')
                return 'dead'

            def finish_closed(*args, **kwargs):
                self.assertEqual(events[-1], 'close')
                events.append('finish')
                return finish(*args, **kwargs)

            def release_closed(*args, **kwargs):
                self.assertEqual(events[-1], 'finish')
                events.append('release')
                return release(*args, **kwargs)

            with self.subTest(failure=failure), mock.patch.object(jobs, '_launch_worker') as launch:
                jobs.start_land('codex', args, '')
                jid, data, payload, _ = launch.call_args.args
                jobs.atomic(jobs.job_path(jid), dict(data, worker_pid=12345, worker_identity='fixture'))
                with mock.patch.object(pc, 'acquire_landing_lock', side_effect=acquire_held), \
                        mock.patch.object(jobs, '_verify_host_lock', side_effect=check_lock), \
                        mock.patch.object(runner, 'run_engine', side_effect=engine), \
                        mock.patch.object(jobs, 'cli_group_state', side_effect=settle), \
                        mock.patch.object(jobs, '_finish', side_effect=finish_closed), \
                        mock.patch.object(jobs, '_drain_landing_lock_release', side_effect=release_closed):
                    jobs.land_worker(jid, payload, threading.Event())
                self.assertEqual(events, ['acquire', 'verify', 'engine', 'settle']
                                 + ([] if failure == 'post_verify' else ['verify'])
                                 + ['close', 'finish', 'release'])
                final = jobs.load(jid)
                self.assertEqual(final['landing_lock_state'], 'held' if failure == 'post_verify' else 'released')
                self.assertFalse(final['landing_lock_release_pending'])

    def test_detached_supervisor_self_releases_before_wait_completion(self):
        repo, _ = self.repo()
        script = test_bridge.codex_fixture(self.root / 'engine', 'verified', """
owner, = Path('local/locks').glob('landing-*.lock/owner')
assert b'Bridge-managed landing lock is active' in prompt.splitlines()[0]
assert 'managed_by=ai-bridge-mcp' in owner.read_text()
Path('seen').touch()
""")
        os.environ['AI_BRIDGE_CODEX_BIN'] = str(script)
        exited = threading.Event()

        def wait_only(proc, jid):
            proc.wait()
            exited.set()

        with contextlib.ExitStack() as stack:
            # Sandbox ps may be unavailable. The child, Git, fixture CLI and lock I/O are real.
            stack.enter_context(mock.patch.object(jobs, '_HOST_CHILD_UMASK', 0o027))
            if not pc.IS_WINDOWS and not jobs.identity(os.getpid()):
                stack.enter_context(mock.patch.object(jobs, 'identity', return_value='fixture'))
            stack.enter_context(mock.patch.object(jobs, '_reap_host', side_effect=wait_only))
            row = server.execute('codex_land_full_access', dict(repo_path=str(repo), prompt='check',
                                 run_kind='verify', require_managed_lock=True))
            jid = row['job_id']
            result = wait.wait(wait.parse_args(['--job-id', jid, '--timeout-sec', '30']))
            self.assertTrue(exited.wait(10))
        final = jobs.status(jid)
        self.assertEqual(result['statuses'][jid], 'done', final)
        self.assertTrue((repo / 'seen').exists())
        if not pc.IS_WINDOWS:
            self.assertEqual((repo / 'seen').stat().st_mode & 0o777, 0o640)
        self.assertEqual(final['landing_lock_state'], 'released')
        self.assertFalse(list((repo / 'local/locks').iterdir()))

    def test_agy_and_opencode_full_access_verify_and_preflight(self):
        repo, git = self.repo()
        head = git('rev-parse', 'HEAD')
        receipt_body = (
            f'landing_status: landed\nacceptance_verdict: pass\nblock_cause: n/a\n'
            f'remote_side_effects: none\nrun_kind: verify\nnew_base_sha: {head}\n'
            f'merged_tracks: n/a\ncandidates_restored: n/a\nchecks: unit=pass (1/1)\n'
            f'docs_updated: local/ only\nblockers_or_anomalies: none\n'
        )
        # Verify preflight fails fast BEFORE creating jobs or locks.
        with mock.patch.dict(os.environ, AI_BRIDGE_AGY_BIN=str(self.root / 'missing-agy')):
            with self.assertRaisesRegex(runner.BridgeError, 'not executable'):
                server.execute('agy_land_full_access', dict(
                    repo_path=str(repo), prompt='check', run_kind='verify', require_managed_lock=True))
        self.assertFalse((repo / 'local/locks').exists())
        self.assertFalse(list((self.root / 'state/jobs').glob('*.json')))

        oc_script = self.root / 'oc_verify_fixture'
        oc_script.write_text(
            '#!' + sys.executable + '\n'
            'import json, os, sys\nfrom pathlib import Path\n'
            'prompt = sys.stdin.read()\n'
            'assert "Bridge-managed landing lock is active" in prompt.splitlines()[0]\n'
            'assert os.environ.get("PYTHONDONTWRITEBYTECODE") == "1"\n'
            'cfg = json.loads(os.environ["OPENCODE_CONFIG_CONTENT"])\n'
            'assert cfg["permission"]["external_directory"] == "allow"\n'
            'assert cfg["permission"]["webfetch"] == "deny"\n'
            'assert cfg["permission"]["task"] == "deny"\n'
            'Path(os.environ["AI_BRIDGE_PROGRESS_FILE"]).write_text(\n'
            '    json.dumps({"stage": "verify_done", "progress": 100}), encoding="utf-8")\n'
            'Path("seen_opencode").touch()\n'
            'print(json.dumps({"type": "step_start"}))\n'
            'print(json.dumps({"type": "text", "part": {"id": "p1", "type": "text", "text": "Checking tests."}}))\n'
            'print(json.dumps({"type": "tool_use", "part": {"type": "tool", "tool": "bash"}}))\n'
            'print(json.dumps({"type": "step_finish"}))\n'
            'print(json.dumps({"type": "step_start"}))\n'
            f'print(json.dumps({{"type": "text", "part": {{"id": "p2", "type": "text", "text": {receipt_body!r}}}}}))\n'
            'print(json.dumps({"type": "step_finish"}))\n',
            encoding='utf-8')
        oc_script.chmod(0o755)
        oc_bin = test_bridge.fixture_cli(oc_script)

        agy_script = self.root / 'agy_verify_fixture'
        agy_script.write_text(
            '#!' + sys.executable + '\n'
            'import json, os, sys\nfrom pathlib import Path\n'
            'ev = json.loads(sys.stdin.read())\n'
            'assert ev["event"] == "user"\n'
            'assert "Bridge-managed landing lock is active" in ev["message"]["content"].splitlines()[0]\n'
            'assert "--no-server" in sys.argv and "--dangerously-skip-permissions" in sys.argv\n'
            'assert "--sandbox" not in sys.argv\n'
            'assert os.environ.get("PYTHONDONTWRITEBYTECODE") == "1"\n'
            'Path(os.environ["AI_BRIDGE_PROGRESS_FILE"]).write_text(\n'
            '    json.dumps({"stage": "verify_done", "progress": 100}), encoding="utf-8")\n'
            'Path("seen_agy").touch()\n'
            f'print(json.dumps({{"event": "result", "result": {{"status": "SUCCESS", "response": {receipt_body!r}}}}}))\n',
            encoding='utf-8')
        agy_script.chmod(0o755)
        agy_bin = test_bridge.fixture_cli(agy_script)

        with mock.patch.dict(os.environ, AI_BRIDGE_OPENCODE_BIN=str(oc_bin),
                             AI_BRIDGE_FULL_ACCESS_PASS_ENV='OPENCODE_CONFIG_CONTENT'):
            with self.assertRaisesRegex(runner.BridgeError, 'OPENCODE_CONFIG_CONTENT'):
                server.execute('opencode_land_full_access', dict(
                    repo_path=str(repo), prompt='check', run_kind='verify', require_managed_lock=True))
        self.assertFalse((repo / 'local/locks').exists())

        # End-to-end detached Verify for BOTH agy and opencode (without AI_BRIDGE_ALLOW_UNSANDBOXED_WRITE).
        for engine, bin_var, bin_path in (
                ('agy', 'AI_BRIDGE_AGY_BIN', str(agy_bin)),
                ('opencode', 'AI_BRIDGE_OPENCODE_BIN', str(oc_bin))):
            exited = threading.Event()

            def wait_only(proc, jid, ev=exited):
                proc.wait()
                ev.set()

            with self.subTest(engine=engine), contextlib.ExitStack() as stack:
                stack.enter_context(mock.patch.dict(os.environ, {bin_var: bin_path}))
                stack.enter_context(mock.patch.object(jobs, '_HOST_CHILD_UMASK', 0o027))
                if not pc.IS_WINDOWS and not jobs.identity(os.getpid()):
                    stack.enter_context(mock.patch.object(jobs, 'identity', return_value='fixture'))
                stack.enter_context(mock.patch.object(jobs, '_reap_host', side_effect=wait_only))
                row = server.execute(engine + '_land_full_access', dict(
                    repo_path=str(repo), prompt='verify host', run_kind='verify', require_managed_lock=True))
                jid = row['job_id']
                waited = wait.wait(wait.parse_args(['--job-id', jid, '--timeout-sec', '30']))
                self.assertTrue(exited.wait(10))
                final = jobs.status(jid, engine=engine)
                self.assertEqual(waited['statuses'][jid], 'done', final)
                self.assertTrue(final['ok'], final)
                self.assertTrue(final['receipt_valid'], final)
                self.assertEqual(final['receipt']['landing_status'], 'landed')
                self.assertEqual(final['receipt']['run_kind'], 'verify')
                self.assertFalse(final.get('verify_mutation_detected'))
                self.assertEqual(final['landing_lock_state'], 'released')
                self.assertFalse(list((repo / 'local/locks').iterdir()))
                seen = repo / ('seen_' + engine)
                self.assertTrue(seen.exists())
                if not pc.IS_WINDOWS:
                    self.assertEqual(seen.stat().st_mode & 0o777, 0o640)
                seen.unlink()
                ws = jobs.workspace_status(dict(repo_path=str(repo)))
                self.assertEqual(ws['state'], 'idle', ws)

        # Verify approved candidate landing dispatch works for agy and opencode without AI_BRIDGE_ALLOW_UNSANDBOXED_WRITE.
        for engine, bin_var, bin_path in (
                ('agy', 'AI_BRIDGE_AGY_BIN', str(agy_bin)),
                ('opencode', 'AI_BRIDGE_OPENCODE_BIN', str(oc_bin))):
            rec = worktree.create(str(repo), allowed_paths=['tracked.txt'])
            wt = Path(rec['worktree_path'])
            (wt / 'tracked.txt').write_text('updated by ' + engine + '\n', encoding='utf-8')
            digest = worktree.stats(rec)['candidate_digest']
            with self.subTest(landing_engine=engine), mock.patch.dict(os.environ, {bin_var: bin_path}), \
                    mock.patch.object(jobs, '_launch_worker') as launch:
                approved = server.execute('candidate_approve', dict(
                    repo_path=str(repo), worktree_path=rec['worktree_path'],
                    expected_digest=digest, note='GO: low-risk fixture'))
                self.assertTrue(approved['approved'])
                started = server.execute(engine + '_land_full_access', dict(
                    repo_path=str(repo), prompt='land candidate', run_kind='landing',
                    require_managed_lock=True, candidate_worktrees=[rec['worktree_path']],
                    expected_digests=[digest]))
                self.assertTrue(started['ok'], started)
                self.assertEqual(started['engine'], engine)
                launch.assert_called_once()
            worktree.cleanup(str(repo), rec['worktree_path'], rec['branch_name'])

    def test_preflight_policy_linked_main_and_malformed(self):
        repo, git = self.repo()
        linked = self.root / 'linked'
        git('worktree', 'add', '-b', 'other', str(linked))
        args = dict(repo_path=str(linked), prompt='check', run_kind='verify', require_managed_lock=True)
        with mock.patch.object(jobs, '_launch_worker') as launch:
            def start(**fields):
                return jobs.start_land('codex', dict(args, **fields), server.VERIFY_CONTRACT)
            start()
            _, data, payload, _ = launch.call_args.args
            self.assertEqual(data['landing_lock_main_root'], str(repo))
            self.assertEqual(data['landing_lock_name'], jobs._landing_name('other'))
            stripped = runner._strip_contract_spans(payload['prompt'], contracts=runner._bridge_contracts(payload['prompt']))
            self.assertNotIn('Bridge-managed', stripped)
            self.assertFalse((repo / 'local').exists())
            (repo / '.gitignore').write_text('')
            with self.assertRaisesRegex(runner.BridgeError, 'local_not_ignored'):
                start()
            self.assertFalse(start(require_managed_lock=False)['landing_lock_managed'])
            self.assertIn('(local_not_ignored)', launch.call_args.args[2]['prompt'].splitlines()[0])
            lock = repo / 'local/locks' / jobs._landing_name('other')
            lock.parent.mkdir(parents=True)
            lock.touch()
            status = jobs.workspace_status(args)
            self.assertEqual((status['state'], status['landing_lock_kind'], status['landing_lock_owner_state']),
                             ('unknown', 'file', 'malformed'))
            self.assertIn('malformed_landing_lock', status['reasons'])
            with self.assertRaisesRegex(runner.BridgeError, 'kind=file, owner_valid=False'):
                start(require_managed_lock=False)
            lock.rename(repo / 'local/tracked')
            git('add', '-f', 'local/tracked')
            with self.assertRaisesRegex(runner.BridgeError, 'tracked local'):
                start(require_managed_lock=False)
            worktree.git(linked, 'checkout', '--detach')
            with self.assertRaisesRegex(runner.BridgeError, 'tracked local'):
                start(require_managed_lock=False)
            self.assertEqual(launch.call_count, 2)

    def test_detached_linked_verify_without_tracked_local(self):
        repo, git = self.repo()
        linked = self.root / 'linked'
        git('worktree', 'add', '--detach', str(linked))
        args = dict(repo_path=str(linked), prompt='check', run_kind='verify')
        with mock.patch.object(jobs, '_launch_worker') as launch:
            with self.assertRaisesRegex(runner.BridgeError, 'detached_head'):
                jobs.start_land('codex', dict(args, require_managed_lock=True), server.VERIFY_CONTRACT)
            jobs.start_land('codex', args, server.VERIFY_CONTRACT)
            self.assertIsNone(launch.call_args.args[1]['expected_branch'])
            self.assertIn('(detached_head)', launch.call_args.args[2]['prompt'].splitlines()[0])
            launch.assert_called_once()
            self.assertFalse((repo / 'local').exists())

    def test_managed_verify_pre_spawn_failures_release_lock(self):
        repo, _ = self.repo()
        args = dict(repo_path=str(repo), prompt='check', run_kind='verify', require_managed_lock=True)
        run_engine = runner.run_engine

        def fail_launch(*args, **kwargs):
            if case == 'popen':
                with mock.patch.object(subprocess, 'Popen', side_effect=OSError('fixture')):
                    return run_engine(*args, **kwargs)
            if case == 'pid_publication':
                kwargs['on_spawn'](12345)
            raise runner.BridgeError('spawn failed')

        for case in ('missing', 'bridge_error', 'popen', 'pid_publication'):
            with self.subTest(case=case), mock.patch.object(jobs, '_launch_worker') as launch:
                jobs.start_land('codex', args, '')
                jid, data, payload, _ = launch.call_args.args
                jobs.atomic(jobs.job_path(jid), dict(data, worker_pid=12345, worker_identity='fixture'))
                binary = str(self.root / 'missing') if case == 'missing' else sys.executable
                with mock.patch.dict(os.environ, AI_BRIDGE_CODEX_BIN=binary), \
                        mock.patch.object(jobs, '_set_launch_pending', wraps=jobs._set_launch_pending) as gate, \
                        mock.patch.object(jobs, '_publish_cli_pid', side_effect=runner.BridgeError('PID error')), \
                        mock.patch.object(runner, 'run_engine', side_effect=fail_launch):
                    jobs.land_worker(jid, payload, threading.Event())
                row = jobs.status(jid)
                lock = repo / 'local/locks' / data['landing_lock_name']
                if case == 'pid_publication':
                    self.assertEqual((row['status'], row['landing_lock_state']), ('unsettled', 'held'))
                    self.assertTrue(jobs.load(jid)['launch_pending'])
                    self.assertTrue(lock.exists())
                    continue
                self.assertEqual((row['status'], row['landing_lock_state']), ('failed', 'released'))
                self.assertEqual(gate.call_count, 0 if case == 'missing' else 1)
                self.assertFalse(lock.exists())

    @unittest.skipIf(pc.IS_WINDOWS, 'POSIX nice helper')
    def test_managed_verify_nice_helper_launch_failure(self):
        script = self.root / 'engine'
        script.write_text(f'#!{self.root}/missing-interpreter\n')
        script.chmod(0o700)
        os.environ.update(AI_BRIDGE_NICE='1', AI_BRIDGE_CODEX_BIN=str(script))
        # Sandboxes may deny nice even for a positive adjustment. Exercise the real exec handshake.
        helper = 'import os\nos.nice = lambda adjustment: 0\n' + pc._NICE_EXEC
        for timeout in (False, True):
            with self.subTest(timeout=timeout), mock.patch.object(jobs, '_launch_worker') as launch:
                repo, _ = self.repo('timeout' if timeout else 'exec-error')
                args = dict(repo_path=str(repo), prompt='check', run_kind='verify', require_managed_lock=True)
                jobs.start_land('codex', args, '')
                jid, data, payload, _ = launch.call_args.args
                jobs.atomic(jobs.job_path(jid), dict(data, worker_pid=12345, worker_identity='fixture'))
                with mock.patch.object(pc, '_NICE_EXEC', helper), \
                        mock.patch.object(pc, '_spawn_nice_posix', wraps=pc._spawn_nice_posix) as spawn, \
                        contextlib.ExitStack() as stack:
                    if timeout:
                        # Let the helper report readiness, then time out before seeing exec status.
                        poller = mock.Mock(wraps=pc.select.poll())
                        poller.poll.side_effect = [mock.DEFAULT, []]
                        select = stack.enter_context(mock.patch.object(pc, 'select', POLLIN=pc.select.POLLIN))
                        select.poll.return_value = poller
                    jobs.land_worker(jid, payload, threading.Event())
                spawn.assert_called_once()
                row = jobs.status(jid)
                expected = ('unsettled', 'held') if timeout else ('failed', 'released')
                self.assertEqual((row['status'], row['landing_lock_state']), expected)
                self.assertIs(jobs.load(jid)['launch_pending'], timeout)
                lock = repo / 'local/locks' / data['landing_lock_name']
                if timeout:
                    self.assertEqual(poller.poll.call_count, 2)
                    self.assertTrue(lock.is_dir())
                else:
                    self.assertFalse(lock.exists())

    def managed_receipt(self, repo):
        name, secret = jobs._landing_name('main'), 'a' * 64
        temp = '.owner-' + secret[:16]
        raw = f'owner_token={secret}\nmanaged_by=ai-bridge-mcp\njob_id={self.jid}\n'.encode()
        identity = pc.acquire_landing_lock(repo, name, raw, temp)
        return self.receipt(repo_path=str(repo), worktree_path=str(repo), git_common_dir=str(jobs._git_common_dir(repo)),
                            landing_lock_token=secret, landing_lock_state='held', landing_lock_managed=True,
                            landing_lock_name=name, landing_lock_identity=identity, landing_lock_origin='held',
                            landing_lock_main_root=str(repo), landing_lock_temp=temp)

    def confirmed_landing(self, *, errors=(), **fields):
        repo, git = self.repo()
        self.managed_receipt(repo)
        head = git('rev-parse', 'HEAD')
        pending = [e['worktree_path'] for e in errors] + [str(repo / 'candidate')]
        candidates = [dict(worktree_path=p) for p in pending]
        return jobs.update(self.jid, mode='land', run_kind='landing', auto_cleanup_merged=True,
                           landing_confirmed=True, phase='landing_confirmed', confirmed_head_sha=head,
                           confirmed_branch='main', candidates=candidates, confirmed_candidates=candidates,
                           confirmed_log_path=str(self.root / 'audit'),
                           confirmed_receipt=dict(new_base_sha=head, landing_status='landed', merged_tracks='T4',
                                                  acceptance_verdict='pass'),
                           cleanup_progress=dict(cleaned=[], pending=pending, errors=list(errors)), **fields)

    def reconcile_dead(self):
        with mock.patch.object(jobs, 'worker_state', return_value='dead'), \
                mock.patch.object(jobs, 'worker_group_state', return_value='dead'), \
                mock.patch.object(jobs, 'cli_group_state', return_value='dead'):
            return jobs.reconcile(self.jid)

    def provisional_landing(self):
        checkpoint = self.confirmed_landing()
        result = dict(ok=True, head_sha=checkpoint['confirmed_head_sha'], receipt=checkpoint['confirmed_receipt'],
                      log_path=checkpoint['confirmed_log_path'], receipt_valid=True, **jobs._cleanup_result('pending'))
        path = jobs.job_path(self.jid).with_suffix('.result.json')
        with mock.patch.object(jobs, 'cli_group_state', return_value='owned'):
            jobs._finish(self.jid, result, 'done', threading.Event())
        return path

    def test_auto_cleanup_replaces_provisional_unsettled_result(self):
        path = self.provisional_landing()
        provisional = worktree.read_state_json(path)
        self.assertEqual((provisional['ok'], provisional['terminal_status'], provisional['cleanup_status']),
                         (False, 'unsettled', 'prohibited'))
        data = self.reconcile_dead()
        final = worktree.read_state_json(path)
        self.assertEqual((data['status'], data['ok'], data['landing_lock_state']), ('done', True, 'release_pending'))
        self.assertTrue(data['landing_lock_release_pending'])
        self.assertEqual((final['ok'], final['terminal_status'], final['cleanup_status']), (True, 'done', 'pending'))
        self.assertTrue(jobs._receipt_pair_valid(data, final))

    def test_auto_cleanup_preserves_contradictory_unsettled_result(self):
        path = self.provisional_landing()
        provisional = worktree.read_state_json(path)
        provisional['receipt']['merged_tracks'] = 'other'
        jobs.atomic(path, provisional)
        original = path.read_bytes()
        data = self.reconcile_dead()
        self.assertEqual(path.read_bytes(), original)
        self.assertEqual((data['status'], data['ok'], data['cleanup_status']), ('failed', False, 'prohibited'))
        self.assertTrue(data['landing_lock_tampered'])
        self.assertFalse(data['landing_lock_release_pending'])

    def test_auto_cleanup_retries_after_replacement_receipt_published(self):
        path = self.provisional_landing()
        atomic = jobs.atomic

        def interrupt(target, value):
            atomic(target, value)
            if target == path:
                raise InterruptedError

        with mock.patch.object(jobs, 'atomic', side_effect=interrupt), self.assertRaises(InterruptedError):
            self.reconcile_dead()
        stale = jobs.load(self.jid)
        self.assertEqual((stale['status'], stale['cleanup_status']), ('unsettled', 'prohibited'))
        published = worktree.read_state_json(path)
        self.assertEqual(published['terminal_status'], 'done')
        data = self.reconcile_dead()
        self.assertEqual((data['status'], data['ok'], data['landing_lock_state']), ('done', True, 'release_pending'))
        self.assertFalse(data.get('landing_lock_tampered'))
        self.assertTrue(jobs._receipt_pair_valid(data, published))

    def test_confirmed_landing_preserves_result_tamper(self):
        self.confirmed_landing()
        path = jobs.job_path(self.jid).with_suffix('.result.json')
        jobs.atomic(path, dict(ok=False, terminal_status='unsettled', unsettled=True,
                               landing_lock_tampered=True, **jobs._cleanup_result('prohibited')))
        original = path.read_bytes()
        data = self.reconcile_dead()
        self.assertEqual((data['status'], data['ok'], data['cleanup_status']), ('failed', False, 'prohibited'))
        self.assertTrue(data['landing_lock_tampered'])
        self.assertFalse(data['landing_lock_release_pending'])
        self.assertEqual(jobs._drain_landing_lock_release(self.jid)['landing_lock_state'], 'held')
        self.assertEqual(path.read_bytes(), original)

    def test_auto_cleanup_checks_published_done_result_against_checkpoint(self):
        checkpoint = self.confirmed_landing()
        path = jobs.job_path(self.jid).with_suffix('.result.json')
        for status in ('pending', 'complete'):
            with self.subTest(status=status):
                jobs.atomic(jobs.job_path(self.jid), checkpoint)
                jobs.atomic(path, dict(ok=True, terminal_status='done', head_sha=checkpoint['confirmed_head_sha'],
                                       receipt=checkpoint['confirmed_receipt'], receipt_valid=True,
                                       log_path=checkpoint['confirmed_log_path'],
                                       summary='published by supervisor', **jobs._cleanup_result(status)))
                original = path.read_bytes()
                data = self.reconcile_dead()
                self.assertEqual(path.read_bytes(), original)
                if status == 'pending':
                    self.assertEqual((data['status'], data['cleanup_status']), ('done', 'pending'))
                    self.assertTrue(data['landing_lock_release_pending'])
                else:
                    self.assertEqual((data['status'], data['cleanup_status']), ('failed', 'prohibited'))
                    self.assertTrue(data['landing_lock_tampered'])
                    self.assertFalse(data['landing_lock_release_pending'])

    def test_confirmed_landing_recovery_only_marks_untouched_candidates_interrupted(self):
        dirty = dict(worktree_path=str(self.root / 'dirty'), reason='candidate_dirty')
        checkpoint = self.confirmed_landing(errors=[dirty])
        untouched = checkpoint['cleanup_progress']['pending'][1]
        row = jobs.view(self.reconcile_dead())
        self.assertEqual(row['auto_cleanup_errors'], [
            dirty, dict(worktree_path=untouched, reason='supervisor_interrupted_during_cleanup')])

    def test_confirmed_landing_crash_with_tamper_retains_lock(self):
        data = self.confirmed_landing(landing_lock_tampered=True)
        repo = Path(data['repo_path'])
        with mock.patch.object(jobs, 'worker_state', return_value='dead'), \
                mock.patch.object(jobs, 'worker_group_state', return_value='dead'), \
                mock.patch.object(jobs, 'cli_group_state', return_value='dead'), \
                mock.patch.object(jobs, '_release_reservations', side_effect=AssertionError):
            row = jobs.view(jobs.reconcile(self.jid))
            self.assertFalse(row['ok'] or row['landing_lock_release_pending'])
            self.assertEqual((row['status'], row['cleanup_status']), ('failed', 'prohibited'))
            self.assertTrue(row['landing_lock_tampered'])
            self.assertEqual(jobs._drain_landing_lock_release(self.jid)['landing_lock_state'], 'held')
        self.assertTrue((repo / 'local/locks' / data['landing_lock_name']).is_dir())

    def test_workspace_liveness_and_successor_reaping(self):
        repo, _ = self.repo()
        data = self.managed_receipt(repo)
        lock = repo / 'local/locks' / data['landing_lock_name']
        args = dict(repo_path=str(repo), run_kind='verify', prompt='check')
        with mock.patch.object(jobs, 'worker_state', return_value='alive') as leader, \
                mock.patch.object(jobs, 'worker_group_state', return_value='dead'), \
                mock.patch.object(jobs, 'cli_group_state', return_value='dead'), \
                mock.patch.object(jobs, '_launch_worker') as launch:
            row = jobs.workspace_status(args)
            self.assertEqual((row['landing_lock_job_id'], row['landing_lock_engine'], row['landing_lock_liveness']),
                             (self.jid, 'codex', 'alive'))
            jobs.update(self.jid, execution_scope=None)
            leader.reset_mock()
            self.assertEqual(jobs.workspace_status(args)['landing_lock_liveness'], 'unknown')
            with self.assertRaisesRegex(runner.BridgeError, self.jid):
                jobs.start_land('codex', args, '')
            leader.assert_not_called()
            jobs.update(self.jid, execution_scope=self.scope)
            leader.return_value = 'dead'
            self.assertEqual(jobs.workspace_status(args)['landing_lock_liveness'], 'dead_reapable')
            self.assertTrue(lock.exists())
            jobs.start_land('codex', args, '')
            launch.assert_called_once()
            self.assertFalse(lock.exists())
            self.assertEqual(jobs.load(self.jid)['landing_lock_state'], 'released')

    def test_result_first_tamper_blocks_every_release_path(self):
        repo, _ = self.repo()
        data = self.managed_receipt(repo)
        job = jobs.job_path(self.jid)
        result = job.with_suffix('.result.json')
        args = dict(repo_path=str(repo), run_kind='verify', prompt='check')
        pending = dict(data, status='failed', landing_lock_state='release_pending', landing_lock_release_pending=True)
        with mock.patch.object(pc, 'release_landing_lock', side_effect=AssertionError), \
                mock.patch.object(jobs, 'worker_state', return_value='dead'), \
                mock.patch.object(jobs, 'worker_group_state', return_value='dead'), \
                mock.patch.object(jobs, 'cli_group_state', return_value='dead'):
            jobs.atomic(result, dict(ok=False, landing_lock_tampered=True))
            jobs.atomic(job, dict(data, status='failed'))
            row = jobs.workspace_status(args)
            self.assertEqual(row['landing_lock_liveness'], 'tampered')
            self.assertEqual(row['landing_lock_owner_state'], 'tampered')
            self.assertNotIn('cancel', row['recovery_hint'])
            self.assertNotIn('landing_lock_tampered', jobs.load(self.jid))
            for caller in ('supervisor', 'reaper', 'cancel', 'successor'):
                jobs.atomic(job, pending)
                if caller == 'supervisor':
                    jobs._drain_landing_lock_release(self.jid, from_supervisor=True)
                elif caller == 'reaper':
                    jobs._reap_host(mock.Mock(), self.jid)
                elif caller == 'cancel':
                    jobs.cancel(self.jid)
                else:
                    with self.assertRaisesRegex(runner.BridgeError, self.jid):
                        jobs.start_land('codex', args, '')
                row = jobs.load(self.jid)
                self.assertTrue(row['landing_lock_tampered'])
                self.assertFalse(row['landing_lock_release_pending'])
                self.assertEqual(row['landing_lock_state'], 'held')
            for invalid in (b'{', b'{"ok":false,"landing_lock_tampered":true,"landing_lock_tampered":false}'):
                jobs.atomic(job, pending)
                result.write_bytes(invalid)
                self.assertTrue(jobs._drain_landing_lock_release(self.jid)['landing_lock_tampered'])

    def test_contradictory_terminal_result_retains_lock(self):
        repo, _ = self.repo()
        data = self.managed_receipt(repo)
        jobs.update(self.jid, status='failed', landing_lock_state='release_pending', landing_lock_release_pending=True)
        jobs.atomic(jobs.job_path(self.jid).with_suffix('.result.json'), dict(ok=True, terminal_status='done'))
        with mock.patch.object(jobs, 'cli_group_state', return_value='dead'), \
                mock.patch.object(pc, 'release_landing_lock') as release:
            row = jobs._drain_landing_lock_release(self.jid, from_supervisor=True)
            release.assert_not_called()
        self.assertTrue(row['landing_lock_tampered'])
        self.assertEqual(row['landing_lock_state'], 'held')
        self.assertTrue((repo / 'local/locks' / data['landing_lock_name']).is_dir())

    def test_replaced_lock_reports_persisted_tamper(self):
        repo, _ = self.repo()
        data = self.managed_receipt(repo)
        lock = repo / 'local/locks' / data['landing_lock_name']
        owner = (lock / 'owner').read_bytes()
        lock.rename(lock.with_name('previous'))
        pc.acquire_landing_lock(repo, lock.name, owner, data['landing_lock_temp'])
        args = dict(repo_path=str(repo))
        self.assertEqual(jobs.workspace_status(args)['landing_lock_owner_state'], 'uncorrelated_bridge_claim')
        jobs.update(self.jid, status='failed', landing_lock_tampered=True)
        row = jobs.workspace_status(args)
        self.assertEqual((row['landing_lock_owner_state'], row['landing_lock_liveness']), ('tampered', 'tampered'))
        self.assertNotIn('cancel', row['recovery_hint'])

    def test_scope_guards_precede_probes_and_cancellation(self):
        foreign = dict(self.scope, machine_scope='f' * 64)
        with mock.patch.object(jobs, 'worker_state', side_effect=AssertionError), \
                mock.patch.object(jobs, 'cli_group_state', side_effect=AssertionError), \
                mock.patch.object(jobs, 'worker_group_state', side_effect=AssertionError), \
                mock.patch.object(jobs, '_graceful_cancel', side_effect=AssertionError), \
                mock.patch.object(jobs, '_hard_cancel', side_effect=AssertionError), \
                mock.patch.object(pc, 'release_landing_lock', side_effect=AssertionError):
            for mode, managed, scope in [('land', True, foreign), ('verify', False, None),
                                         ('verify', False, foreign), ('task', False, foreign)]:
                row = self.receipt(mode=mode, landing_lock_managed=managed, execution_scope=scope)
                self.assertEqual(jobs.reconcile(self.jid), row)
                for graceful in (True, False):
                    with self.assertRaisesRegex(runner.BridgeError, 'execution scope'):
                        jobs.cancel(self.jid, graceful=graceful)
                self.assertEqual(jobs.load(self.jid), row)
                self.assertFalse((runner.STATE / 'progress').exists())
            pending = self.receipt(status='failed', landing_lock_managed=True, landing_lock_state='release_pending',
                                   landing_lock_release_pending=True, execution_scope=foreign)
            self.assertEqual(jobs._drain_landing_lock_release(self.jid), pending)
            with self.assertRaisesRegex(runner.BridgeError, 'execution scope'):
                jobs.cancel(self.jid)
        legacy = self.receipt(mode='task')
        legacy.pop('execution_scope')
        jobs.atomic(jobs.job_path(self.jid), legacy)
        with mock.patch.object(jobs, 'worker_state', return_value='alive') as probe:
            jobs.reconcile(self.jid)
            probe.assert_called_once()

    def test_rebooted_scope_preserves_uncertain_handoffs(self):
        current = dict(platform='linux', machine_scope='1' * 64, pid_ns='2' * 64, boot_scope='3' * 64)
        previous = dict(current, boot_scope='4' * 64)
        with mock.patch.object(state_inspect, 'local_execution_scope', return_value=current), \
                mock.patch.object(jobs, 'worker_state', return_value='dead') as probe, \
                mock.patch.object(jobs, 'worker_group_state', return_value='dead'), \
                mock.patch.object(jobs, 'cli_group_state', return_value='dead'):
            for marker in (dict(launch_pending=True), dict(landing_lock_tampered=True),
                           dict(unsettled_reason='spawning_handoff_interrupted')):
                data = self.receipt(execution_scope=previous, landing_lock_managed=True, **marker)
                self.assertEqual(jobs.reconcile(self.jid), data)
            probe.assert_not_called()
            self.receipt(execution_scope=previous)
            self.assertEqual(jobs.reconcile(self.jid)['status'], 'failed')
            probe.assert_called_once()

    def test_held_crash_exclusion_and_authorized_recovery(self):
        repo, git = self.repo()
        linked = self.root / 'linked'
        git('worktree', 'add', '-b', 'other', str(linked))
        token, name = 'a' * 64, jobs._landing_name('main')
        temp = '.owner-' + token[:16]
        raw = f'owner_token={token}\nmanaged_by=ai-bridge-mcp\njob_id={self.jid}\n'.encode()
        lock_id = pc.acquire_landing_lock(repo, name, raw, temp)
        lock = repo / 'local/locks' / name
        def state(root=repo):
            return jobs.workspace_status(dict(repo_path=str(root)))
        self.assertEqual(state()['landing_lock_owner_state'], 'uncorrelated_bridge_claim')
        self.receipt(repo_path=str(repo), worktree_path=str(repo), git_common_dir=str(jobs._git_common_dir(repo)),
                     landing_lock_token=token, landing_lock_state='held', landing_lock_managed=True,
                     landing_lock_name=name, landing_lock_identity=lock_id, landing_lock_origin='held',
                     landing_lock_main_root=str(repo), landing_lock_temp=temp)
        self.assertEqual(state()['landing_lock_owner_state'], 'active_bridge_job')
        with mock.patch.object(jobs, 'worker_state', return_value='dead'), \
                mock.patch.object(jobs, 'worker_group_state', return_value='dead'), \
                mock.patch.object(jobs, 'cli_group_state', return_value='dead'):
            row = jobs.status(self.jid, 10)
            self.assertIn('codex_cancel', row['recovery_hint'])
            self.assertNotIn(token, json.dumps(row))
            self.assertEqual(state()['landing_lock_owner_state'], 'pending_release')
            sibling = state(linked)
            self.assertEqual(sibling['state'], 'busy')
            self.assertIn('pending_host_recovery', sibling['reasons'])
            with self.assertRaisesRegex(runner.BridgeError, 'pending host recovery'):
                jobs.start('codex', dict(repo_path=str(linked), prompt='resume', resume_worktree=str(linked),
                                         expected_digest='sha256:' + 'a' * 64), '')
            self.assertEqual(jobs.running_count(), 0)
            self.assertEqual((lock / 'owner').read_bytes(), raw)
            with mock.patch.object(jobs, 'worker_group_state', return_value='unknown'):
                self.assertTrue(jobs.cancel(self.jid)['landing_lock_release_pending'])
            self.assertEqual(jobs.cancel(self.jid)['landing_lock_state'], 'released')
            self.assertFalse(lock.exists())

    def test_status_waits_for_release_and_filters_merged_result(self):
        data = self.receipt(status='done', landing_lock_state='release_pending', landing_lock_release_pending=True,
                            landing_lock_managed=True)
        private = dict(landing_lock_token='private', landing_lock_main_root='private', landing_lock_temp='private',
                       landing_lock_identity=[1, 2], landing_lock_origin='held')
        jobs.atomic(jobs.job_path(self.jid).with_suffix('.result.json'), dict(private, ok=True, terminal_status='done'))

        def finish(delay):
            jobs.atomic(jobs.job_path(self.jid), dict(data, landing_lock_release_pending=False,
                                                      landing_lock_state='released'))

        with mock.patch.object(jobs, 'worker_state', return_value='alive'), \
                mock.patch.object(time, 'sleep', side_effect=finish), mock.patch.object(pc, 'release_landing_lock') as release:
            view = jobs.status(self.jid, wait_sec=2)
            release.assert_not_called()
        self.assertEqual(view['landing_lock_state'], 'released')
        self.assertTrue(private.keys().isdisjoint(view))

    def test_handoff_crash_and_sticky_uncertainty(self):
        for stage in ('reserving', 'spawning'):
            self.receipt(mode='land', run_kind='landing', launch_stage=stage, worker_pid=None,
                         launcher_pid=12345, launcher_identity='fixture')
            with mock.patch.object(jobs, 'worker_state', return_value='alive'):
                self.assertEqual(jobs.reconcile(self.jid)['status'], 'running')
            with mock.patch.object(jobs, 'worker_state', return_value='dead'):
                data = jobs.reconcile(self.jid, _rollback=False)
                if stage == 'reserving':
                    self.assertEqual(data['status'], 'failed')
                    self.assertTrue(data['approval_release_pending'])
                else:
                    self.assertEqual(data['unsettled_reason'], 'spawning_handoff_interrupted')
                    self.assertEqual(jobs.reconcile(self.jid)['status'], 'unsettled')
                    self.assertEqual(jobs.cancel(self.jid)['status'], 'unsettled')

    def test_publication_precedes_indexes_and_reaper_settles_acquiring_crash(self):
        data = dict(job_id=self.jid, engine='codex', mode='land', status='running', recent_events=[],
                    execution_scope=self.scope,
                    repo_path=str(self.root), worktree_path=str(self.root), branch_name='main')
        events = []

        def reserve(*args, **kwargs):
            events.append(jobs.load(self.jid)['launch_stage'])

        def spawn(*args, **kwargs):
            events.append(jobs.load(self.jid)['launch_stage'])
            return mock.Mock(pid=12345)

        def index(jid):
            events.append(jobs.load(jid)['launch_stage'])
            raise OSError

        with mock.patch.object(jobs, 'identity', return_value='test'), \
                mock.patch.object(jobs, '_transition_approvals', side_effect=reserve), \
                mock.patch.object(jobs, 'worker_env', return_value={}), \
                mock.patch.object(subprocess, 'Popen', side_effect=spawn), \
                mock.patch.object(jobs, 'record_recent', side_effect=index), \
                mock.patch.object(threading.Thread, 'start', side_effect=lambda: events.append('reaper')), \
                mock.patch.object(jobs, '_release_reservations', side_effect=AssertionError):
            with self.assertRaisesRegex(runner.BridgeError, self.jid):
                jobs._launch_worker(self.jid, data, {}, 'codex', snapshots=[])
        self.assertEqual(events, ['reserving', 'spawning', 'reaper', 'spawned'])
        name, token = jobs._landing_name('main'), 'b' * 64
        temp = '.owner-' + token[:16]
        pc.acquire_landing_lock(self.root, name, f'owner_token={token}\n'.encode(), temp)
        jobs.update(self.jid, landing_lock_state='acquiring', landing_lock_origin='acquiring',
                    landing_lock_managed=True, landing_lock_main_root=str(self.root), landing_lock_name=name,
                    landing_lock_token=token, landing_lock_temp=temp, landing_lock_identity=None)
        with mock.patch.object(jobs, 'worker_state', return_value='dead'), \
                mock.patch.object(jobs, 'worker_group_state', return_value='dead'), \
                mock.patch.object(jobs, 'cli_group_state', side_effect=['owned', 'dead', 'dead']), \
                mock.patch.object(jobs, '_release_reservations', return_value=True) as release:
            jobs._reap_host(mock.Mock(), self.jid)
            release.assert_called_once()
        final = jobs.load(self.jid)
        self.assertEqual((final['status'], final['landing_lock_state']), ('failed', 'released'))
        self.assertTrue(final['landing_lock_owner_unlinked'])
        self.assertIsNotNone(final['landing_lock_identity'])

    def test_verify_drift_and_tamper_precedence(self):
        for case in ('drift', 'done', 'cancelled', 'unsettled'):
            repo, git = self.repo(case)
            with mock.patch.object(jobs, '_launch_worker') as launch:
                jobs.start_land('codex', dict(repo_path=str(repo), prompt='check', run_kind='verify'), '')
            jid, data, payload, _ = launch.call_args.args
            jobs.atomic(jobs.job_path(jid), dict(data, worker_pid=12345, worker_identity='fixture'))
            if case == 'drift':
                git('checkout', '-b', 'drift')
            stop = threading.Event()

            def tamper(*args, **kw):
                self.assertEqual(jobs.load(jid)['landing_lock_state'], 'held')
                (repo / 'local/locks' / data['landing_lock_name'] / 'extra').touch()
                if case in ('cancelled', 'unsettled'):
                    jobs.update(jid, cancel_requested=True)
                    stop.set()
                return dict(ok=True, answer='verified')

            with mock.patch.object(jobs, 'worker_state', return_value='alive'), \
                    mock.patch.object(jobs, 'cli_group_state', return_value='owned' if case == 'unsettled' else 'dead'), \
                    mock.patch.object(runner, 'run_engine', side_effect=tamper) as engine:
                jobs.land_worker(jid, payload, stop)
                row = jobs.view(jobs.load(jid))
            if case == 'drift':
                engine.assert_not_called()
                self.assertEqual((row['status'], row['landing_lock_state']), ('failed', 'released'))
                continue
            self.assertEqual(row['status'], 'failed' if case == 'done' else case)
            self.assertEqual(row['landing_lock_state'], 'held')
            self.assertFalse(row['landing_lock_release_pending'])
            for item in (row, jobs.load(jid), json.loads(Path(row['log_path']).read_bytes()),
                         json.loads(jobs.job_path(jid).with_suffix('.result.json').read_bytes())):
                self.assertTrue(item['landing_lock_tampered'])
                self.assertFalse(item['ok'])
            self.assertNotIn(data['landing_lock_token'], json.dumps(row))
            if case == 'unsettled':
                with mock.patch.object(jobs, 'worker_state', return_value='dead'), \
                        mock.patch.object(jobs, 'worker_group_state', return_value='dead'), \
                        mock.patch.object(jobs, 'cli_group_state', return_value='dead'):
                    settled = jobs.status(jid)
                self.assertEqual(settled['status'], 'cancelled')
                self.assertTrue(settled['landing_lock_tampered'])
                self.assertFalse(settled['landing_lock_release_pending'])


class AutoCleanupTests(_Fixture):
    def test_land_schema_and_verify_rejection(self):
        args = dict(prompt='verify', repo_path=str(self.root), run_kind='verify', auto_cleanup_merged=True)
        for spec in server.TOOLS:
            self.assertNotIn('exclude_job_id', spec['inputSchema']['properties'])
            if spec['name'].endswith('_land_full_access'):
                option = spec['inputSchema']['properties']['auto_cleanup_merged']
                self.assertEqual(option['type'], 'boolean')
                self.assertIs(option['default'], False)
                with self.assertRaisesRegex(runner.BridgeError, 'verify forbids auto_cleanup_merged'):
                    server.validate(spec, args)
                server.validate(spec, dict(args, auto_cleanup_merged=False))
        with self.assertRaisesRegex(runner.BridgeError, 'verify forbids auto_cleanup_merged'):
            jobs.start_land('codex', args, '')

    def prepare(self, *kinds, auto=True, name='repo'):
        self.target, self.git = self.repo(name)
        self.kinds = kinds
        self.paths = []
        digests = []
        # Freeze only pre-launch snapshots. All post-Host Git and content checks run live.
        snapshots = {}
        self.before_host = mock.patch.object(jobs, '_candidate_snapshot', side_effect=lambda path, _: snapshots[path])
        self.before_host.start()
        self.addCleanup(self.before_host.stop)
        for index, kind in enumerate(kinds):
            record = worktree.create(str(self.target))
            path = record['worktree_path']
            self.paths.append(path)
            (Path(path) / f'file{index}').write_bytes(b'reviewed\n')
            if kind == 'committed':
                self.commit(path)
            snapshots[path] = worktree.candidate_digest(path, ref=record['base_sha'])
            digest = snapshots[path]['candidate_digest']
            if kind == 'snapshot':
                self.snapshot = worktree.prepare_resume(str(self.target), path, digest)['snapshot_ref']
            jobs.approve_candidate(dict(repo_path=str(self.target), worktree_path=path,
                                        expected_digest=digest, note='GO'))
            digests.append(digest)
        args = dict(repo_path=str(self.target), prompt='land', candidate_worktrees=self.paths,
                    expected_digests=digests, require_managed_lock=True)
        if auto:
            args['auto_cleanup_merged'] = True

        def publish(jid, data, payload, engine, *, snapshots):
            with mock.patch.object(jobs, 'identity', return_value='fixture'):
                jobs._reserve_host(data, snapshots)
            jobs.atomic(jobs.job_path(jid), dict(data, worker_pid=12345, worker_identity='fixture'))
            self.jid, self.payload = jid, payload

        with mock.patch.object(jobs, '_launch_worker', side_effect=publish):
            started = jobs.start_land('codex', args, '')
        self.assertIs(started['auto_cleanup_merged'], auto)
        self.cands = started['candidates']

    @staticmethod
    def commit(path):
        worktree.git(path, 'add', '.')
        worktree.git(path, 'commit', '-m', 'candidate')

    def host(self, **fields):
        self.before_host.stop()
        for index, (kind, cand) in enumerate(zip(self.kinds, self.cands)):
            path = cand['worktree_path']
            file = Path(path) / f'file{index}'
            if kind == 'copy':
                (self.target / file.name).write_bytes(file.read_bytes())
                self.commit(str(self.target))
                worktree.git(path, 'add', file.name)
                worktree.git(path, 'reset', '--hard', 'HEAD')
                continue
            if kind == 'mismatch':
                file.write_bytes(b'unreviewed\n')
            if kind != 'committed':
                self.commit(path)
            if kind == 'squash':
                self.git('merge', '--squash', cand['branch_name'])
                self.git('commit', '-m', 'squashed')
            else:
                self.git('merge', '--no-edit', cand['branch_name'])
            if kind == 'dirty':
                file.write_bytes(b'keep me\n')
        receipt = dict(landing_status='landed', acceptance_verdict='pass', block_cause='n/a',
                       remote_side_effects='none', run_kind='landing', new_base_sha=self.git('rev-parse', 'HEAD'),
                       merged_tracks='T4', candidates_restored='n/a', checks='passed', blockers_or_anomalies='none')
        receipt.update(fields)
        return dict(ok=True, answer='\n'.join(f'{k}: {v}' for k, v in receipt.items()))

    def land(self, **fields):
        with mock.patch.object(runner, 'run_engine', side_effect=lambda *a, **kw: self.host(**fields)), \
                mock.patch.object(jobs, 'cli_group_state', return_value='dead'):
            jobs.land_worker(self.jid, self.payload, threading.Event())
        row = jobs.view(jobs.load(self.jid))
        self.assertNotIn('result_unverified', row)
        return row

    def test_managed_cleanup_orders_audit_checkpoint_finish_and_release(self):
        self.prepare('snapshot', 'committed')
        events = []
        acquire, cleanup, finish = pc.acquire_landing_lock, worktree.cleanup, jobs._finish

        def pin(*args, hold, **kwargs):
            identity = acquire(*args, hold=hold, **kwargs)
            hold.callback(events.append, 'close')
            return identity

        def remove(repo, path, name, *, before_remove, **kwargs):
            self.assertTrue(callable(before_remove))
            self.assertEqual(kwargs, dict(merged_only=True, exclude_job_id=self.jid))
            checkpoint = jobs.load(self.jid)
            self.assertTrue(checkpoint['landing_confirmed'])
            self.assertEqual(checkpoint['phase'], 'landing_confirmed')
            self.assertIn('CLEANING', watch.render(read_only=True))
            self.assertEqual(checkpoint['confirmed_candidates'], self.cands)
            self.assertEqual(checkpoint['cleanup_progress']['cleaned'], self.paths[:len(events)])
            self.assertEqual(checkpoint['cleanup_progress']['pending'], self.paths[len(events):])
            log = Path(checkpoint['confirmed_log_path'])
            self.assertIn('full-access-land-', log.name)
            self.assertEqual(json.loads(log.read_text())['head_sha'], checkpoint['confirmed_head_sha'])
            jobs._verify_host_lock(checkpoint)
            events.append('cleanup')
            return cleanup(repo, path, name, before_remove=before_remove, **kwargs)

        def publish(*args):
            events.append('finish')
            return finish(*args)

        with mock.patch.object(pc, 'acquire_landing_lock', side_effect=pin), \
                mock.patch.object(worktree, 'cleanup', side_effect=remove), \
                mock.patch.object(jobs, '_finish', side_effect=publish):
            row = self.land()
        self.assertEqual(events, ['cleanup', 'cleanup', 'finish', 'close'])
        self.assertTrue(row['ok'], row)
        self.assertEqual(row['receipt']['landing_status'], 'landed')
        self.assertEqual(row['landing_lock_state'], 'released')
        self.assertEqual(row['cleanup_status'], 'complete')
        self.assertEqual(row['auto_cleaned_worktrees'], self.paths)
        self.assertEqual((row['auto_cleaned_count'], row['auto_cleanup_errors_count']), (2, 0))
        for cand in self.cands:
            self.assertFalse(Path(cand['worktree_path']).exists())
            self.assertFalse(self.git('branch', '--list', cand['branch_name']))
        self.assertFalse(self.git('for-each-ref', self.snapshot))

    def test_pending_candidates_stay_intact_and_cleanup_continues(self):
        self.prepare('squash', 'copy', 'dirty', 'mismatch', 'failure', 'clean')
        cleanup = worktree.cleanup

        def remove(repo, path, name, **kwargs):
            self.assertIn(path, self.paths[-2:])
            self.assertTrue(kwargs['merged_only'])
            if path == self.paths[-2]:
                raise OSError('private fixture error')
            return cleanup(repo, path, name, **kwargs)

        with mock.patch.object(worktree, 'cleanup', side_effect=remove):
            row = self.land()
        self.assertTrue(row['ok'], row)
        self.assertEqual(row['receipt']['landing_status'], 'landed')
        self.assertEqual(row['cleanup_status'], 'pending')
        self.assertEqual(row['auto_cleaned_worktrees'], self.paths[-1:])
        self.assertEqual(row['auto_cleanup_errors'], [
            dict(worktree_path=p, reason=r) for p, r in zip(self.paths, (
                'candidate_not_merged_ancestor', 'candidate_tip_at_base', 'candidate_dirty',
                'candidate_content_mismatch', 'cleanup_failed'))])
        self.assertTrue(all(Path(p).is_dir() for p in self.paths[:-1]))
        self.assertNotIn('private fixture', json.dumps(row))

    def test_receipt_audit_and_opt_out_guards(self):
        for name, fields in [('verdict', dict(acceptance_verdict='fail')), ('sha', dict(new_base_sha='a' * 40)),
                             ('tracks', dict(merged_tracks='N/A')), ('audit', {}), ('default', {})]:
            with self.subTest(name=name), contextlib.ExitStack() as stack:
                self.prepare('clean', name=name, auto=name != 'default')
                if name == 'audit':
                    stack.enter_context(mock.patch.object(runner, 'metadata', side_effect=OSError('private')))
                remove = stack.enter_context(mock.patch.object(worktree, 'cleanup'))
                row = self.land(**fields)
                remove.assert_not_called()
                self.assertNotIn('landing_confirmed', jobs.load(self.jid))
                self.assertTrue(Path(self.paths[0]).is_dir())
                self.assertEqual(row['cleanup_status'], 'skipped' if name == 'default' else 'prohibited')
                self.assertEqual(row['auto_cleaned_count'], 0)
                if name == 'audit':
                    self.assertFalse(row['ok'] or row['receipt_valid'])
                    self.assertEqual(row['status'], 'failed')

    def test_ignored_candidate_assets_survive_auto_cleanup(self):
        self.prepare('clean')
        keep = Path(self.paths[0]) / 'local' / 'keep.txt'
        keep.parent.mkdir()
        keep.write_bytes(b'protected')
        row = self.land()
        self.assertTrue(row['ok'], row)
        self.assertEqual((row['receipt']['landing_status'], row['cleanup_status']), ('landed', 'pending'))
        self.assertEqual(row['auto_cleanup_errors'], [
            dict(worktree_path=self.paths[0], reason='candidate_has_ignored_files')])
        self.assertEqual(keep.read_bytes(), b'protected')

    def test_auto_cleanup_rechecks_ignored_files_under_leases(self):
        self.prepare('clean')
        keep = Path(self.paths[0]) / 'local' / 'late.txt'
        cleanup = worktree.cleanup

        def remove(*args, before_remove, **kwargs):
            def create_ignored_file():
                keep.parent.mkdir()
                keep.write_bytes(b'protected')
                before_remove()
            return cleanup(*args, before_remove=create_ignored_file, **kwargs)

        with mock.patch.object(worktree, 'cleanup', side_effect=remove):
            row = self.land()
        self.assertTrue(row['ok'], row)
        self.assertEqual(row['cleanup_status'], 'pending')
        self.assertEqual(row['auto_cleanup_errors'], [
            dict(worktree_path=self.paths[0], reason='candidate_has_ignored_files')])
        self.assertEqual(keep.read_bytes(), b'protected')

    def test_auto_cleanup_rechecks_ignored_files_created_during_digest_scan(self):
        self.prepare('clean')
        keep = Path(self.paths[0]) / 'local' / 'mid_digest.txt'
        real_digest = worktree.candidate_digest
        calls = []

        def digest_and_create(*args, **kwargs):
            result = real_digest(*args, **kwargs)
            calls.append(1)
            # First digest is pre-lease; second digest runs inside before_remove() under leases.
            if len(calls) == 2:
                keep.parent.mkdir(exist_ok=True)
                keep.write_bytes(b'created-during-scan')
            return result

        with mock.patch.object(worktree, 'candidate_digest', side_effect=digest_and_create):
            row = self.land()
        self.assertEqual(len(calls), 2)
        self.assertTrue(row['ok'], row)
        self.assertEqual((row['receipt']['landing_status'], row['cleanup_status']), ('landed', 'pending'))
        self.assertEqual(row['auto_cleanup_errors'], [
            dict(worktree_path=self.paths[0], reason='candidate_has_ignored_files')])
        self.assertEqual(keep.read_bytes(), b'created-during-scan')

    def test_auto_cleanup_rechecks_tip_reset_to_base_under_leases(self):
        self.prepare('snapshot')
        cleanup, dispatch = worktree.cleanup, jobs.dispatch_locked
        mutated = []

        @contextlib.contextmanager
        def reset_before_lease():
            if not mutated:
                mutated.append(True)
                worktree.git(self.paths[0], 'reset', '--hard', self.cands[0]['base_sha'])
            with dispatch():
                yield

        def remove(*args, **kwargs):
            with mock.patch.object(jobs, 'dispatch_locked', reset_before_lease):
                return cleanup(*args, **kwargs)

        with mock.patch.object(worktree, 'cleanup', side_effect=remove):
            row = self.land()
        self.assertTrue(row['ok'], row)
        self.assertEqual((row['receipt']['landing_status'], row['cleanup_status']), ('landed', 'pending'))
        self.assertEqual(row['auto_cleanup_errors'], [
            dict(worktree_path=self.paths[0], reason='candidate_tip_at_base')])
        self.assertTrue(Path(self.paths[0]).is_dir())
        self.assertTrue(self.git('branch', '--list', self.cands[0]['branch_name']))
        self.assertTrue(self.git('for-each-ref', self.snapshot))

    def test_lock_tamper_at_dispatch_blocks_all_removal(self):
        self.prepare('snapshot')
        cleanup, dispatch = worktree.cleanup, jobs.dispatch_locked

        @contextlib.contextmanager
        def delayed_dispatch():
            data = jobs.load(self.jid)
            self.assertTrue(jobs._cleanup_lock_intact(data))
            (self.target / 'local/locks' / data['landing_lock_name'] / 'extra').touch()
            with dispatch():
                yield

        def remove(*args, **kwargs):
            with mock.patch.object(jobs, 'dispatch_locked', delayed_dispatch):
                return cleanup(*args, **kwargs)

        with mock.patch.object(worktree, 'cleanup', side_effect=remove) as attempt, \
                mock.patch.object(pc, 'release_landing_lock') as release:
            row = self.land()
            attempt.assert_called_once()
            release.assert_not_called()
        self.assertTrue(row['landing_lock_tampered'])
        self.assertFalse(row['ok'] or row['landing_lock_release_pending'])
        self.assertEqual((row['status'], row['cleanup_status'], row['landing_lock_state']),
                         ('failed', 'prohibited', 'held'))
        self.assertEqual(row['auto_cleanup_errors'], [])
        self.assertEqual(worktree._read_manifest_file(worktree.manifest_path(self.paths[0]))['state'], 'active')
        self.assertTrue(Path(self.paths[0]).is_dir())
        self.assertTrue(self.git('branch', '--list', self.cands[0]['branch_name']))
        self.assertTrue(self.git('for-each-ref', self.snapshot))

    def test_mid_cleanup_tamper_stops_removal_and_release(self):
        self.prepare('clean', 'clean')
        cleanup = worktree.cleanup

        def tamper(*args, **kwargs):
            result = cleanup(*args, **kwargs)
            jobs.update(self.jid, landing_lock_tampered=True)
            return result

        with mock.patch.object(worktree, 'cleanup', side_effect=tamper) as remove, \
                mock.patch.object(pc, 'release_landing_lock') as release:
            row = self.land()
            release.assert_not_called()
            remove.assert_called_once()
        self.assertTrue(row['landing_lock_tampered'])
        self.assertFalse(row['ok'])
        self.assertEqual((row['status'], row['cleanup_status'], row['landing_lock_state']),
                         ('failed', 'prohibited', 'held'))
        self.assertTrue(Path(self.paths[1]).is_dir())

    def test_cleanup_crash_recovers_landed_then_retries_removing(self):
        self.prepare('clean', 'clean')
        delete_branch = worktree._delete_cleanup_branch

        def interrupted(repo, name, *args):
            if name == self.cands[1]['branch_name']:
                raise SystemExit
            return delete_branch(repo, name, *args)

        with mock.patch.object(worktree, '_delete_cleanup_branch', side_effect=interrupted), self.assertRaises(SystemExit):
            self.land()
        path = self.paths[1]
        self.assertEqual(worktree._read_manifest_file(worktree.manifest_path(path))['state'], 'removing')
        with mock.patch.object(jobs, 'worker_state', return_value='dead'), \
                mock.patch.object(jobs, 'worker_group_state', return_value='dead'), \
                mock.patch.object(jobs, 'cli_group_state', return_value='dead'):
            data = jobs.reconcile(self.jid)
            self.assertFalse(data.get('reconciled_crash') or data.get('approval_release_pending'))
            self.assertTrue(data['landing_lock_release_pending'])
            row = jobs.view(data)
            self.assertTrue(row['ok'], row)
            self.assertEqual((row['status'], row['receipt']['landing_status'], row['cleanup_status']),
                             ('done', 'landed', 'pending'))
            self.assertEqual(row['auto_cleaned_worktrees'], self.paths[:1])
            self.assertEqual(row['auto_cleanup_errors'], [
                dict(worktree_path=path, reason='supervisor_interrupted_during_cleanup')])
            self.assertEqual(jobs.cancel(self.jid)['landing_lock_state'], 'released')
        self.assertEqual(worktree.read_state_json(jobs._approval_path(path))['state'], 'consumed')
        name = jobs._landing_name('main')
        lock = pc.acquire_landing_lock(self.target, name, b'owner_token=leader\n', '.tmp')
        try:
            args = dict(repo_path=str(self.target), worktree_path=path, branch_name=self.cands[1]['branch_name'],
                        merged_only=True)
            with self.assertRaisesRegex(RuntimeError, 'lock lost'):
                worktree.cleanup(**args, before_remove=mock.Mock(side_effect=RuntimeError('lock lost')))
            self.assertTrue(self.git('branch', '--list', args['branch_name']))
            self.assertTrue(server.execute('worktree_cleanup', args)['cleaned'])
            self.assertTrue(server.execute('worktree_cleanup', args)['already_clean'])
        finally:
            pc.release_landing_lock(self.target, name, lock, 'leader')

    def test_cleanup_fields_validate_and_fit_budget(self):
        paths = ['/path/' + str(i) + 'x' * 500 for i in range(100)]
        errors = [dict(worktree_path=p, reason='candidate_dirty') for p in paths]
        raw = dict(ok=True, terminal_status='done', **jobs._cleanup_result('pending', paths, errors))
        small = jobs.compact_result(raw)
        self.assertIsInstance(small['auto_cleanup_errors'][0], dict)
        with mock.patch.object(jobs, 'MAX_RESULT_BYTES', 1024):
            jobs._enforce_result_byte_budget(small)
        self.assertLessEqual(len(json.dumps(small).encode()), 1024)
        job = dict(mode='land', status='done', cleanup_status='pending')
        self.assertTrue(jobs._receipt_pair_valid(job, small))
        for key, count in jobs._CLEANUP_LISTS.items():
            self.assertTrue(small[key + '_truncated'])
            self.assertEqual(small[count], 100)
        for change in (dict(cleanup_status='invalid'), dict(auto_cleaned_count=True),
                       dict(auto_cleanup_errors=[dict(worktree_path='p', reason='secret')]),
                       dict(auto_cleaned_worktrees_truncated=1), dict(auto_cleaned_worktrees=[None])):
            self.assertFalse(jobs._result_self_consistent(dict(raw, **change)))
        self.assertFalse(jobs._receipt_pair_valid(dict(job, cleanup_status='complete'), small))
        self.assertFalse(jobs._result_self_consistent(dict(ok=True, landing_lock_tampered=True,
                                                           **jobs._cleanup_result('complete', paths))))

    def test_registration_recreated_origin_under_main(self):
        repo, git = self.repo()
        linked = repo / 'former'
        git('worktree', 'add', '-b', 'linked', str(linked))
        with mock.patch.object(worktree, 'uid_tmp_root', return_value=self.root):
            record = worktree.create(str(linked), worktree_root=str(self.root / 'trees'))
        path = record['worktree_path']
        git('worktree', 'remove', str(linked))
        linked.mkdir()
        self.assertTrue(worktree._matches_repo(record, str(linked)))
        self.assertEqual(worktree._registration_repo(record, path), path)


class StageVerifyTests(_Fixture):


    def setUp(self):
        super().setUp()
        # Catch accidental ps dependencies in this entire sandbox-safe class.
        patch = mock.patch.object(jobs, 'identity', side_effect=AssertionError('ps forbidden in StageVerifyTests'))
        patch.start()
        self.addCleanup(patch.stop)

    def test_private_host_child_umask(self):
        for invalid in (True, -1, 0o1000, '027'):
            with self.assertRaisesRegex(runner.BridgeError, 'invalid child_umask'):
                jobs.set_host_child_umask(invalid)
        repo, _ = self.repo()
        args = dict(repo_path=str(repo), prompt='check', run_kind='verify')
        for mask in (0, None):
            with self.subTest(mask=mask), mock.patch.object(jobs, '_HOST_CHILD_UMASK', None), \
                    mock.patch.object(jobs, '_launch_worker') as launch:
                self.assertEqual(jobs.set_host_child_umask(mask), mask)
                started = jobs.start_land('codex', args, '')
                jid, data, payload, _ = launch.call_args.args
                expected = mock.sentinel.absent if pc.IS_WINDOWS or mask is None else mask
                self.assertEqual(payload.get('child_umask', mock.sentinel.absent), expected)
                if pc.IS_WINDOWS:
                    payload['child_umask'] = mask  # Ignore even a supplied mask on Windows.
                jobs.atomic(jobs.job_path(jid), dict(data, worker_pid=12345, worker_identity='fixture'))
                with mock.patch.object(jobs, 'cli_group_state', return_value='dead'), \
                        mock.patch.object(runner, 'run_engine', return_value=dict(ok=True, answer='verified')) as engine:
                    jobs.land_worker(jid, payload, threading.Event())
                engine.assert_called_once()
                options = engine.call_args.kwargs
                self.assertTrue(options['full_access'])
                self.assertEqual(options.get('child_umask', mock.sentinel.absent), expected)
                row = jobs.view(jobs.load(jid))
                self.assertEqual(row['status'], 'done', row)
                self.assertNotIn('child_umask', json.dumps([started, data, row]))
                for entry in runner.STATE.rglob('*.json'):
                    self.assertNotIn(b'child_umask', entry.read_bytes())

    @unittest.skipIf(pc.IS_WINDOWS, 'POSIX private payload')
    def test_invalid_host_child_umask_stops_before_launch(self):
        repo, _ = self.repo()
        self.receipt(repo_path=str(repo), worktree_path=str(repo), pre_verify_snapshot=jobs.tracked_tree_snapshot(repo))
        payload = dict(mode='verify', repo_path=str(repo), prompt='fixture', child_umask=False)
        with mock.patch.object(jobs, 'cli_group_state', return_value='dead'), \
                mock.patch.object(runner, 'run_engine') as engine:
            jobs.land_worker(self.jid, payload, threading.Event())
        engine.assert_not_called()
        self.assertEqual(jobs.view(jobs.load(self.jid))['error'], 'invalid child_umask')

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

        def publish(jid, data, payload, engine, *, snapshots=None):
            if snapshots:
                with mock.patch.object(jobs, 'identity', return_value='fixture'):
                    jobs._reserve_host(data, snapshots)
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
            for reason in ('cancel', 'crash', 'missing process', 'contention'):
                jid = jobs.start_land('codex', request, '')['job_id']
                self.assertEqual(worktree.read_state_json(ap)['reserved_by'], jid)
                if reason == 'cancel':
                    jobs.update(jid, cancel_requested=True)
                    jobs.land_worker(jid, payloads[jid], threading.Event())
                elif reason == 'contention':
                    with mock.patch.object(pc, 'acquire_landing_lock', side_effect=pc.LandingLockContended):
                        jobs.land_worker(jid, payloads[jid], threading.Event())
                    self.assertEqual(jobs.load(jid)['landing_lock_state'], 'not_acquired')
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

    def test_missing_local_scope_blocks_host_before_reservation(self):
        repo, _ = self.repo()
        args = self.landing_fixture(repo)()
        approval = jobs._approval_path(args['candidate_worktrees'][0])
        before = approval.read_bytes()
        with mock.patch.object(state_inspect, 'local_execution_scope', return_value=None), \
                mock.patch.object(jobs, '_launch_worker') as launch:
            for request in (args, dict(repo_path=str(repo), run_kind='verify', prompt='check')):
                with self.assertRaisesRegex(runner.BridgeError, 'without verifiable local execution scope'):
                    jobs.start_land('codex', request, '')
            launch.assert_not_called()
        self.assertEqual(approval.read_bytes(), before)
        self.assertFalse(list((runner.STATE / 'jobs').glob('*.json')))

    def test_terminal_approval_recovery_requires_matching_scope(self):
        repo, _ = self.repo()
        args = self.landing_fixture(repo)()
        approval = jobs._approval_path(args['candidate_worktrees'][0])
        with mock.patch.object(jobs, '_launch_worker') as launch, \
                mock.patch.object(jobs, 'identity', return_value='fixture'):
            jid = jobs.start_land('codex', args, '')['job_id']
            data = launch.call_args.args[1]
            jobs._reserve_host(data, launch.call_args.kwargs['snapshots'])
            self.assertEqual(worktree.read_state_json(approval)['reserved_by'], jid)
            reserved = approval.read_bytes()
            for scope in (None, dict(self.scope, machine_scope='f' * 64)):
                pending = dict(data, status='failed', approval_release_pending=True, execution_scope=scope)
                jobs.atomic(jobs.job_path(jid), pending)
                for graceful in (False, True):
                    with self.assertRaisesRegex(runner.BridgeError, 'execution scope'):
                        jobs.cancel(jid, graceful=graceful)
                    self.assertEqual(jobs.load(jid), pending)
                    self.assertEqual(approval.read_bytes(), reserved)
                with self.assertRaises(runner.BridgeError):
                    jobs.start_land('codex', args, '')
                self.assertEqual(jobs.load(jid), pending)
                self.assertEqual(approval.read_bytes(), reserved)
            launch.assert_called_once()

    def test_successor_recovers_approval_without_pending_lock(self):
        repo, _ = self.repo()
        args = self.landing_fixture(repo)()
        approval = jobs._approval_path(args['candidate_worktrees'][0])
        with mock.patch.object(jobs, '_launch_worker') as launch, \
                mock.patch.object(jobs, 'identity', return_value='fixture'):
            jid = jobs.start_land('codex', args, '')['job_id']
            data = launch.call_args.args[1]
            jobs._reserve_host(data, launch.call_args.kwargs['snapshots'])
            jobs.atomic(jobs.job_path(jid), dict(data, status='failed', approval_release_pending=True))
            self.assertEqual(worktree.read_state_json(approval)['reserved_by'], jid)
            jobs.start_land('codex', args, '')
            self.assertEqual(worktree.read_state_json(approval)['state'], 'available')
            self.assertFalse(jobs.load(jid).get('approval_release_pending'))

    def test_dirty_deferred_checkout_only_blocks_its_own_landing(self):
        repo, git = self.repo()
        linked = self.root / 'linked'
        git('worktree', 'add', '--detach', str(linked))
        cancel = threading.Event()
        cancel.set()
        with jobs.dispatch_locked(), self.assertRaisesRegex(runner.BridgeError, 'patch preparation cancelled'):
            worktree.create(str(linked), active_host_present=True, cancel=cancel)
        mp, = (runner.STATE / 'worktrees').glob('*.json')
        row = worktree._read_manifest_file(mp)
        path = row['worktree_path']
        ignored = Path(path) / 'local' / '.DS_Store'
        ignored.parent.mkdir()
        ignored.write_bytes(b'keep')
        landing = self.landing_fixture(repo)()
        with mock.patch.object(jobs, '_launch_worker') as launch:
            with self.assertRaisesRegex(runner.BridgeError, 'checkout changed'):
                jobs.start_land('codex', dict(landing, candidate_worktrees=[path]), '')
            launch.assert_not_called()
            jobs.start_land('codex', landing, '')
            jobs.start_land('codex', dict(repo_path=str(repo), prompt='check', run_kind='verify'), '')
            self.assertEqual(launch.call_count, 2)
        self.assertEqual(ignored.read_bytes(), b'keep')
        self.assertEqual(worktree._read_manifest_file(mp), row)

    def test_host_defers_fresh_rollback_until_successor(self):
        repo, git = self.repo()
        base = git('rev-parse', 'HEAD')
        self.receipt(mode='land', repo_path=str(repo), worktree_path=str(repo), base_sha=base)
        args = dict(repo_path=str(repo), base_ref=base, prompt='task')
        with mock.patch.object(jobs, 'worker_state', return_value='alive'), \
                mock.patch.object(jobs, '_launch_worker') as launch:
            with mock.patch.object(jobs, '_write_prompt', side_effect=OSError):
                with self.assertRaises(runner.BridgeError):
                    jobs.start('codex', args, '')
            mp, = (runner.STATE / 'worktrees').glob('*.json')
            record = worktree._read_manifest_file(mp)
            self.assertTrue(record['allocation_unused_rollback_pending'])
            path = record['worktree_path']
            digest = 'sha256:' + '0' * 64
            target = dict(repo_path=str(repo), worktree_path=path)
            with self.assertRaisesRegex(runner.BridgeError, 'cleanup'):
                jobs.inspect_candidate(target)
            with self.assertRaisesRegex(runner.BridgeError, 'cleanup'):
                jobs.approve_candidate(dict(target, note='GO', expected_digest=digest))
            with self.assertRaisesRegex(runner.BridgeError, 'cleanup'):
                jobs.start('codex', dict(repo_path=str(repo), resume_worktree=path, expected_digest=digest, prompt='x'), '')
            self.assertTrue(Path(path).is_dir())
            jobs.update(self.jid, status='failed')
            with self.assertRaisesRegex(runner.BridgeError, 'cleanup'):
                jobs.start_land('codex', dict(repo_path=str(repo), prompt='land', candidate_worktrees=[path],
                                              expected_digests=[digest]), '')
            launch.assert_not_called()
            self.assertFalse(Path(path).exists())
            self.assertEqual(worktree._read_manifest_file(mp)['state'], 'removed')

    def test_status_releases_dead_launcher_reservation(self):
        repo, _ = self.repo()
        request = self.landing_fixture(repo)()
        approval = jobs._approval_path(request['candidate_worktrees'][0])
        with mock.patch.object(jobs, '_launch_worker') as launch, \
                mock.patch.object(jobs, 'identity', return_value='fixture'):
            jid = jobs.start_land('codex', request, '')['job_id']
            jobs._reserve_host(launch.call_args.args[1], launch.call_args.kwargs['snapshots'])
        self.assertEqual(worktree.read_state_json(approval)['reserved_by'], jid)
        with mock.patch.object(jobs, 'worker_state', return_value='dead'), \
                mock.patch.object(pc, 'release_landing_lock') as release:
            row = jobs.status(jid)
            release.assert_not_called()
        self.assertEqual(row['status'], 'failed')
        self.assertFalse(row.get('approval_release_pending'))
        self.assertEqual(worktree.read_state_json(approval)['state'], 'available')

    def test_resume_drains_stale_landing_reservation(self):
        repo, _ = self.repo()
        request = self.landing_fixture(repo)()
        path, digest = request['candidate_worktrees'][0], request['expected_digests'][0]
        with mock.patch.object(jobs, '_launch_worker') as launch:
            jid = jobs.start_land('codex', request, '')['job_id']
            data = launch.call_args.args[1]
            with mock.patch.object(jobs, 'identity', return_value='fixture'):
                jobs._reserve_host(data, launch.call_args.kwargs['snapshots'])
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
merged_tracks: n/a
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
        self.assertEqual(receipt['merged_tracks'], 'n/a')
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
        blocked = blocked.replace('acceptance_verdict`: pass', 'acceptance_verdict`: n/a')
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
                ('merged_tracks: n/a', 'merged_tracks: ""', 'merged_tracks'),
                ('merged_tracks: n/a', 'merged_tracks:', 'merged_tracks'),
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
                      merged_tracks='n/a', candidates_restored='n/a', checks='ok', blockers_or_anomalies='none')
        block = '\n\n\n'.join(k + ': ' + v for k, v in values.items())
        def parse(**changes):
            return jobs.parse_host_receipt('\n'.join(k + ': ' + v for k, v in dict(values, **changes).items()))

        for changes, invalid in (
                (dict(run_kind='landing', landing_status='blocked', remote_side_effects='push'),
                 ['acceptance_verdict', 'block_cause', 'remote_side_effects']),
                (dict(landing_status='blocked', block_cause='env'), ['acceptance_verdict']),
                (dict(merged_tracks='#11'), ['merged_tracks']),
                (dict(merged_tracks='none'), ['merged_tracks']),
                (dict(candidates_restored='yes'), ['candidates_restored']),
                (dict(candidates_restored='no'), ['candidates_restored']),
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
        for verdict in ('fail', 'partial', 'n/a'):
            self.assertTrue(parse(landing_status='blocked', acceptance_verdict=verdict,
                                  block_cause='env', remote_side_effects=' NONE ')['receipt_valid'])
        self.assertTrue(parse(merged_tracks=' N/A ', candidates_restored='n/a')['receipt_valid'])
        self.assertTrue(parse(run_kind='landing', acceptance_verdict='fail', merged_tracks='#11',
                              candidates_restored='yes')['receipt_valid'])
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

    def test_task_view_ignored_new_warning_and_local_credentialed_action_matrix(self):
        # Terminal retained task view derives ignored_new_warning from verified receipt count > 0, never stored warning.
        self.receipt()
        jid = self.jid
        meta = jobs.load(jid)
        meta.update(mode='task', status='done', phase='done', ok=True, worktree_path='/tmp/wt', branch_name='ai-bridge/t',
                    timeout_sec=300)
        res = dict(job_id=jid, engine='codex', mode='task', terminal_status='done', ok=True,
                   timeout_sec=300, ignored_new_count=2, cleaned=False)
        jobs.atomic(jobs.job_path(jid), meta)
        jobs.atomic(jobs.job_path(jid).with_suffix('.result.json'), res)
        self.assertEqual(jobs.view(meta).get('ignored_new_warning'), jobs._IGNORED_NEW_WARNING)

        # Zero, bool True, cleaned, running, unsettled, non-task, and forged stored warnings must NOT emit warning.
        for label, meta_patch, res_patch in (
            ('zero', {}, {'ignored_new_count': 0, 'ignored_new_warning': 'FORGED'}),
            ('bool_true', {}, {'ignored_new_count': True, 'ignored_new_warning': 'FORGED'}),
            ('cleaned', {}, {'ignored_new_count': 2, 'cleaned': True, 'ignored_new_warning': 'FORGED'}),
            ('running', {'status': 'running', 'phase': 'running'}, {'ignored_new_count': 2, 'ignored_new_warning': 'FORGED'}),
            ('unsettled', {'status': 'unsettled', 'phase': 'unsettled'}, {'ignored_new_count': 2, 'ignored_new_warning': 'FORGED'}),
            ('non_task', {'mode': 'ask', 'cwd': str(self.root)},
             {'mode': 'ask', 'answer': 'hi', 'ignored_new_count': 2, 'ignored_new_warning': 'FORGED'}),
        ):
            with self.subTest(case=label):
                m = dict(meta, **meta_patch)
                r = dict(res, **res_patch)
                jobs.atomic(jobs.job_path(jid), m)
                jobs.atomic(jobs.job_path(jid).with_suffix('.result.json'), r)
                self.assertNotIn('ignored_new_warning', jobs.view(m))
        jobs.job_path(jid).unlink(missing_ok=True)
        jobs.job_path(jid).with_suffix('.result.json').unlink(missing_ok=True)

        # Action matrix for verify: local credentialed IPC needs ['credentialed'] without fabricating remote-read.
        repo, _ = self.repo()
        with mock.patch.dict(os.environ, AI_BRIDGE_ALLOW_FULL_ACCESS='1'), \
                mock.patch.object(jobs, '_launch_worker') as launch, \
                mock.patch.object(runner, 'preflight_engine'):
            for req, auth, ok_expected, missing in (
                ([], [], True, None),
                (['credentialed'], ['credentialed'], True, None),
                (['credentialed'], [], False, ['credentialed']),
                (['remote-read'], ['remote-read'], True, None),
                (['remote-read', 'credentialed'], ['remote-read', 'credentialed'], True, None),
                (['remote-read', 'credentialed'], ['remote-read'], False, ['credentialed']),
            ):
                with self.subTest(req=req, auth=auth):
                    launch.reset_mock()
                    out = server.execute('codex_land_full_access', dict(
                        repo_path=str(repo), prompt='verify', run_kind='verify',
                        required_actions=req, authorized_actions=auth))
                    if ok_expected:
                        self.assertTrue(out['ok'])
                        self.assertEqual(launch.call_count, 1)
                        self.assertEqual(set(out['authorized_actions']), set(auth))
                        self.assertEqual(set(launch.call_args.args[1]['authorized_actions']), set(auth))
                    else:
                        self.assertFalse(out['ok'])
                        self.assertEqual(out['error_code'], 'missing_authorization')
                        self.assertEqual(out['missing_actions'], missing)
                        self.assertEqual(launch.call_count, 0)
            for forbidden in ('push', 'remote-deploy'):
                with self.subTest(forbidden=forbidden), self.assertRaisesRegex(runner.BridgeError, 'forbids'):
                    server.execute('codex_land_full_access', dict(
                        repo_path=str(repo), prompt='verify', run_kind='verify',
                        required_actions=[forbidden], authorized_actions=[forbidden]))


if __name__ == '__main__':
    unittest.main()
