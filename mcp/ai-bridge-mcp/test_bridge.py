"""Real stdio, process-group, Git lifecycle tests; model calls are mocked in unit tests."""
import contextlib
import io
import json
import os
from pathlib import Path
import shutil
import stat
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
import state_inspect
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
    return jobs.run_review(jobs.prepare_review(engine, args), server.CONTRACT)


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
        if state_inspect.local_execution_scope() is None:
            scope = dict(platform='darwin', machine_scope='a' * 64, boot_scope='b' * 64)
            self.patches.append(mock.patch.object(state_inspect, 'local_execution_scope', return_value=scope))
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
            self.assertEqual(json.loads(sink.getvalue())['result']['serverInfo']['version'], '2.1.4')
            self.assertTrue(s.ready)

    def test_contracts_are_single_line_and_strip_cleanly(self):
        for name, contract in vars(server).items():
            if name.endswith('CONTRACT'):
                with self.subTest(name=name):
                    self.assertNotIn('\n', contract)
                    self.assertNotIn('{', contract)
                    self.assertNotIn('}', contract)
        for contract in (server.CONTRACT, server.REVIEW_PRIMARY_CONTRACT, server.REVIEW_DELTA_CONTRACT,
                         server.LAND_CONTRACT, server.VERIFY_CONTRACT):
            with self.subTest(prefix=contract[:30]):
                cleaned = runner._strip_contract_spans(contract.rstrip() + '\nfixture diagnostic')
                self.assertEqual(cleaned, '\nfixture diagnostic')
        assembled = jobs._land_prompt(server.LAND_CONTRACT, 'run gates', [], [], '/tmp/r', 'main',
                                      required=[], lock_reason='managed')
        stripped = runner._strip_contract_spans(assembled + '\nreal gate failure')
        self.assertIn('real gate failure', stripped)
        self.assertNotIn('FULL-ACCESS HOST LANDING', stripped)

    def test_progress_active_commands_and_dead_job_settlement(self):
        import watch
        events = []
        meta_calls = []

        def emit(phase, label):
            events.append((phase, label))

        def meta(**fields):
            meta_calls.append(fields)

        times = iter([100.0, 105.0, 110.0, 115.0, 120.0])
        with mock.patch.object(jobs.time, 'time', side_effect=times):
            progress = jobs.Progress(emit, meta)
            # Command start sets active telemetry; interleaved reasoning & updated do not clear or rewrite metadata.
            progress.event({'type': 'item.started', 'item': {'id': 'c1', 'type': 'command_execution', 'command': 'go test ./...'}})
            self.assertEqual(meta_calls[-1], {'command_category': 'go', 'command_started_epoch': 100.0})
            before = len(meta_calls)
            progress.event({'type': 'item.started', 'item': {'id': 'r1', 'type': 'reasoning'}})
            progress.event({'type': 'item.updated', 'item': {'id': 'c1', 'type': 'command_execution'}})
            progress.event({'type': 'item.completed', 'item': {'id': 'r1', 'type': 'reasoning'}})
            self.assertEqual(len(meta_calls), before)
            # Parallel second command supersedes display; its completion restores c1's original start epoch.
            progress.event({'type': 'item.started', 'item': {'id': 'c2', 'type': 'command_execution', 'command': 'git status'}})
            self.assertEqual(meta_calls[-1], {'command_category': 'git', 'command_started_epoch': 105.0})
            progress.event({'type': 'item.completed', 'item': {'id': 'c2', 'type': 'command_execution'}})
            self.assertEqual(meta_calls[-1], {'command_category': 'go', 'command_started_epoch': 100.0})
            # Anonymous completion when multiple named commands exist does not guess; when one exists it clears.
            progress.event({'type': 'item.started', 'item': {'id': 'c3', 'type': 'command_execution', 'command': 'pytest -q'}})
            self.assertEqual(meta_calls[-1], {'command_category': 'test', 'command_started_epoch': 110.0})
            count_before_anon = len(meta_calls)
            progress.event({'type': 'item.completed', 'item': {'type': 'command_execution'}})
            self.assertEqual(len(meta_calls), count_before_anon)
            progress.event({'type': 'item.completed', 'item': {'id': 'c3', 'type': 'command_execution'}})
            self.assertEqual(meta_calls[-1], {'command_category': 'go', 'command_started_epoch': 100.0})
            progress.event({'type': 'item.completed', 'item': {'type': 'command_execution'}})
            self.assertEqual(meta_calls[-1], {'command_category': None, 'command_started_epoch': None})
            # Anonymous start/finish works cleanly.
            progress.event({'type': 'item.started', 'item': {'type': 'command_execution', 'command': 'python3 -m unittest'}})
            self.assertEqual(meta_calls[-1], {'command_category': 'python', 'command_started_epoch': 115.0})
            progress.event({'type': 'item.completed', 'item': {'type': 'command_execution'}})
            self.assertEqual(meta_calls[-1], {'command_category': None, 'command_started_epoch': None})
            # Oversized item.completed (>65536B) discarded by decoder is still cleared on turn.completed.
            progress.event({'type': 'item.started', 'item': {'id': 'c4', 'type': 'command_execution', 'command': 'make all'}})
            self.assertEqual(meta_calls[-1], {'command_category': 'build', 'command_started_epoch': 120.0})
            oversized = json.dumps({'type': 'item.completed', 'item': {'id': 'c4', 'type': 'command_execution', 'output': 'x' * 70000}}).encode() + b'\n'
            progress(oversized)
            self.assertEqual(meta_calls[-1]['command_category'], 'build')
            progress(b'{"type":"turn.completed"}\n')
            self.assertEqual(meta_calls[-1], {'command_category': None, 'command_started_epoch': None})

        # Abnormal termination via _settle_dead_job clears stale command tags so watch never displays [cmd:...].
        dead = {
            'job_id': 'a' * 32, 'engine': 'codex', 'mode': 'task', 'status': 'running', 'phase': 'command',
            'command_category': 'go', 'command_started_epoch': 100.0, 'launch_pending': False,
        }
        jobs._settle_dead_job(dead, 'failed')
        self.assertEqual(dead['status'], 'failed')
        self.assertIsNone(dead['command_category'])
        self.assertIsNone(dead['command_started_epoch'])
        self.assertNotIn('[cmd:', watch.heartbeat(dead))


    def test_preflight_aggregates_errors_without_consuming_handshake(self):
        repo, _ = self.repo()
        bridge, sink = self.handshake()
        handshake = bridge._pending_handshake
        state = runner.private_dir(runner.STATE)
        # Wrong object types fail on all platforms, even for an otherwise private state root.
        bad = [state / 'logs', state / 'runtime', state / 'jobs' / 'by-repo', repo / 'ignored']
        runner.private_dir(state / 'jobs')
        for path in bad:
            path.touch()
        args = dict(repo_path=str(repo), worktree_root=str(repo / 'ignored'), prompt='task')
        before = set(self.root.rglob('*'))
        with mock.patch.object(runner, 'metadata') as metadata, mock.patch.object(worktree, 'create') as create:
            bridge.call(2, 'codex_write', args, threading.Event())
            metadata.assert_not_called()
            create.assert_not_called()
            other, failure = self.handshake()
        self.assertFalse(other.initialized)
        diagnostic = json.loads(failure.getvalue())['error']
        self.assertEqual(diagnostic['code'], -32000)
        self.assertIn('doctor.py --check-env', diagnostic['message'])
        reply = json.loads(sink.getvalue().splitlines()[-1])['result']
        data = json.loads(reply['content'][0]['text'])
        self.assertEqual((data['ok'], data['job_started'], data['error_code']), (False, False, 'state_preflight_failed'))
        for path in bad:
            self.assertIn(path.resolve(), {Path(r['path']).resolve() for r in data['invalid_dirs']})
        self.assertIs(bridge._pending_handshake, handshake)
        self.assertEqual(set(self.root.rglob('*')), before)

    @unittest.skipIf(pc.IS_WINDOWS, 'POSIX sticky temporary directory')
    def test_first_write_under_shared_tmp_requires_sticky_parent(self):
        repo, _ = self.repo()
        parent = self.root.resolve() / 'shared'
        parent.mkdir()
        tmp_root = parent / 'uid-root'
        args = dict(repo_path=str(repo), prompt='task')
        with mock.patch.object(worktree, 'uid_tmp_root', return_value=tmp_root), \
                mock.patch.object(jobs, '_launch_worker') as launch:
            parent.chmod(0o777)
            with self.assertRaises(runner.StatePreflightError) as failed:
                jobs.start('codex', args, '')
            self.assertIn(str(parent), {row['path'] for row in failed.exception.invalid_dirs})
            self.assertFalse(tmp_root.exists())
            self.assertFalse(runner.STATE.exists())
            parent.chmod(0o1777)
            nested = parent / 'other-uid-root' / 'a' / 'b'
            with mock.patch.object(worktree, 'uid_tmp_root', return_value=nested.parents[1]):
                jobs.start('codex', dict(args, worktree_root=str(nested)), '')
                self.assertEqual(nested.stat().st_mode & 0o7777, 0o700)
                nested.parent.chmod(0o755)
                with self.assertRaises(runner.StatePreflightError):
                    jobs.start('codex', dict(args, worktree_root=str(nested)), '')
            started = jobs.start('codex', args, '')
            self.assertEqual(Path(started['worktree_path']).parent, tmp_root)
            self.assertEqual(tmp_root.stat().st_mode & 0o7777, 0o700)
            tmp_root.chmod(0o755)
            with self.assertRaises(runner.StatePreflightError):
                jobs.start('codex', args, '')
            self.assertEqual(launch.call_count, 2)

    @unittest.skipIf(pc.IS_WINDOWS, 'POSIX directory permissions')
    def test_operator_root_preflight_preserves_state_and_handshake(self):
        repo, _ = self.repo()
        bridge, sink = self.handshake()
        pending = bridge._pending_handshake
        root = self.root.resolve() / 'operator'
        root.mkdir()
        args = dict(repo_path=str(repo), prompt='task')
        with mock.patch.object(runner, 'metadata') as metadata, \
                mock.patch.object(jobs, 'dispatch_locked', side_effect=AssertionError) as dispatch:
            for mode in (0o775, 0o777):
                root.chmod(mode)
                bad = {root}
                if mode == 0o777:
                    logs = runner.private_dir(runner.STATE) / 'logs'
                    logs.touch()
                    bad.add(logs.resolve())
                before = set(self.root.rglob('*'))
                with mock.patch.dict(os.environ, AI_BRIDGE_WORKTREE_ROOT=str(root)):
                    bridge.call(2, 'codex_write', args, threading.Event())
                reply = json.loads(sink.getvalue().splitlines()[-1])['result']
                data = json.loads(reply['content'][0]['text'])
                self.assertEqual((data['ok'], data.get('job_started'), data.get('error_code')),
                                 (False, False, 'state_preflight_failed'))
                self.assertEqual(bad, {Path(row['path']).resolve() for row in data['invalid_dirs']})
                self.assertEqual(set(self.root.rglob('*')), before)
            bridge.call(3, 'codex_write', dict(args, worktree_root='relative'), threading.Event())
            reply = json.loads(sink.getvalue().splitlines()[-1])['result']
            self.assertIn('absolute', json.loads(reply['content'][0]['text'])['error'])
            dispatch.assert_not_called()
            metadata.assert_not_called()
            self.assertIs(bridge._pending_handshake, pending)

    def test_read_only_root_planning_and_failed_preparation(self):
        repo, _ = self.repo()
        with mock.patch.object(worktree, '_private_dir', side_effect=AssertionError), \
                mock.patch.object(tempfile, 'gettempdir', side_effect=AssertionError), \
                mock.patch.object(tempfile, 'tempdir', None), \
                mock.patch.dict(os.environ, TMPDIR=str(self.root)):
            plan = worktree.plan_worktree_roots(str(repo))
            self.assertIn(plan.root, plan.private_dirs)
            self.assertFalse(plan.root.exists())
        args = dict(repo_path=str(repo), prompt='task', worktree_root=str(repo / 'ignored'))
        with mock.patch.object(runner, '_execute', return_value=(dict(ok=False, error='prep failed'), {})), \
                mock.patch.object(runner, 'run_engine', side_effect=AssertionError), \
                mock.patch.object(jobs, 'cli_group_state', return_value='dead'):
            row = run_job('codex_write', args)
        self.assertEqual(row['status'], 'failed')
        self.assertIs(row['model_launch_entered'], False)
        result = worktree.read_state_json(jobs.job_path(row['job_id']).with_suffix('.result.json'))
        self.assertIs(result['model_launch_entered'], False)
        self.assertFalse(jobs._result_self_consistent(dict(result, model_launch_entered=1)))

    def test_fresh_launch_failure_boundaries(self):
        repo, git = self.repo()
        args = dict(repo_path=str(repo), prompt='task', worktree_root=str(repo / 'ignored'))
        inventory = git('worktree', 'list', '--porcelain')
        real_popen = subprocess.Popen
        for boundary, stage in [('prompt', 'pre_publish'), ('receipt', 'pre_publish'),
                                ('env', 'spawn_failed_settled'), ('spawn', 'spawn_failed_settled'),
                                ('index', 'ambiguous_or_published')]:
            failure = OSError('fixture')
            def spawn(argv, *a, **kw):
                if '--worker' not in argv:
                    return real_popen(argv, *a, **kw)
                if boundary == 'spawn':
                    raise failure
                return mock.Mock(pid=999999)
            with self.subTest(boundary=boundary), contextlib.ExitStack() as stack:
                stack.enter_context(mock.patch.object(subprocess, 'Popen', side_effect=spawn))
                stack.enter_context(mock.patch.object(jobs, 'identity', return_value='fixture'))
                if boundary != 'spawn':
                    target = dict(prompt='_write_prompt', receipt='atomic', env='worker_env', index='record_recent')
                    stack.enter_context(mock.patch.object(jobs, target[boundary], side_effect=failure))
                with self.assertRaises(runner.BridgeError) as raised:
                    jobs.start('codex', args, '')
                self.assertEqual(raised.exception.launch_stage, stage)
                self.assertIs(raised.exception.origin_error, failure)
                self.assertIs(raised.exception.__cause__, failure)
                if boundary != 'index':
                    self.assertEqual(git('worktree', 'list', '--porcelain'), inventory)
                    self.assertFalse(git('branch', '--list', 'ai-bridge/*'))
                else:
                    self.assertNotEqual(git('worktree', 'list', '--porcelain'), inventory)
                    receipts = [jobs.load(p.stem) for p in jobs.directory().glob('*.json')]
                    self.assertEqual([r['status'] for r in receipts].count('running'), 1)
                    self.assertTrue(all(r['model_launch_entered'] is False for r in receipts))

    def test_failed_settlement_preserves_unconfirmed_receipt_and_worktree(self):
        repo, _ = self.repo()
        args = dict(repo_path=str(repo), prompt='task', worktree_root=str(repo / 'ignored'))
        with mock.patch.object(jobs, 'worker_env', side_effect=OSError('environment')), \
                mock.patch.object(jobs, '_settle_launch_failure', side_effect=OSError('settlement')), \
                self.assertRaises(runner.BridgeError) as failed:
            jobs.start('codex', args, '')
        self.assertEqual(failed.exception.launch_stage, 'ambiguous_or_published')
        receipt, = jobs.directory().glob('*.json')
        row = jobs.load(receipt.stem)
        self.assertTrue(Path(row['worktree_path']).is_dir())
        self.assertEqual(worktree._read_manifest_file(worktree.manifest_path(row['worktree_path']))['state'], 'active')

    def test_unused_rollback_preserves_git_only_changes(self):
        repo, git = self.repo()
        for kind in ('ref', 'index'):
            with self.subTest(kind=kind), jobs.dispatch_locked():
                record = worktree.create(str(repo), worktree_root=str(repo / 'ignored'), checkout=False)
                path = Path(record['worktree_path'])
                if kind == 'ref':
                    ref = worktree.SNAPSHOT_REF_PREFIX + record['run_id'] + '/1'
                    git('update-ref', ref, 'HEAD')
                else:
                    blob = git('rev-parse', 'HEAD:original.txt')
                    worktree.git(path, 'update-index', '--add', '--cacheinfo', '100644', blob, 'staged')
                self.assertEqual([p.name for p in path.iterdir()], ['.git'])
                with self.assertRaises(runner.BridgeError):
                    worktree._rollback_unused_allocation_locked(str(repo.resolve()), record)
                self.assertEqual(worktree._read_manifest_file(worktree.manifest_path(path)), record)
                self.assertEqual(worktree.git(path, 'rev-parse', ref if kind == 'ref' else ':staged'),
                                 record['base_sha'] if kind == 'ref' else blob)

    def test_creation_rollback_and_interrupted_removal(self):
        repo, git = self.repo()
        root = str(repo / 'ignored')
        replace = worktree._atomic_replace_manifest
        def fail_publish(mp, record):
            if record['state'] == 'active' and not record.get('allocation_unused_rollback_pending'):
                raise OSError('publish')
            replace(mp, record)
        with mock.patch.object(worktree, '_atomic_replace_manifest', side_effect=fail_publish):
            with self.assertRaisesRegex(OSError, 'publish'):
                worktree.create(str(repo), worktree_root=root)
        self.assertFalse(git('branch', '--list', 'ai-bridge/*'))
        with jobs.dispatch_locked(), mock.patch.object(worktree, '_atomic_replace_manifest', side_effect=fail_publish):
            with self.assertRaisesRegex(OSError, 'publish'):
                worktree.create(str(repo), worktree_root=root, checkout=False, active_host_present=True)
        path, = Path(root).glob('ai-bridge-*')
        mp = worktree.manifest_path(path.resolve())
        rec = worktree._read_manifest_file(mp)
        self.assertEqual((rec['state'], rec['status']), ('active', 'idle'))
        self.assertTrue(rec['allocation_unused_rollback_pending'])
        cleanup = (str(repo), str(path), rec['branch_name'])
        unexpected = path / 'keep'
        unexpected.write_bytes(b'changed')
        with self.assertRaisesRegex(runner.BridgeError, 'unexpected files'):
            worktree.cleanup(*cleanup)
        self.assertEqual(unexpected.read_bytes(), b'changed')
        unexpected.rename(self.root / 'saved')
        with mock.patch.object(worktree, '_delete_cleanup_branch', side_effect=OSError('interrupted')):
            with self.assertRaisesRegex(OSError, 'interrupted'):
                worktree.cleanup(*cleanup)
        self.assertFalse(path.exists())
        self.assertEqual(worktree._read_manifest_file(mp)['state'], 'removing')
        self.assertTrue(worktree.cleanup(*cleanup)['cleaned'])
        self.assertFalse(git('branch', '--list', rec['branch_name']))
        self.assertNotIn('allocation_unused_rollback_pending', worktree._read_manifest_file(mp))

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

    def test_full_access_env_gated_to_host_and_linux_canonical_runtime(self):
        base = {'AI_BRIDGE_ALLOW_FULL_ACCESS': '1', 'AI_BRIDGE_FULL_ACCESS_PASS_ENV': 'CUSTOM_PASS',
                'CUSTOM_PASS': 'ok', 'SSH_AUTH_SOCK': '/tmp/agent.sock'}
        with mock.patch.dict(os.environ, base, clear=True):
            worker = jobs.worker_env('codex', host=False)
            for key in ('AI_BRIDGE_ALLOW_FULL_ACCESS', 'AI_BRIDGE_FULL_ACCESS_PASS_ENV',
                        'CUSTOM_PASS', 'SSH_AUTH_SOCK'):
                self.assertNotIn(key, worker)
            host = jobs.worker_env('codex', host=True)
            for key, value in base.items():
                self.assertEqual(host[key], value)
        if pc.IS_WINDOWS:
            return
        uid = os.getuid()
        canon_dir = f'/run/user/{uid}'
        canon_bus = f'unix:path={canon_dir}/bus'
        good_dir_st = os.stat_result((stat.S_IFDIR | 0o700, 1, 1, 2, uid, 0, 0, 0, 0, 0))
        good_sock_st = os.stat_result((stat.S_IFSOCK | 0o666, 2, 1, 1, uid, 0, 0, 0, 0, 0))

        class _FakePin:
            fd = 99

            def __init__(self, sock_st):
                self._sock_st = sock_st

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def lstat(self, name):
                assert name == 'bus'
                return self._sock_st

        with mock.patch.object(runner.sys, 'platform', 'linux'), \
                mock.patch.object(runner.state_inspect, 'inspect_path', return_value={'outcome': 'ok'}), \
                mock.patch.object(runner.os, 'fstat', return_value=good_dir_st), \
                mock.patch.object(runner.pc, 'open_pinned_dir', return_value=_FakePin(good_sock_st)):
            with mock.patch.dict(os.environ, {'XDG_RUNTIME_DIR': canon_dir,
                                              'DBUS_SESSION_BUS_ADDRESS': canon_bus}, clear=True):
                extra = runner.full_access_env_extra()
                self.assertEqual(extra, {'XDG_RUNTIME_DIR': canon_dir,
                                         'DBUS_SESSION_BUS_ADDRESS': canon_bus})
            # Non-canonical XDG_RUNTIME_DIR or non-canonical D-Bus address are never auto-forwarded.
            with mock.patch.dict(os.environ, {'XDG_RUNTIME_DIR': '/tmp/custom-xdg',
                                              'DBUS_SESSION_BUS_ADDRESS': canon_bus}, clear=True):
                self.assertEqual(runner.full_access_env_extra(), {})
            for bad_bus in (canon_bus + ',guid=1', f'unix:path={canon_dir}/other', 'tcp:host=127.0.0.1'):
                with mock.patch.dict(os.environ, {'XDG_RUNTIME_DIR': canon_dir,
                                                  'DBUS_SESSION_BUS_ADDRESS': bad_bus}, clear=True):
                    self.assertEqual(runner.full_access_env_extra(), {'XDG_RUNTIME_DIR': canon_dir})
            # Foreign-owned or non-socket bus is rejected.
            bad_sock = os.stat_result((stat.S_IFREG | 0o600, 2, 1, 1, uid, 0, 0, 0, 0, 0))
            with mock.patch.object(runner.pc, 'open_pinned_dir', return_value=_FakePin(bad_sock)), \
                    mock.patch.dict(os.environ, {'XDG_RUNTIME_DIR': canon_dir,
                                                 'DBUS_SESSION_BUS_ADDRESS': canon_bus}, clear=True):
                self.assertEqual(runner.full_access_env_extra(), {'XDG_RUNTIME_DIR': canon_dir})
            # TOCTOU: if pinned dir mode changed to 0755, fail closed on BOTH runtime vars.
            bad_dir = os.stat_result((stat.S_IFDIR | 0o755, 1, 1, 2, uid, 0, 0, 0, 0, 0))
            with mock.patch.object(runner.os, 'fstat', return_value=bad_dir), \
                    mock.patch.dict(os.environ, {'XDG_RUNTIME_DIR': canon_dir,
                                                 'DBUS_SESSION_BUS_ADDRESS': canon_bus}, clear=True):
                self.assertEqual(runner.full_access_env_extra(), {})
        with mock.patch.object(runner.sys, 'platform', 'linux'), \
                mock.patch.object(runner.state_inspect, 'inspect_path', return_value={'outcome': 'unsafe_permissions'}), \
                mock.patch.dict(os.environ, {'XDG_RUNTIME_DIR': canon_dir,
                                             'DBUS_SESSION_BUS_ADDRESS': canon_bus}, clear=True):
            self.assertEqual(runner.full_access_env_extra(), {})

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
                mock.patch.dict(os.environ, AI_BRIDGE_ALLOW_FULL_ACCESS='1', AI_BRIDGE_CODEX_BIN=sys.executable), \
                mock.patch.object(jobs, '_launch_worker') as launch:
            for ref in (None, 'HEAD', 'main', next_head, old, base[:12]):
                with self.subTest(ref=ref), self.assertRaisesRegex(runner.BridgeError, 'explicit 40-char base_ref'):
                    jobs.start('codex', args if ref is None else dict(args, base_ref=ref), '')
            with self.assertRaisesRegex(runner.BridgeError, 'explicit 40-char base_ref'):
                jobs.start('codex', dict(args, repo_path=linked, worktree_root=str(Path(linked) / 'ignored')), '')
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
            legacy = jobs.load(second)
            jobs.update(second, status='failed', launch_pending=True)
            with self.assertRaisesRegex(runner.BridgeError, 'corrupt or contradictory job receipt'):
                jobs.start('codex', exact, '')
            self.assertIsNone(jobs.active_host_job_for_repo(other)[0])
            jobs.atomic(jobs.job_path(second), legacy)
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

    def test_allowed_paths_validation_and_scope_boundary(self):
        repo, git = self.repo()
        (repo / 'src' / 'auth').mkdir(parents=True)
        (repo / 'src' / 'auth' / 'a.py').write_text('ok\n')
        git('add', '.')
        git('commit', '-m', 'add src/auth')

        for bad in ([], ['/abs/path'], ['../escape'], ['src/../etc'],
                    (['a:b'] if pc.IS_WINDOWS else ['a\\b']), ['bad\x00path'], ['line\nbreak']):
            with self.subTest(bad=bad), self.assertRaises(runner.BridgeError):
                worktree.normalize_allowed_paths(bad)
        self.assertEqual(worktree.normalize_allowed_paths(['./src/auth/', 'src/auth']), ['src/auth'])

        record = worktree.create(str(repo), allowed_paths=['./src/auth/'])
        wt = Path(record['worktree_path'])
        try:
            (wt / 'src' / 'auth' / 'a.py').write_text('updated\n')
            (wt / 'src' / 'auth' / 'new.py').write_text('new\n')
            st1 = worktree.stats(record)
            self.assertTrue(st1['scope_ok'])
            self.assertEqual(st1['out_of_scope_files'], [])
            self.assertEqual(st1['out_of_scope_count'], 0)
            self.assertEqual(st1['changed_files'], ['src/auth/a.py', 'src/auth/new.py'])

            # Sibling prefix bypass attempt (src/auth_evil) must be caught.
            (wt / 'src' / 'auth_evil').mkdir()
            (wt / 'src' / 'auth_evil' / 'x.py').write_text('oops\n')
            st2 = worktree.stats(record)
            self.assertFalse(st2['scope_ok'])
            self.assertEqual(st2['out_of_scope_files'], ['src/auth_evil/x.py'])
            self.assertEqual(st2['out_of_scope_count'], 1)
            (wt / 'src' / 'auth_evil' / 'x.py').unlink()

            # Out-of-scope git mv into allowed_paths must still flag original.txt (--no-renames).
            subprocess.run(['git', '-C', str(wt), 'mv', 'original.txt', 'src/auth/moved.txt'], check=True)
            st3 = worktree.stats(record)
            self.assertFalse(st3['scope_ok'])
            self.assertIn('original.txt', st3['out_of_scope_files'])
        finally:
            worktree.cleanup(str(repo), record['worktree_path'], record['branch_name'])

    def test_intermediate_symlink_worktree_root_and_dotdot_refused(self):
        repo, _ = self.repo()
        real_dir = repo / 'ignored' / 'real'
        real_dir.mkdir(parents=True)
        if not pc.IS_WINDOWS:
            real_dir.chmod(0o700)
        link = repo / 'ignored' / 'midlink'
        directory_link(link, real_dir)
        with self.assertRaises(runner.StatePreflightError):
            jobs.start('codex', dict(repo_path=str(repo), prompt='task', worktree_root=str(link / 'nested')), '')
        self.assertFalse(runner.STATE.exists())
        with self.assertRaises(runner.BridgeError):
            worktree.create(str(repo), worktree_root=str(link / 'nested'))
        with self.assertRaises(runner.BridgeError):
            worktree.create(str(repo), worktree_root=str(repo / 'ignored' / '..' / 'ignored'))
        record = worktree.create(str(repo), worktree_root=str(real_dir))
        wt_name = Path(record['worktree_path']).name
        with self.assertRaises(runner.BridgeError):
            worktree.cleanup(str(repo), str(link / wt_name), record['branch_name'])
        worktree.cleanup(str(repo), record['worktree_path'], record['branch_name'])

    def test_content_digest_rejects_symlink_parent_and_nested_git_replacement(self):
        repo, git = self.repo()
        (repo / 'parent').mkdir()
        (repo / 'parent' / 'tracked').write_text('tracked')
        git('add', '.')
        git('commit', '-m', 'parent fixture')
        base = git('rev-parse', 'HEAD')
        outside = self.root / 'outside'
        outside.mkdir()
        (outside / 'tracked').write_text('outside')
        (repo / 'parent' / 'tracked').unlink()
        (repo / 'parent').rmdir()
        directory_link(repo / 'parent', outside)
        with self.assertRaisesRegex(runner.BridgeError, 'symlink|junction'):
            worktree.content_digest(str(repo), base)
        if pc.IS_WINDOWS:
            (repo / 'parent').rmdir()
        else:
            (repo / 'parent').unlink()
        self.assertRegex(worktree.content_digest(str(repo), base), worktree.DIGEST_PATTERN)
        original_read = worktree._git_bytes
        with mock.patch.object(worktree, '_git_bytes') as read_git:
            def vanished(root, args, timeout=30):
                if args[:2] == ['ls-files', '--others']:
                    return b'absent/new\x00'
                return original_read(root, args, timeout=timeout)
            read_git.side_effect = vanished
            with self.assertRaises(runner.BridgeError):
                worktree.content_digest(str(repo), base)
        (repo / 'original.txt').unlink()
        (repo / 'original.txt').mkdir()
        (repo / 'original.txt' / '.git').write_text('gitdir: elsewhere')
        with self.assertRaisesRegex(runner.BridgeError,
                                    r'nested \.git directory/file' if pc.IS_WINDOWS else 'nested git repository unsupported'):
            worktree.content_digest(str(repo), base)

    def test_full_access_land_tool_hidden_unless_operator_opt_in(self):
        names = [t['name'] for t in server.tools_for('all')]
        self.assertFalse(any(n.endswith('_land_full_access') for n in names))
        self.assertNotIn('candidate_approve', names)
        repo, _ = self.repo()
        args = {'prompt': 'land', 'repo_path': str(repo), 'candidate_worktrees': [str(repo)],
                'expected_digests': ['sha256:' + '0' * 64]}
        with self.assertRaises(runner.BridgeError):
            server.execute('codex_land_full_access', args)
        with self.assertRaises(runner.BridgeError):
            server.execute('candidate_approve', {'repo_path': str(repo), 'worktree_path': str(repo),
                                                 'expected_digest': 'sha256:' + '0' * 64, 'note': 'GO'})
        s, sink = self.handshake('codex')
        sink.seek(0)
        sink.truncate()
        s.dispatch({'jsonrpc': '2.0', 'id': 9, 'method': 'tools/call',
                    'params': {'name': 'codex_land_full_access', 'arguments': args}})
        self.assertEqual(json.loads(sink.getvalue())['error']['code'], -32602)
        with mock.patch.dict(os.environ, {'AI_BRIDGE_ALLOW_FULL_ACCESS': 'true'}):
            self.assertFalse(any(t['name'].endswith('_land_full_access') for t in server.tools_for('all')))
        with mock.patch.dict(os.environ, {'AI_BRIDGE_ALLOW_FULL_ACCESS': '1'}):
            land = sorted(t['name'] for t in server.tools_for('all') if t['name'].endswith('_land_full_access'))
            self.assertEqual(land, ['agy_land_full_access', 'claude_land_full_access',
                                    'codex_land_full_access', 'opencode_land_full_access'])
            self.assertEqual([t['name'] for t in server.tools_for('deepseek') if 'land' in t['name']], [])
            self.assertNotIn('candidate_approve', [t['name'] for t in server.tools_for('deepseek')])
            for host_engine in ('codex', 'claude', 'agy', 'opencode'):
                tools = server.tools_for(host_engine)
                self.assertEqual(len(tools), 11)
                self.assertIn('candidate_approve', [t['name'] for t in tools])
                spec = next(t for t in tools if t['name'] == host_engine + '_land_full_access')
                self.assertTrue(spec['annotations']['openWorldHint'])
                self.assertTrue(spec['annotations']['destructiveHint'])
                self.assertIn('NO SANDBOX', spec['description'])

    def test_land_refuses_unowned_mismatched_unapproved_busy_and_out_of_scope_candidates(self):
        repo, _ = self.repo()
        rec = worktree.create(str(repo), allowed_paths=['./original.txt'])
        wt = Path(rec['worktree_path'])
        (wt / 'original.txt').write_text('candidate\n')
        digest = worktree.stats(rec)['candidate_digest']
        base = {'prompt': 'land', 'repo_path': str(repo), 'candidate_worktrees': [rec['worktree_path']],
                'expected_digests': [digest]}
        real_launch = jobs._launch_worker
        busy_id = 'd' * 32

        def wt_git(*args):
            subprocess.run(['git', '-C', str(wt)] + list(args), check=True,
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

        try:
            with mock.patch.dict(os.environ, {'AI_BRIDGE_ALLOW_FULL_ACCESS': '1'}), \
                 mock.patch.object(runner, 'resolve_binary', return_value=sys.executable), \
                 mock.patch.object(jobs, '_launch_worker') as launch:
                with self.assertRaises(runner.BridgeError) as ctx:
                    server.execute('codex_land_full_access', base)
                self.assertIn('approval', str(ctx.exception))
                with self.assertRaises(runner.BridgeError):
                    self._approve(repo, rec, 'sha256:' + '0' * 64)
                self.assertTrue(self._approve(repo, rec, digest)['approved'])
                for bad in (dict(base, expected_digests=['sha256:' + '0' * 64]),
                            dict(base, expected_digests=[digest, digest]),
                            dict(base, candidate_worktrees=[str(self.root)]),
                            dict(base, candidate_worktrees=[rec['worktree_path'], rec['worktree_path']],
                                 expected_digests=[digest, digest]),
                            dict(base, authorized_actions=['rm-rf']),
                            dict(base, expected_digests=['not-a-digest'])):
                    with self.subTest(bad=bad), self.assertRaises(runner.BridgeError):
                        server.execute('codex_land_full_access', bad)
                (wt / 'original.txt').write_text('changed after review\n')
                with self.assertRaises(runner.BridgeError):
                    server.execute('codex_land_full_access', base)
                (wt / 'original.txt').write_text('candidate\n')
                wt_git('checkout', '--detach', '-q')
                with self.assertRaises(runner.BridgeError):
                    server.execute('codex_land_full_access', base)
                with self.assertRaises(runner.BridgeError):
                    self._approve(repo, rec, digest)
                wt_git('checkout', '-q', '-b', 'ai-bridge/other-branch')
                with self.assertRaises(runner.BridgeError):
                    server.execute('codex_land_full_access', base)
                wt_git('checkout', '-q', rec['branch_name'])
                wt_git('branch', '-D', 'ai-bridge/other-branch')
                jobs.atomic(jobs.job_path(busy_id), dict(
                    job_id=busy_id, engine='codex', status='running', phase='thinking',
                    started_epoch=time.time(), updated_at=time.time(), recent_events=[],
                    changed_files_count=0, worktree_path=rec['worktree_path'],
                    branch_name=rec['branch_name'], worker_pid=os.getpid(),
                    worker_identity=jobs.identity(os.getpid())))
                with self.assertRaises(runner.BridgeError):
                    server.execute('codex_land_full_access', base)
                jobs.job_path(busy_id).unlink()
                self.assertFalse(launch.called)
                # A failed supervisor handoff must leave the legacy approval reusable.
                ap = jobs._approval_path(rec['worktree_path'])
                legacy = json.loads(ap.read_text())
                legacy.pop('state')
                legacy.pop('reserved_by')
                jobs.atomic(ap, legacy)
                def fail_handoff(jid, data, payload, engine, *, snapshots):
                    with mock.patch.object(jobs, 'identity', return_value='fixture'), \
                            mock.patch.object(jobs, '_payload_fd', side_effect=OSError):
                        real_launch(jid, data, payload, engine, snapshots=snapshots)

                launch.side_effect = fail_handoff
                with self.assertRaisesRegex(runner.BridgeError, 'Host launch failed'):
                    server.execute('codex_land_full_access', base)
                self.assertEqual(json.loads(ap.read_text())['state'], 'available')
                launch.reset_mock(side_effect=True)
                launch.side_effect = lambda jid, data, payload, engine, snapshots: jobs._transition_approvals(
                    data['repo_path'], snapshots, jid, consume=False)
                started = server.execute('codex_land_full_access', base)
                self.assertTrue(started['ok'])
                self.assertEqual(launch.call_count, 1)
                self.assertEqual(started['candidates'][0]['branch_name'], rec['branch_name'])
                self.assertEqual(json.loads(ap.read_text())['reserved_by'], started['job_id'])
                with self.assertRaisesRegex(runner.BridgeError, 'already used'):
                    server.execute('codex_land_full_access', base)
                self._approve(repo, rec, digest)
                with mock.patch.object(jobs, 'APPROVAL_TTL', 0):
                    with self.assertRaisesRegex(runner.BridgeError, 'expired'):
                        server.execute('codex_land_full_access', base)
                # Out-of-scope edits across untracked/staged/committed fail approval and landing even with forged receipt.
                ap = jobs._approval_path(rec['worktree_path'])
                receipt = json.loads(ap.read_text())
                (wt / 'original.txt.evil').write_text('outside scope')
                for state in ('untracked', 'staged', 'committed'):
                    with self.subTest(state=state):
                        if state == 'staged':
                            worktree.git(rec['worktree_path'], 'add', '.')
                        elif state == 'committed':
                            worktree.git(rec['worktree_path'], 'commit', '-m', 'outside scope')
                        snap = worktree.candidate_digest(rec['worktree_path'], target='base', ref=rec['base_sha'])
                        receipt.update(candidate_digest=snap['candidate_digest'], head_sha=snap['candidate_head_sha'])
                        jobs.atomic(ap, receipt)
                        before = ap.read_bytes()
                        with self.assertRaisesRegex(runner.BridgeError, 'candidate has out-of-scope edits: original.txt.evil'):
                            self._approve(repo, rec, snap['candidate_digest'])
                        with self.assertRaisesRegex(runner.BridgeError, 'candidate has out-of-scope edits:'):
                            jobs.start_land('codex', dict(repo_path=str(repo), prompt='land',
                                candidate_worktrees=[rec['worktree_path']], expected_digests=[snap['candidate_digest']]), 'contract')
                        self.assertEqual(ap.read_bytes(), before)
                self.assertEqual(launch.call_count, 1)
        finally:
            if jobs.job_path(busy_id).exists():
                jobs.job_path(busy_id).unlink()
            worktree.cleanup(str(repo), rec['worktree_path'], rec['branch_name'])

    def test_cleanup_refused_while_job_running_or_unsettled(self):
        repo, _ = self.repo()
        rec = worktree.create(str(repo))
        run_id = 'b' * 32
        jobs.atomic(jobs.job_path(run_id), dict(
            job_id=run_id, engine='codex', mode='task', status='running', phase='thinking',
            started_epoch=time.time(), updated_at=time.time(), recent_events=[],
            changed_files_count=0, repo_path=str(repo), worktree_path=rec['worktree_path'],
            branch_name=rec['branch_name'], worker_pid=os.getpid(), worker_identity=jobs.identity(os.getpid())))
        with self.assertRaises(runner.BridgeError):
            worktree.cleanup(str(repo), rec['worktree_path'], rec['branch_name'])
        jobs.job_path(run_id).unlink()
        # Supervisor loss with live isolated CLI child -> unsettled must still block cleanup until cancelled.
        jid2 = 'c' * 32
        p, job = pc.spawn_isolated_popen(
            [sys.executable, '-c', 'import time;time.sleep(30)'], cwd=self.root, env=dict(os.environ),
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            job_name=pc.job_object_name(jid2))
        if job:
            self.addCleanup(pc.close_handle, job)
        self.addCleanup(lambda: (p.kill(), p.wait()) if p.poll() is None else None)
        data = dict(job_id=jid2, engine='codex', status='running', phase='thinking', started_epoch=time.time(),
                    worker_pid=999999, worker_identity='dead', cli_pid=p.pid, cli_identity=jobs.identity(p.pid),
                    recent_events=[], changed_files_count=0, repo_path=str(repo),
                    worktree_path=rec['worktree_path'], branch_name=rec['branch_name'])
        jobs.atomic(jobs.job_path(jid2), data)
        self.assertEqual(jobs.reconcile(jid2)['status'], 'unsettled')
        with self.assertRaises(runner.BridgeError):
            worktree.cleanup(str(repo), rec['worktree_path'], rec['branch_name'])
        with contextlib.ExitStack() as probes:
            if sys.platform == 'darwin' and not data['cli_identity'] and jobs._pgroup_live_pids(p.pid) is None:
                # Sandbox denies ps. Verify refusal first, then supply ownership only for our sole child.
                self.assertEqual(jobs.cancel(jid2)['status'], 'unsettled')
                self.assertIsNone(p.poll())
                self.assertEqual(os.getpgid(p.pid), p.pid)
                def fixture_identity(pid):
                    return 'fixture' if pid == p.pid and p.poll() is None else ''
                probes.enter_context(mock.patch.object(jobs, 'identity', side_effect=fixture_identity))
                probes.enter_context(mock.patch.object(jobs, '_pgroup_live_pids',
                                                       side_effect=lambda pid: [pid] if fixture_identity(pid) else []))
                jobs.update(jid2, cli_identity='fixture')
            self.assertEqual(jobs.cancel(jid2)['status'], 'cancelled')
        p.wait(timeout=5)
        self.assertTrue(worktree.cleanup(str(repo), rec['worktree_path'], rec['branch_name'])['cleaned'])


if __name__ == '__main__':
    unittest.main(verbosity=2)
