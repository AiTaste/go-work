"""Real stdio, process-group, Git lifecycle tests; model calls are mocked in unit tests."""
import contextlib
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
import jobs
import platform_compat as pc
import runner
import server
import watch
import worktree


@contextlib.contextmanager
def deny_group_settlement(marker):
    if pc.IS_WINDOWS:
        real = pc.settle_process_tree

        def deny_cli(*args, **kwargs):
            # Let git reset finish first. The runner's final Job handle still kills the fixture.
            return 'unknown' if marker.exists() else real(*args, **kwargs)
        with mock.patch.object(pc, 'settle_process_tree', side_effect=deny_cli):
            yield
    else:
        def deny_after_spawn(signal_process):
            def guarded(*args):
                if marker.exists():
                    raise PermissionError(1, 'EPERM')
                return signal_process(*args)
            return guarded

        # The detached worker also runs Git checkout. Only deny settlement of the fixture CLI.
        with mock.patch.object(runner.os, 'killpg', side_effect=deny_after_spawn(os.killpg)), \
                mock.patch.object(runner.os, 'kill', side_effect=deny_after_spawn(os.kill)):
            yield


def fixture_cli(script):
    """Run an owned Python fixture through the same batch path as Windows tools."""
    if not pc.IS_WINDOWS:
        return script
    shim = script.with_name(script.name + '.cmd')
    shim.write_bytes(f'@echo off\r\n"{sys.executable}" -X utf8 "%~dp0{script.name}" %*\r\n'.encode())
    return shim


def codex_fixture(script, answer, body=''):
    script.write_text('#!' + sys.executable + '\n'
                      'import os, sys, time\nfrom pathlib import Path\n'
                      'def arg(key): return sys.argv[sys.argv.index(key) + 1]\n'
                      'prompt = sys.stdin.buffer.read()\n' + body + '\n'
                      f'Path(arg("-o")).write_text({answer!r}, encoding="utf-8")\n', encoding='utf-8')
    script.chmod(0o755)
    return fixture_cli(script)


def directory_link(link, target):
    if pc.IS_WINDOWS:
        subprocess.run([os.environ['COMSPEC'], '/d', '/c', 'mklink', '/J', str(link), str(target)],
                       check=True, stdout=subprocess.PIPE)
    else:
        link.symlink_to(target, target_is_directory=True)


def file_link(link, target):
    try:
        link.symlink_to(target)
    except OSError as exc:
        if getattr(exc, 'winerror', None) == 1314:
            raise unittest.SkipTest('file symlink privilege unavailable') from exc
        raise


def cli_settings(args):
    value = args[args.index('--settings') + 1]
    return json.loads(Path(value).read_bytes() if pc.IS_WINDOWS else value)


def run_job(name, args):
    """Exercise real dispatch, worker and receipt code in-process with fixture engines."""
    with mock.patch.object(jobs, '_launch_worker') as launch:
        started = server.execute(name, args)
    launch.assert_called_once()
    jid, data, payload, _ = launch.call_args.args
    jobs.atomic(jobs.job_path(jid), data)
    with mock.patch.dict(os.environ):
        jobs.worker(jid, payload, threading.Event())
    return {**started, **jobs.view(jobs.load(jid))}


def review_result(engine, args):
    """Exercise native review and tracker internals, including exceptions before compaction."""
    with jobs.active_sync_review(args['cwd'], engine) as tracker:
        result = jobs.run_review(jobs.prepare_review(engine, args), server.CONTRACT)
        tracker.finish(result)
        return result


