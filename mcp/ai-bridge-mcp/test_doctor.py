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

    def test_thirty_pairs_surviving_snapshot_and_recent(self):
        ids = [f'{i:016x}' * 2 for i in range(1, 31)]
        for jid in ids:
            self.pair(jid)
        self.pair(OTHER, modern=True)
        legacy = self.manifest('b' * 16, legacy=True)
        mp = worktree.manifest_path(legacy['worktree_path'])
        self.git('update-ref', legacy['latest_snapshot_ref'], self.sha)
        before = self.snapshot()
        errors = self.status()
        self.assertTrue(any(e[0] == 'unsafe_jobs' for e in errors))
        self.assertTrue(any(e[0] == 'unsafe_worktrees' for e in errors))
        preview = self.cli()
        self.assertEqual(preview['job_ids'], ids)
        self.assertEqual(preview['manifest_ids'], [])
        self.assertEqual(preview['blocked'][mp.stem], 'surviving_branch_or_snapshot')
        result = self.cli('--apply', preview['token'], '--user-authorized')
        backup = self.state / result['backup']
        pc.verify_owner(backup, is_dir=True)
        self.assertEqual(len(list(backup.glob('*.json'))), 61)
        for file in backup.glob('*.json'):
            self.assertEqual(file.read_bytes(), before['jobs/' + file.name])
        self.assertEqual(jobs.load_recent_ids(), [OTHER])
        self.assertEqual({e[0] for e in self.status()}, {'unsafe_worktrees'})
        self.assertEqual(self.git('rev-parse', legacy['latest_snapshot_ref']), self.sha)
        completed = self.cli()
        self.assertIsNone(completed['token'])
        self.assertEqual(completed['recover_token'], preview['token'])
        self.cli('--recover', result['recover_token'], '--user-authorized')
        self.assertEqual(self.snapshot(), before)

    def test_absent_legacy_manifest_only(self):
        row = self.manifest(legacy=True)
        mp = worktree.manifest_path(row['worktree_path'])
        before = self.snapshot()
        preview = self.cli()
        self.assertEqual(preview['manifest_ids'], [mp.stem])
        self.cli('--apply', preview['token'], '--user-authorized')
        self.assertFalse(mp.exists())
        self.assertFalse((self.state / doctor.RECENT).exists())
        self.cli('--recover', preview['token'], '--user-authorized')
        self.assertEqual(before, self.snapshot())

    def test_ref_drift_and_dangling_unlisted_symbolic(self):
        row = self.manifest(legacy=True)
        token = self.cli()['token']
        ref = row['latest_snapshot_ref'] + '2'
        self.git('symbolic-ref', ref, 'refs/heads/nonexistent')
        self.assertIsNone(self.cli()['token'])
        self.cli('--apply', token, '--user-authorized', code=1)
        self.assertEqual(self.git('symbolic-ref', ref), 'refs/heads/nonexistent')

    def test_recovery_refuses_reused_worktree(self):
        row = self.manifest(legacy=True)
        token = self.cli()['token']
        self.cli('--apply', token, '--user-authorized')
        path = Path(row['worktree_path'])
        path.mkdir()
        refused = self.cli('--recover', token, '--user-authorized', code=1)
        self.assertEqual(refused['error'], 'recovery_plan_changed')
        self.assertFalse(worktree.manifest_path(path).exists())
        self.assertTrue(path.is_dir())

    def test_manifest_related_job_lock_and_liveness(self):
        job, _ = self.pair(modern=True)
        self.manifest(legacy=True)
        preview = self.cli()
        self.assertEqual(preview['job_ids'], [])
        self.assertIsNotNone(preview['token'])
        with jobs.locked(JID):
            self.cli('--apply', preview['token'], '--user-authorized', code=1)
        jobs.atomic(jobs.job_path(JID), dict(job, cli_pid=os.getpid()))
        self.assertEqual(self.cli(code=1)['error'], 'live_or_unknown_process')
        self.assertTrue(worktree.manifest_path(job['worktree_path']).exists())

    def test_old_settled_receipt_is_never_archived(self):
        job, _ = self.pair()
        jobs.atomic(jobs.job_path(JID), dict(job, status='cancelled', phase='cancelled'))
        jobs.atomic(jobs.job_path(JID).with_suffix('.result.json'),
                    dict(ok=False, terminal_status='unsettled', unsettled=True))
        before = self.snapshot()
        preview = self.cli()
        self.assertIsNone(preview['token'])
        self.assertEqual(preview['blocked'], {})
        self.assertEqual(before, self.snapshot())

    def test_registered_but_missing_path(self):
        job, _ = self.pair()
        path = Path(job['worktree_path'])
        self.git('worktree', 'add', '--detach', '--no-checkout', str(path), self.sha)
        self.assertEqual(doctor.run()['blocked'][JID], 'worktree_present')
        path.rename(self.base / 'moved')
        self.assertEqual(doctor.run()['blocked'][JID], 'registered_worktree')

    def test_branch_blocks_job(self):
        job, _ = self.pair()
        self.git('branch', job['branch_name'])
        self.assertIsNone(doctor.run()['token'])
        self.assertEqual(self.git('rev-parse', job['branch_name']), self.sha)

    def test_unowned_live_unknown_and_ambiguous(self):
        job, result = self.pair()
        for patch in (dict(worker_pid=os.getpid()), dict(cli_pid=os.getpid()), dict(worker_pid=True),
                      dict(worker_identity=''), dict(launch_pending=True), dict(mode='review'),
                      dict(branch_name='unowned'), dict(worktree_path=str(self.base / 'other'))):
            with self.subTest(patch=patch):
                jobs.atomic(jobs.job_path(JID), dict(job, **patch))
                self.assertFalse(self.cli(code=1 if 'launch_pending' in patch else 0).get('token'))
        jobs.atomic(jobs.job_path(JID), job)
        for field in ('worker_state', 'worker_group_state', 'cli_group_state'):
            with mock.patch.object(jobs, field, return_value='unknown'):
                self.assertIsNone(doctor.run()['token'])
        for patch in (dict(ok=False), dict(exit_code=False), dict(timed_out=0), dict(unsettled=True),
                      dict(exit_code=1), dict(job_id=OTHER), dict(summary=''), dict(terminal_status='done')):
            with self.subTest(patch=patch):
                jobs.atomic(jobs.job_path(JID).with_suffix('.result.json'), dict(result, **patch))
                self.assertIsNone(doctor.run()['token'])

    def test_orphan_index_and_active_job_prevent_apply(self):
        self.pair()
        token = self.cli()['token']
        jobs.atomic(jobs.recent_index_path(), [OTHER, JID])
        self.assertEqual(self.cli(code=1)['error'], 'orphan_recent')
        self.cli('--apply', token, '--user-authorized', code=1)
        self.assertEqual(jobs.load_recent_ids(), [OTHER, JID])
        other, _ = self.pair(OTHER, modern=True)
        jobs.atomic(jobs.job_path(OTHER), dict(other, status='running', worker_pid=os.getpid()))
        self.assertEqual(self.cli(code=1)['error'], 'drain_jobs')

    def test_unsafe_state_files(self):
        self.pair()
        path = jobs.job_path(JID)
        os.link(path, self.base / 'extra-link')
        self.cli(code=1)
        self.assertFalse((self.state / 'doctor').exists())

    def test_orphan_result_and_duplicate_json(self):
        self.pair()
        jobs.job_path(JID).rename(self.base / 'saved')
        self.assertEqual(self.cli(code=1)['error'], 'orphan_recent')
        jobs.atomic(jobs.recent_index_path(), [])
        self.assertEqual(self.cli(code=1)['error'], 'orphan_result')
        pc.atomic_write_bytes(jobs.job_path(JID), b'{"a":1,"a":1}')
        self.assertEqual(self.cli(code=1)['error'], 'duplicate_json_key')

    def test_lock_contention_and_byte_drift(self):
        job, result = self.pair()
        before = self.snapshot()
        token = self.cli()['token']
        with worktree.hold_lease(job['worktree_path']):
            self.cli('--apply', token, '--user-authorized', code=1)
        with jobs.locked(JID):
            self.cli('--apply', token, '--user-authorized', code=1)
        self.assertEqual(before, self.snapshot())
        jobs.atomic(jobs.job_path(JID).with_suffix('.result.json'), dict(result, summary='changed'))
        self.assertEqual(self.cli('--apply', token, '--user-authorized', code=1)['error'], 'plan_changed')
        self.assertNotEqual(token, self.cli()['token'])

    def test_locked_recheck(self):
        job, _ = self.pair()
        token = doctor.run()['token']
        original = doctor.locked

        def changed(data):
            Path(job['worktree_path']).mkdir()
            return original(data)

        with mock.patch.object(doctor, 'locked', side_effect=changed):
            with self.assertRaisesRegex(doctor.Refused, 'plan_changed'):
                doctor.run(apply=token, user_authorized=True)
        self.assertTrue(jobs.job_path(JID).exists())

    def test_concurrent_authorized_apply_once(self):
        self.pair()
        token = self.cli()['token']
        cmd = [sys.executable, str(SCRIPT), '--apply', token, '--user-authorized']
        with subprocess.Popen(cmd, env=self.env, stdout=subprocess.PIPE) as first, \
                subprocess.Popen(cmd, env=self.env, stdout=subprocess.PIPE) as second:
            results = [json.loads(p.communicate(timeout=45)[0]) for p in (first, second)]
            self.assertEqual(sorted([first.returncode, second.returncode]), [0, 1])
        self.assertEqual(sum(row['ok'] for row in results), 1)
        self.assertEqual(jobs.load_recent_ids(), [])
        self.assertEqual(doctor.journal()['phase'], 'committed')

    def test_exception_after_index_write_rolls_back(self):
        self.pair()
        token = doctor.run()['token']
        before = self.snapshot()
        publish = doctor.publish

        def fail(path, raw):
            publish(path, raw)
            if path == jobs.recent_index_path() and raw == b'[]':
                raise OSError('interrupted')

        with mock.patch.object(doctor, 'publish', side_effect=fail):
            with self.assertRaises(OSError):
                doctor.run(apply=token, user_authorized=True)
        self.assertEqual(self.snapshot(), before)
        self.assertEqual(doctor.journal()['phase'], 'rolled_back')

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

    def test_process_death_during_apply_and_recovery(self):
        self.pair()
        before = self.snapshot()
        token = self.cli()['token']
        self.crash(token, '--apply')
        self.assertEqual(self.cli(code=1)['recover_token'], token)
        self.cli('--apply', token, '--user-authorized', code=1)
        self.cli('--recover', '0' * 64, '--user-authorized', code=1)
        self.crash(token, '--recover')
        self.cli('--recover', token, '--user-authorized')
        self.assertEqual(before, self.snapshot())

    def test_recovery_refuses_backup_drift_and_collision(self):
        self.pair()
        token = self.cli()['token']
        result = self.cli('--apply', token, '--user-authorized')
        backup = self.state / result['backup'] / (JID + '.json')
        jobs.atomic(jobs.recent_index_path(), [OTHER])
        self.assertEqual(self.cli('--recover', token, '--user-authorized', code=1)['error'], 'recent_changed')
        self.assertEqual(jobs.load_recent_ids(), [OTHER])
        jobs.atomic(jobs.recent_index_path(), [])
        original = backup.read_bytes()
        jobs.atomic(backup, {})
        self.cli('--recover', token, '--user-authorized', code=1)
        self.assertFalse(jobs.job_path(JID).exists())
        pc.atomic_write_bytes(backup, original)
        jobs.atomic(jobs.job_path(JID), {'new': True})
        self.cli('--recover', token, '--user-authorized', code=1)
        self.assertEqual(worktree.read_state_json(jobs.job_path(JID)), {'new': True})
        self.assertEqual(jobs.load_recent_ids(), [])


if __name__ == '__main__':
    unittest.main()
