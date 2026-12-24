"""Isolated legacy receipts, real Git inventories, file locks and interrupted CLI writes."""
import sys

sys.dont_write_bytecode = True

import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest import mock

import doctor
import jobs
import platform_compat as pc
import runner
import worktree


SCRIPT = Path(doctor.__file__).resolve()
JID = '1' * 32
OTHER = '2' * 32
PRIVATE = 'sensitive-answer-do-not-display'


class DoctorTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix='doctor-')
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name).resolve()
        self.state = self.base / 'state' / 'v1.11'
        for module in (runner, worktree):
            patch = mock.patch.object(module, 'STATE', self.state)
            patch.start()
            self.addCleanup(patch.stop)
        self.repo = self.base / 'repo'
        self.repo.mkdir()
        self.git('init', '-q')
        self.git('-c', 'user.name=Fixture', '-c', 'user.email=fixture@example.invalid',
                 'commit', '--allow-empty', '-qm', 'base')
        self.sha = self.git('rev-parse', 'HEAD')
        self.env = dict(worktree.safe_git_env(), AI_BRIDGE_STATE_DIR=str(self.state.parent),
                        PYTHONDONTWRITEBYTECODE='1')
        self.dead = []
        for _ in range(2):
            with subprocess.Popen([sys.executable, '-c', 'pass'], env=self.env) as child:
                self.assertEqual(child.wait(timeout=10), 0)
                self.dead.append(child.pid)

    def git(self, *args):
        return worktree.git(self.repo, *args)

    def cli(self, *args, code=0):
        proc = subprocess.run([sys.executable, str(SCRIPT), *args], env=self.env,
                              capture_output=True, text=True, timeout=60)
        self.assertEqual(proc.returncode, code, (proc.stdout, proc.stderr))
        for hidden in (PRIVATE, str(self.base)):
            self.assertNotIn(hidden, proc.stdout + proc.stderr)
        return json.loads(proc.stdout) if proc.stdout else {}

    def manifest(self, run='1' * 16, legacy=False):
        pc.ensure_private_dir(self.state)
        path = self.base / ('ai-bridge-' + run)
        data = dict(worktree_path=str(path), repo_path=str(self.repo), run_id=run,
                    branch_name='ai-bridge/' + run, base_sha=self.sha, state='removed')
        if legacy:
            ref = 'refs/ai-bridge-snap/' + run + '/1'
            data.update(state='active', status='idle', snapshot_key=run,
                        latest_snapshot_ref=ref, resume_count=1, snapshot_refs=[ref])
        jobs.atomic(worktree.manifest_path(path), data)
        return data

    def pair(self, jid=JID, modern=False):
        record = self.manifest(jid[:16])
        job = dict(job_id=jid, engine='codex', phase='done', status='done', worker_ready=True,
                   worker_pid=self.dead[0], worker_identity='exited', cli_pid=self.dead[1],
                   cli_identity='exited', recent_events=['thinking'], started_epoch=1, finished_epoch=2,
                   **{key: record[key] for key in doctor.FIELDS})
        result = dict(summary=PRIVATE, exit_code=0, timed_out=False, head_sha=self.sha,
                      diff_stat='', status_short='', commits=[])
        if modern:
            result.update(ok=True, terminal_status='done')
        jobs.atomic(jobs.job_path(jid), job)
        jobs.atomic(jobs.job_path(jid).with_suffix('.result.json'), result)
        jobs.record_recent(jid)
        return job, result

    def snapshot(self):
        return {p.relative_to(self.state).as_posix(): p.read_bytes()
                for p in self.state.rglob('*.json') if 'doctor' not in p.parts}

    def status(self):
        with jobs._workspace_state() as state:
            errors = set()
            owned, orphans = jobs._workspace_worktrees(state, str(self.repo), errors)
            jobs._workspace_jobs(state, str(self.repo), owned, set(), errors, orphans=orphans)
            return errors

    def environment(self, *args):
        probe = subprocess.run([sys.executable, '-c',
                                "import doctor,sys; status=doctor.main(sys.argv[1:]); "
                                "assert not set(('runner','worktree','jobs')).intersection(sys.modules); "
                                "sys.exit(status)", '--check-env', *args],
                               cwd=SCRIPT.parent, env=self.env, capture_output=True, text=True, timeout=10)
        self.assertEqual(probe.returncode, 0, probe.stderr)
        self.assertNotIn(PRIVATE, probe.stdout + probe.stderr)
        return json.loads(probe.stdout)

    @unittest.skipIf(pc.IS_WINDOWS, 'POSIX permissions')
    def test_unsafe_bootstrap_and_redaction(self):
        self.state.parent.mkdir()
        for mode in (0o775, 0o500, 0):
            self.state.parent.chmod(mode)
            with self.subTest(mode=mode):
                report = self.environment()
                self.assertEqual(report['state_tree'][0]['outcome'], 'unsafe_permissions')
                self.assertTrue(report['remediation']['targets'])
                self.assertEqual(self.cli(code=1), dict(ok=False, error='state_directory_unsafe',
                                                       hint='Run doctor.py --check-env'))
                self.assertEqual(self.state.parent.stat().st_mode & 0o777, mode)
        self.state.parent.chmod(0o700)
        self.assertFalse(self.state.exists())

    def test_check_env_arguments_and_preview_digest(self):
        for args in (('--check-env', '--user-authorized'), ('--scratch-root', 'x'),
                     ('--worktree-root', 'x'), ('--check-env', '--recover', 'x'),
                     ('--check-env', '--apply', 'x')):
            self.cli(*args, code=2)
        data = dict(version=1, state='fixture', leases=[], job_ids=[])
        self.assertEqual(doctor.token(data), '53f78886e12388c2e1f01a371b75d7943688c3e98ce1d4274de4859f8b7e1fe8')

    def test_profile_and_bounded_read_only_scratch(self):
        local = self.repo / 'local'
        local.mkdir(mode=0o700)
        scratch = pc.ensure_private_dir(self.base / 'scratch')
        work = pc.ensure_private_dir(self.base / 'work')
        (scratch / 'diag-demo').mkdir()
        (scratch / 'sample-gocache').mkdir()
        (scratch / 'runs').mkdir()
        (scratch / 'runs' / 'data').write_bytes(PRIVATE.encode())
        profile = local / 'go-work.json'
        pc.atomic_write_bytes(profile, json.dumps(dict(host_profile=dict(
            cache_and_temp_root=str(scratch), worktree_root=str(work)))).encode())
        report = self.environment('--repo', str(self.repo))
        domain = report['worktree_and_scratch']
        self.assertEqual(domain['suspected_flat_residue'], ['diag-demo', 'sample-gocache'])
        self.assertEqual(domain['runs_inventory']['file_count'], 1)
        self.assertEqual(domain['runs_inventory']['bytes'], len(PRIVATE))
        self.assertEqual(domain['worktree_root']['path'], str(work))
        self.assertFalse(self.state.exists())
        self.assertFalse((local / 'locks').exists())
        pc.atomic_write_bytes(profile, b'{"host_profile":{}, "host_profile":{}}')
        report = self.environment('--repo', str(self.repo))
        self.assertIn('config_error', report['worktree_and_scratch'])
        self.assertEqual(report['coverage'], 'partial')
        with mock.patch.object(doctor, 'MAX_PER_DIR', 1), mock.patch.dict(os.environ, self.env):
            report = doctor.check_env(scratch_root=str(scratch))
        self.assertTrue(report['truncated'])
        self.assertEqual(report['coverage'], 'partial')

    def test_windows_profile_and_override_roots_are_local(self):
        with mock.patch.object(pc, 'IS_WINDOWS', True), mock.patch.object(pc, '_create_file', side_effect=AssertionError):
            for path in (r'/\server\share', r'\/server/share', r'D:\work/..\scratch'):
                with self.subTest(path=path):
                    domain = doctor._roots(None, path, path, doctor._Scan())
                    for key in ('worktree_root', 'scratch_root'):
                        self.assertEqual(domain[key]['outcome'], 'unsafe_component')
                    scan = doctor._Scan()
                    config = doctor.encode(dict(host_profile=dict(cache_and_temp_root=path)))
                    with mock.patch.object(scan, 'check', return_value=dict(outcome='ok')), \
                            mock.patch.object(pc, 'open_pinned_dir'), \
                            mock.patch.object(doctor.si, 'read_pinned_file', return_value=config):
                        self.assertEqual(doctor._profile(self.repo, scan, domain), {})
                        self.assertIn('config_error', domain)

    def test_oversized_siblings_share_inventory_budget(self):
        scratch = pc.ensure_private_dir(self.base / 'scratch')
        for name in ('one', 'two', 'three'):
            folder = scratch / 'runs' / name
            folder.mkdir(parents=True)
            for index in range(4):
                (folder / str(index)).touch()
        scan = doctor._Scan()
        with mock.patch.dict(os.environ, self.env, clear=True), \
                mock.patch.object(doctor.si, 'inspect_state_tree', return_value=[]), \
                mock.patch.object(doctor, '_Scan', return_value=scan), \
                mock.patch.object(doctor, 'MAX_ENTRIES', 10), mock.patch.object(doctor, 'MAX_PER_DIR', 3), \
                mock.patch.object(pc.PinnedDir, 'listdir', autospec=True, side_effect=pc.PinnedDir.listdir) as ls:
            report = doctor.check_env(scratch_root=str(scratch))
            self.assertEqual([call.kwargs['max_entries'] for call in ls.call_args_list], [3, 3, 3, 2])
            self.assertEqual(scan.entries, doctor.MAX_ENTRIES)
            self.assertFalse(scan.available(reserved=True))
        self.assertTrue(report['truncated'])
        self.assertEqual(report['coverage'], 'partial')

    def test_deadline_and_windows_tool_inventory(self):
        with mock.patch.object(doctor.time, 'monotonic', side_effect=[1] + [4] * 10), \
                mock.patch.object(pc, 'windows_process_context', side_effect=AssertionError):
            report = doctor.check_env(repo=str(self.repo))
            self.assertTrue(report['truncated'])
            self.assertEqual(report['coverage'], 'partial')
        env = dict(GOPATH=os.pathsep.join(('first', 'second')), GOMODCACHE='modules')
        with mock.patch.dict(os.environ, env):
            paths = {path.name: kind for path, kind in doctor._tool_paths()}
        self.assertEqual(paths['.gitconfig'], 'file')
        for name in ('first', 'second', 'modules', 'go-work', 'antigravity-cli', 'mcp', 'media_cas'):
            self.assertEqual(paths[name], 'dir')

    def test_read_only_default_and_authorization(self):
        self.assertIsNone(self.cli()['token'])
        self.assertFalse(self.state.exists())
        self.pair()
        before = {p: (p.stat().st_mtime_ns, p.stat().st_mode) for p in self.state.rglob('*')}
        preview = self.cli()
        self.assertEqual(preview['job_ids'], [JID])
        self.cli('--apply', preview['token'], code=2)
        self.cli('--recover', preview['token'], code=2)
        self.cli('--apply', 'a' * 64, '--user-authorized', code=1)
        self.assertEqual(before, {p: (p.stat().st_mtime_ns, p.stat().st_mode) for p in self.state.rglob('*')})

    def test_repo_scoped_quarantine_and_recovery(self):
        self.pair()
        first = str(self.repo)
        self.repo = self.base / 'other'
        self.repo.mkdir()
        self.git('init', '-q')
        self.pair(OTHER)
        before = self.snapshot()
        args = ('--repo', first)
        preview = self.cli(*args)
        self.assertEqual(preview['job_ids'], [JID])
        token = preview['token']
        self.cli('--repo', str(self.repo), '--apply', token, '--user-authorized', code=1)
        self.cli(*args, '--apply', token, '--user-authorized')
        self.assertEqual(jobs.load_recent_ids(), [OTHER])
        self.assertFalse(jobs.job_path(JID).exists())
        self.cli('--repo', str(self.repo), '--recover', token, '--user-authorized', code=1)
        self.cli(*args, '--recover', token, '--user-authorized')
        self.assertEqual(self.snapshot(), before)
        jobs.atomic(jobs.job_path(OTHER), dict(jobs.load(OTHER), status='unsettled'))
        self.assertEqual(self.cli(*args, code=1)['error'], 'drain_jobs')

    def test_orphan_index_and_active_job_prevent_apply(self):
        self.pair()
        token = self.cli()['token']
        jobs.atomic(jobs.recent_index_path(), [OTHER, JID])
        self.assertEqual(self.cli(code=1)['error'], 'orphan_recent')
        self.cli('--apply', token, '--user-authorized', code=1)
        self.assertEqual(jobs.load_recent_ids(), [OTHER, JID])
        other, _ = self.pair(OTHER, modern=True)
        jobs.atomic(jobs.job_path(OTHER), dict(other, mode='verify', landing_lock_release_pending=True))
        before = self.snapshot()
        self.assertEqual(self.cli(code=1)['error'], 'drain_jobs')
        self.assertEqual(self.snapshot(), before)
        jobs.atomic(jobs.job_path(OTHER), dict(other, status='running', worker_pid=os.getpid()))
        self.assertEqual(self.cli(code=1)['error'], 'drain_jobs')


    def crash(self, token, action):
        script = """
import os, sys, doctor
move = doctor.move
def interrupted(src, dst):
    move(src, dst)
    os._exit(73)
doctor.move = interrupted
doctor.main(sys.argv[1:])
"""
        proc = subprocess.run([sys.executable, '-c', script, action, token, '--user-authorized'],
                              cwd=SCRIPT.parent, env=self.env, timeout=20)
        self.assertEqual(proc.returncode, 73)


if __name__ == '__main__':
    unittest.main()