class BridgeTests(unittest.TestCase):


    def _assert_failed_receipt_has_no_answer(self, result, kind):
        jid = 'f' * 32
        jobs.atomic(jobs.job_path(jid), dict(job_id=jid, status='running', recent_events=[]))
        worker_result = dict(result)
        worker_result['summary'] = worker_result.pop('answer')
        jobs._finish(jid, worker_result, 'failed', threading.Event())
        raw = jobs.job_path(jid).with_suffix('.result.json').read_text()
        receipt = json.loads(raw)
        self.assertEqual(receipt['summary'], '')
        self.assertEqual(receipt['error_kind'], kind)
        self.assertNotIn('FIXTURE_SECRET', raw)


    def _wave22_execute(self, engine, stdout='', stderr='', exit_code=1, timed_out=False):
        """Exercise real run_cli metadata without starting any CLI or inspecting host auth."""
        return mock.patch.object(runner, '_execute', return_value=(
            dict(ok=exit_code == 0 and not timed_out, exit_code=exit_code, timed_out=timed_out,
                 duration_ms=1), dict(stdout=stdout, stderr=stderr)))

    def _wave22_assert_safe_failure(self, result, kind):
        self.assertFalse(result['ok'])
        self.assertEqual(result['error_kind'], kind)
        self.assertNotIn('FIXTURE_SECRET', json.dumps(result))
        self.assertNotIn('FIXTURE_SECRET', Path(result['log_path']).read_text())
        self.assertEqual(jobs.compact_result(result)['error_kind'], kind)


    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='ai-bridge-unit-')
        self.root = Path(self.temp.name).resolve() if pc.IS_WINDOWS else Path(self.temp.name)
        clean_env = {'AI_BRIDGE_DEPTH': '0', 'AI_BRIDGE_STATE_DIR': str(self.root / 'state')}
        for key in ('AI_BRIDGE_CODEX_MODEL', 'AI_BRIDGE_AGY_MODEL', 'AI_BRIDGE_CLAUDE_MODEL',
                    'AI_BRIDGE_OPENCODE_MODEL', 'AI_BRIDGE_DEEPSEEK_MODEL',
                    'AI_BRIDGE_CODEX_EFFORT', 'AI_BRIDGE_AGY_EFFORT', 'AI_BRIDGE_CLAUDE_EFFORT',
                    'AI_BRIDGE_OPENCODE_EFFORT', 'AI_BRIDGE_DEEPSEEK_EFFORT',
                    'AI_BRIDGE_REQUIRED_PROCESS', 'AI_BRIDGE_WORKTREE_ROOT',
                    'AI_BRIDGE_CODEX_BIN', 'AI_BRIDGE_AGY_BIN', 'AI_BRIDGE_CLAUDE_BIN',
                    'AI_BRIDGE_OPENCODE_BIN', 'AI_BRIDGE_DEEPSEEK_BIN',
                    'AI_BRIDGE_CODEX_WRITE_NETWORK',
                    'AI_BRIDGE_ALLOW_UNSANDBOXED_WRITE', 'AI_BRIDGE_ALLOW_OPENCODE_APP_POLICY',
                    'AI_BRIDGE_OPENCODE_OMIT_STANDALONE',
                    'AI_BRIDGE_MAX_CONCURRENT_JOBS', 'AI_BRIDGE_JOB_ID',
                    'AI_BRIDGE_DEEPSEEK_READONLY_PROFILE', 'AI_BRIDGE_DEEPSEEK_WRITE_PROFILE',
                    'AI_BRIDGE_ALLOW_FULL_ACCESS', 'AI_BRIDGE_FULL_ACCESS_PASS_ENV',
                    'SSH_AUTH_SOCK', 'SSH_AGENT_PID'):
            clean_env[key] = ''
        if pc.IS_WINDOWS:
            # Isolate Git for Windows from host autocrlf, hooks and user config.
            clean_env.update(GIT_CONFIG_NOSYSTEM='1', GIT_CONFIG_GLOBAL=pc.DEVNULL_PATH)
        self.env = mock.patch.dict(os.environ, clean_env, clear=False)
        self.env.start()
        for key in clean_env:
            if key not in ('AI_BRIDGE_DEPTH', 'AI_BRIDGE_STATE_DIR', 'GIT_CONFIG_NOSYSTEM', 'GIT_CONFIG_GLOBAL'):
                os.environ.pop(key, None)
        # The environment names the base. A fresh stdio server uses its versioned child.
        state = pc.default_state_dir()
        self.patches = [mock.patch.object(runner, 'STATE', state),
                        mock.patch.object(worktree, 'STATE', state)]
        for patch in self.patches:
            patch.start()

    def tearDown(self):
        self.doCleanups()
        for patch in reversed(self.patches):
            patch.stop()
        self.env.stop()
        self.temp.cleanup()

    def repo(self, name='repo'):
        repo = self.root / name
        repo.mkdir()
        def git(*args):
            return subprocess.check_output(['git', '-C', str(repo)] + list(args), stderr=subprocess.STDOUT, text=True).strip()
        git('init')
        git('checkout', '-b', 'main')
        git('config', 'user.email', 'test@localhost')
        git('config', 'user.name', 'Bridge Test')
        (repo / '.gitignore').write_text('ignored/\n')
        (repo / 'original.txt').write_bytes(b'main unchanged\n')
        git('add', '.')
        git('commit', '-m', 'base')
        return repo, git

    def handshake(self, mode='both', version='2025-11-25'):
        sink = io.BytesIO()
        s = server.Server(mode, server.Transport(io.BytesIO(), sink))
        s.dispatch({'jsonrpc': '2.0', 'id': 1, 'method': 'initialize', 'params': {'protocolVersion': version}})
        s.dispatch({'jsonrpc': '2.0', 'method': 'notifications/initialized'})
        return s, sink

    def test_handshake_current_both_versions(self):
        for version in ('2025-11-25', '2025-06-18'):
            s, sink = self.handshake(version=version)
            self.assertEqual(json.loads(sink.getvalue())['result']['protocolVersion'], version)
            self.assertEqual(json.loads(sink.getvalue())['result']['serverInfo']['version'], '1.14.0')
            self.assertTrue(s.ready)


    def test_progress_and_pause_markers_are_forwarded_in_both_environments(self):
        markers = {'AI_BRIDGE_PROGRESS_FILE': '/tmp/fixture.progress',
                   'AI_BRIDGE_PAUSE_FILE': '/tmp/fixture.pause'}
        with mock.patch.dict(os.environ, markers, clear=True):
            self.assertEqual(runner.full_access_env_extra(), markers)
            for engine in runner.ENGINES:
                with self.subTest(engine=engine):
                    env = runner.minimal_env(1, engine=engine)
                    for name, value in markers.items():
                        self.assertEqual(env[name], value)

    def _approve(self, repo, rec, digest, note='GO: full review, no P0/P1'):
        return server.execute('candidate_approve', {'repo_path': str(repo), 'worktree_path': rec['worktree_path'],
                                                    'expected_digest': digest, 'note': note})


    def test_fresh_dispatch_during_active_landing_requires_exact_base_sha(self):
        repo, git = self.repo()
        root = str(repo.resolve())
        old = git('rev-parse', 'HEAD')
        tree = git('write-tree')
        base = git('commit-tree', tree, '-p', old, '-m', 'B0')
        git('update-ref', 'HEAD', base, old)
        next_head = git('commit-tree', tree, '-p', base, '-m', 'M1')
        linked = str(self.root.resolve() / 'linked')
        git('worktree', 'add', '--detach', linked, base)
        jid = 'b' * 32
        primary = dict(job_id=jid, mode='land', status='running', repo_path=root,
                       worktree_path=root, base_sha=base, worker_pid=12345, recent_events=[])
        jobs.atomic(jobs.job_path(jid), primary)
        args = dict(repo_path=root, worktree_root=str(repo / 'ignored'), prompt='backfill')
        with mock.patch.object(jobs, 'worker_state', return_value='alive'), \
                mock.patch.dict(os.environ, AI_BRIDGE_ALLOW_FULL_ACCESS='1'), \
                mock.patch.object(jobs, '_launch_worker') as launch:
            for ref in (None, 'HEAD', 'main', next_head, old, base[:12]):
                with self.subTest(ref=ref), self.assertRaisesRegex(runner.BridgeError, 'explicit 40-char base_ref'):
                    jobs.start('codex', args if ref is None else dict(args, base_ref=ref), '')
            with self.assertRaisesRegex(runner.BridgeError, 'explicit 40-char base_ref'):
                jobs.start('codex', dict(args, repo_path=linked), '')
            for kind in ('landing', 'verify'):
                with self.subTest(kind=kind), self.assertRaisesRegex(runner.BridgeError, 'host job ' + jid):
                    jobs.start_land('codex', dict(repo_path=linked, prompt='host', run_kind=kind), '')
            git('update-ref', 'HEAD', next_head, base)
            exact = dict(args, base_ref=base)
            self.assertEqual(jobs.start('codex', exact, '')['base_sha'], base)
            self.assertEqual(jobs.start('codex', dict(args, base_ref=base.upper()), '')['base_sha'], base)
            self.assertEqual(launch.call_count, 2)
            jobs.update(jid, status='unsettled')
            with self.assertRaisesRegex(runner.BridgeError, jid + ' is unsettled'):
                jobs.start('codex', exact, '')

            jobs.update(jid, status='done')
            jobs.start_land('codex', dict(repo_path=linked, prompt='verify', run_kind='verify'), '')
            host_id, data, payload, _ = launch.call_args.args
            self.assertEqual(data['git_common_dir'], str(repo.resolve() / '.git'))
            jobs.atomic(jobs.job_path(host_id), dict(data, worker_pid=12345))
            jobs.atomic(jobs.job_path(jid), primary)
            with mock.patch.object(runner, 'run_engine') as engine, \
                    mock.patch.object(jobs, 'cli_group_state', return_value='dead'):
                jobs.land_worker(host_id, payload, threading.Event())
                engine.assert_not_called()
                self.assertIn('host job ' + jid, jobs.view(jobs.load(host_id))['error'])

            second = 'a' * 32
            jobs.atomic(jobs.job_path(second), dict(data, job_id=second, worker_pid=12345,
                                                    mode='land', run_kind='landing'))
            with self.assertRaisesRegex(runner.BridgeError, 'multiple active or unsettled host jobs.*' + second + ', ' + jid):
                jobs.start('codex', exact, '')
            jobs.update(jid, status='done')
            git('worktree', 'remove', linked)
            with self.assertRaisesRegex(runner.BridgeError, 'explicit 40-char base_ref'):
                jobs.start('codex', args, '')

            other, _ = self.repo('independent')
            independent = dict(repo_path=str(other.resolve()), worktree_root=str(other / 'ignored'), prompt='new')
            jobs.update(second, status='unsettled')
            fresh = jobs.start('codex', independent, '')
            self.assertTrue(worktree.cleanup(str(other), fresh['worktree_path'], fresh['branch_name'])['cleaned'])
            legacy = jobs.load(second)
            blocked = str(repo.resolve() / 'original.txt' / 'child')
            jobs.update(second, repo_path=blocked)
            with self.subTest(durable=True):
                self.assertEqual(jobs.active_host_job_for_repo(other), (None, None))
            legacy.pop('git_common_dir')
            nested = repo.resolve() / 'former-checkout'
            nested.mkdir()  # Without its .git marker, Git would discover the enclosing repo.
            for path in (linked, str(nested), blocked):
                jobs.atomic(jobs.job_path(second), dict(legacy, repo_path=path))
                with self.subTest(legacy=path), self.assertRaisesRegex(
                        runner.BridgeError, 'unable to verify repository identity.*' + second):
                    jobs.start('codex', independent, '')

    def test_worktree_full_lifecycle_main_unchanged(self):
        repo, git = self.repo()
        before = git('status', '--porcelain')
        inv = git('worktree', 'list', '--porcelain')
        record = worktree.create(str(repo), worktree_root=str(repo / 'ignored'))
        path = Path(record['worktree_path'])
        (path / 'original.txt').write_text('changed\n')
        (path / 'new.txt').write_text('new\n')
        worktree.git(str(path), 'add', '.')
        worktree.git(str(path), 'commit', '-m', 'isolated change')
        (path / 'pending.txt').write_text('untracked\n')
        stats = worktree.stats(record)
        self.assertEqual(len(stats['commits']), 1)
        self.assertIn('original.txt', stats['diff_stat'])
        self.assertIn('pending.txt', stats['status_short'])
        self.assertTrue(worktree.cleanup(str(repo), str(path), record['branch_name'])['cleaned'])
        self.assertFalse(path.exists())
        self.assertEqual(git('status', '--porcelain'), before)
        self.assertEqual(git('worktree', 'list', '--porcelain'), inv)
        self.assertEqual(git('branch', '--list', record['branch_name']), '')
        self.assertTrue(worktree.cleanup(str(repo), str(path), record['branch_name'])['already_clean'])


    def assert_stopped(self, pid):
        if pc.IS_WINDOWS:
            deadline = time.monotonic() + 3
            while jobs.pid_alive(pid) and time.monotonic() < deadline:
                time.sleep(.05)
            self.assertEqual(pc.process_identity(pid)[0], 'dead')
            return
        state = subprocess.run(['ps', '-o', 'stat=', '-p', str(pid)], text=True, stdout=subprocess.PIPE).stdout.strip()
        self.assertTrue(not state or state.startswith('Z'), state)


    def test_content_digest_invariant_across_staging_and_commit(self):
        repo, git = self.repo()
        for name in ('executable', 'deleted', 'file_to_dir'):
            (repo / name).write_bytes(b'base\x00bytes')
        (repo / 'dir_to_file').mkdir()
        (repo / 'dir_to_file' / 'old.txt').write_text('old')
        git('add', '.')
        git('commit', '-m', 'digest fixtures')
        base = git('rev-parse', 'HEAD')
        clean = worktree.content_digest(str(repo), base)
        (repo / 'original.txt').write_bytes(b'modified\x00bytes')
        (repo / 'new.txt').write_bytes(b'new\xffbytes')
        if pc.IS_WINDOWS:
            git('update-index', '--chmod=+x', 'executable')
        else:
            (repo / 'executable').chmod(0o755)
            (repo / 'symlink').symlink_to('new.txt')
        (repo / 'deleted').unlink()
        (repo / 'file_to_dir').unlink()
        (repo / 'file_to_dir').mkdir()
        (repo / 'file_to_dir' / 'child.txt').write_text('child')
        (repo / 'dir_to_file' / 'old.txt').unlink()
        (repo / 'dir_to_file').rmdir()
        (repo / 'dir_to_file').write_text('replacement')
        expected = worktree.content_digest(str(repo), base)
        self.assertNotEqual(expected, clean)
        first = worktree.candidate_digest(str(repo), ref=base)
        self.assertEqual(first['content_digest'], expected)
        self.assertEqual(worktree.candidate_digest(str(repo), target='uncommitted')['content_digest'], expected)
        # Every final path (including both sides of file/directory replacements) affects the digest.
        for name in ('original.txt', 'new.txt', 'executable', 'dir_to_file', 'file_to_dir/child.txt'):
            with self.subTest(path=name):
                path = repo / name
                original = path.read_bytes()
                path.write_bytes(original + b'changed')
                self.assertNotEqual(worktree.content_digest(str(repo), base), expected)
                path.write_bytes(original)
        if not pc.IS_WINDOWS:
            (repo / 'symlink').unlink()
            (repo / 'symlink').symlink_to('original.txt')
            self.assertNotEqual(worktree.content_digest(str(repo), base), expected)
            (repo / 'symlink').unlink()
            (repo / 'symlink').symlink_to('new.txt')
        (repo / 'deleted').write_bytes(b'base\x00bytes')
        self.assertNotEqual(worktree.content_digest(str(repo), base), expected)
        (repo / 'deleted').unlink()
        git('add', '-A')
        staged = worktree.candidate_digest(str(repo), ref=base)
        self.assertEqual(staged['content_digest'], expected)
        self.assertNotEqual(staged['candidate_digest'], first['candidate_digest'])
        git('commit', '-m', 'all final content changes')
        committed = worktree.candidate_digest(str(repo), ref=base)
        self.assertEqual(committed['content_digest'], expected)
        self.assertNotEqual(committed['candidate_digest'], staged['candidate_digest'])
        commit_only = worktree.candidate_digest(str(repo), target='commit', ref='HEAD')
        self.assertEqual(set(commit_only), {'candidate_digest', 'candidate_scope', 'candidate_commit_sha'})


if __name__ == '__main__':
    unittest.main(verbosity=2)
