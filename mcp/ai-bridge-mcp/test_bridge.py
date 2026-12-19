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
    def test_model_unavailable_precedes_auth_without_masking_pure_auth(self):
        diagnostics = ('model not found', 'model unavailable', 'model not available',
                       'model does not exist', 'unknown model', 'invalid model',
                       'model unsupported', 'model not supported', 'no access to model',
                       'model_not_found')
        for engine in runner.ENGINES:
            for diagnostic in diagnostics:
                for stream in ('stderr', 'stdout'):
                    with self.subTest(engine=engine, diagnostic=diagnostic, stream=stream):
                        output = {'stdout': '', 'stderr': ''}
                        output[stream] = '403 unauthorized: ' + diagnostic.upper()
                        self.assertEqual(runner._failure_kind(engine, {'ok': False}, output),
                                         'model-unavailable')
            for diagnostic in ('401 unauthorized invalid api key', '403 forbidden',
                               'model request: 401 unauthorized invalid api key'):
                with self.subTest(engine=engine, diagnostic=diagnostic):
                    self.assertEqual(runner._failure_kind(engine, {'ok': False}, {'stderr': diagnostic}), 'auth')

    def test_failure_kind_logged_model_auth_and_quoted_missing_model(self):
        cases = [('401 unauthorized: API key not found (model=gpt-6.1-sol)', 'auth'),
                 ('model=gpt-6.1-sol: 401 unauthorized: API key not found', 'auth'),
                 ('403: The model "gpt-missing" does not exist', 'model-unavailable')]
        for engine in runner.ENGINES:
            for diagnostic, expected in cases:
                for stream in ('stdout', 'stderr'):
                    with self.subTest(engine=engine, diagnostic=diagnostic, stream=stream):
                        self.assertEqual(runner._failure_kind(engine, {'ok': False},
                                                             {stream: diagnostic}), expected)

    def test_opencode_standalone_requires_exact_omit_opt_in(self):
        gates = {'AI_BRIDGE_ALLOW_OPENCODE_APP_POLICY': '1', 'AI_BRIDGE_ALLOW_UNSANDBOXED_WRITE': '1'}
        for write in (False, True):
            for value in (None, '', '0', 'true', '01', '1'):
                with self.subTest(write=write, value=value), mock.patch.dict(os.environ, gates), \
                     mock.patch.object(runner, 'run_cli', return_value=(
                         {'ok': True}, {'stdout': '{"type":"text","text":"ok"}'})) as run:
                    os.environ.pop('AI_BRIDGE_OPENCODE_OMIT_STANDALONE', None)
                    if value is not None:
                        os.environ['AI_BRIDGE_OPENCODE_OMIT_STANDALONE'] = value
                    self.assertTrue(runner.opencode_exec('q', str(self.root), 10, write=write)['ok'])
                    args = run.call_args.args[1]
                    self.assertEqual(args.count('--standalone'), 0 if value == '1' else 1)
                    self.assertEqual(args[0], 'run')
                    self.assertEqual('--auto' in args, write)
                    self.assertEqual('--agent' in args, not write)

    def test_opencode_failure_with_valid_partial_ndjson_is_classified_and_cleared(self):
        cases = [('403 unauthorized model not found', 'model-unavailable'),
                 ('401 unauthorized', 'auth'), ('unknown failure', 'cli-error'), ('', 'cli-error')]
        with mock.patch.dict(os.environ, {'AI_BRIDGE_ALLOW_OPENCODE_APP_POLICY': '1'}), \
             mock.patch.object(runner, 'resolve_binary', return_value='/fixture/opencode'):
            for diagnostic, kind in cases:
                for existing_error in (False, True):
                    with self.subTest(kind=kind, existing_error=existing_error), self._wave22_execute(
                            'opencode', stdout='{"type":"text","text":"FIXTURE_SECRET partial"}\n',
                            stderr=diagnostic + ' FIXTURE_SECRET'):
                        classify = runner._classify_failure
                        with mock.patch.object(runner, '_classify_failure', wraps=classify) as classified:
                            if existing_error:
                                # A transport-level error must not bypass classification either.
                                execute = runner._execute.return_value[0]
                                execute['error'] = 'transport failed'
                            result = runner.opencode_exec('q', str(self.root), 10)
                        classified.assert_called_once()
                        self.assertEqual(result['answer'], '')
                        self._wave22_assert_safe_failure(result, kind)
                        self._assert_failed_receipt_has_no_answer(result, kind)

    def test_agy_and_deepseek_failures_clear_answers_and_classify(self):
        for engine in ('agy', 'deepseek'):
            cases = [(False, json.dumps({'result': 'FIXTURE_SECRET partial'}), '401 unauthorized', 'auth'),
                     (False, 'FIXTURE_SECRET diagnostic', 'model not found', 'model-unavailable'),
                     (False, '[]', 'unexpected failure', 'cli-error'),
                     (True, json.dumps({'is_error': True, 'result': 'FIXTURE_SECRET unauthorized'}), '', 'auth'),
                     (True, json.dumps({'error': {'message': 'model not found'}, 'result': 'FIXTURE_SECRET'}),
                      '', 'model-unavailable'),
                     (True, json.dumps({'status': 'failed', 'response': 'FIXTURE_SECRET'}), '', 'cli-error')]
            env = {'AI_BRIDGE_DEEPSEEK_READONLY_PROFILE': 'ro-strict',
                   'AI_BRIDGE_DEEPSEEK_WRITE_PROFILE': 'write-strict'}
            with mock.patch.dict(os.environ, env), \
                 mock.patch.object(runner, 'resolve_binary', return_value='/fixture/' + engine):
                for write in (False, True):
                    for ok, stdout, stderr, kind in cases:
                        with self.subTest(engine=engine, write=write, ok=ok, stdout=stdout), self._wave22_execute(
                                engine, stdout=stdout, stderr=stderr, exit_code=0 if ok else 1):
                            result = getattr(runner, engine + '_exec')('q', str(self.root), 10, write=write)
                            self.assertEqual(result['answer'], '')
                            self._wave22_assert_safe_failure(result, kind)
                            self._assert_failed_receipt_has_no_answer(result, kind)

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

    def test_raw_path_scope_is_lossless_and_json_is_strict_utf8(self):
        repo, git = self.repo()
        base = git('rev-parse', 'HEAD')
        names = (b'bad-\xff', b'bad-\xfe', 'bad-\ufffd'.encode(), b'non-utf8:hex:6261642dff')
        encoded = [worktree.encode_path_json(p) for p in sorted(names)]
        self.assertEqual(len(set(encoded)), len(names))
        self.assertFalse(worktree.path_in_allowed_bytes(b'bad-\xff', ['bad-\ufffd']))
        self.assertTrue(worktree.path_in_allowed_bytes('bad-\ufffd'.encode(), ['bad-\ufffd']))
        # APFS rejects non-UTF-8 filenames. Model Git's exact NUL-delimited byte
        # output at the I/O boundary so these regressions also run on macOS.
        read = worktree._git_bytes
        record = dict(worktree_path=str(repo), base_sha=base, allowed_paths=['bad-\ufffd'])
        digest = worktree.candidate_digest(repo, 'base', base)
        snap = worktree.capture_snapshot(str(repo), str(repo), 'encoding', 1)
        def raw_paths(root, args, **kwargs):
            if 'diff' in args and '--name-only' in args:
                return b'\0'.join((*names, names[0])) + b'\0'
            if '--others' in args:
                return b'ignored-\xff\0ignored-\xfe\0' if '--ignored' in args else b''
            if 'diff-index' in args and '--cached' in args:
                return b'delta-\xff\0delta-\xff\0'
            return read(root, args, **kwargs)
        with mock.patch.object(worktree, '_git_bytes', side_effect=raw_paths), \
                mock.patch.object(worktree, 'candidate_digest', return_value=digest):
            self.assertEqual(worktree.changed_files(repo, base), encoded)
            snapshot = worktree.stats(record)
            self.assertEqual(snapshot['changed_files_count'], 4)
            self.assertEqual(snapshot['out_of_scope_count'], 3)
            self.assertEqual(snapshot['ignored_new_count'], 2)
            with self.assertRaisesRegex(runner.BridgeError, 'out-of-scope'):
                jobs._candidate_snapshot(str(repo), record)
            delta = worktree.delta_files(repo, snap['snapshot_ref'])
        self.assertEqual(delta['delta_files'], [worktree.encode_path_json(b'delta-\xff')])
        for framing in ('ndjson', 'content-length'):
            sink = io.BytesIO()
            transport = server.Transport(io.BytesIO(), sink)
            transport.framing = framing
            instance = server.Server('both', transport)
            instance.reply(1, snapshot)
            self.assertTrue(sink.getvalue())
            sink.getvalue().decode('utf-8', errors='strict')
        self.assertIn(b'non-utf8:hex:', json.dumps(snapshot, ensure_ascii=False).encode('utf-8'))
        json.dumps(delta, ensure_ascii=False).encode('utf-8')

    def test_sandbox_observer_65536_and_65537_byte_boundaries(self):
        self.assertEqual(runner._SandboxObserver.LIMIT, 2 * 1024 * 1024)
        banner = b'sandbox: danger-full-access'
        with mock.patch.object(runner._SandboxObserver, 'LIMIT', 65536):
            for size in (65536, 65537):
                for late in (False, True):
                    with self.subTest(size=size, late=late):
                        raw = (b' ' * size + banner if late else banner + b' ' * (size - len(banner))) + b'\n'
                        chunks = []
                        observer = runner._SandboxObserver(chunks.append)
                        for offset in range(0, len(raw), 17):
                            observer(raw[offset:offset + 17])
                            self.assertLessEqual(len(observer.buffer), 65536)
                        observer.finish_line()
                        self.assertTrue(observer.detected)
                        self.assertTrue(observer.oversized_line)
                        self.assertEqual(b''.join(chunks), raw)
            for raw in (b'sandbox:' + b' ' * 65537 + b'danger-full-access\n',
                        b'{"type":"config","padding":"' + b'x' * 65537 + b'","sandbox":"danger-full-access"}\n'):
                observer = runner._SandboxObserver(lambda data: None)
                for offset in range(0, len(raw), 113):
                    observer(raw[offset:offset + 113])
                self.assertTrue(observer.detected)
            observer = runner._SandboxObserver(lambda data: None)
            observer(banner + b' ' * (65536 - len(banner)))
            self.assertFalse(observer.oversized_line)
            observer.finish_line()
            self.assertTrue(observer.detected)

    def test_structured_claude_errors_clear_answer_and_classify(self):
        for payload, ok, stderr, kind in (
                ({'is_error': True, 'result': 'authentication failed api_key=secret'}, True, '', 'auth'),
                ({'is_error': True, 'result': 'bwrap sandbox unavailable'}, True, '', 'sandbox-unavailable'),
                ({'error': 'generic failure', 'result': 'private error'}, True, '', 'cli-error'),
                ({'result': 'private answer'}, False, 'authentication failed token=secret', 'auth')):
            with self.subTest(kind=kind), mock.patch.object(runner, 'run_cli', return_value=(
                    {'ok': ok}, {'stdout': json.dumps(payload), 'stderr': stderr})):
                result = runner.claude_exec('fixture', str(self.root), 10)
                self.assertFalse(result['ok'])
                self.assertEqual(result['answer'], '')
                self.assertEqual(result['error_kind'], kind)
                self.assertNotIn('secret', json.dumps(result))
                self.assertNotIn('private', json.dumps(result))

    def test_wave22_cancel_incomplete_active_receipt_is_unchanged(self):
        jid = 'b' * 32
        path = jobs.job_path(jid)
        for status in ('running', 'unsettled'):
            with self.subTest(status=status):
                raw = json.dumps(dict(job_id=jid, status=status, recent_events=[]))
                path.write_text(raw)
                with mock.patch.object(jobs, 'worker_state') as state, \
                     mock.patch.object(jobs.os, 'kill') as kill:
                    with self.assertRaisesRegex(runner.BridgeError, 'manual reconciliation required'):
                        jobs.cancel(jid)
                    state.assert_not_called()
                    kill.assert_not_called()
                self.assertEqual(path.read_text(), raw)

    def test_wave22_required_process_literal_argv_and_option_rejection(self):
        if pc.IS_WINDOWS:
            with mock.patch.object(pc, 'process_name_running', return_value=True) as probe:
                with mock.patch.dict(os.environ, {'AI_BRIDGE_REQUIRED_PROCESS': 'proxy.agent-1'}):
                    runner.check_required_process()
                with mock.patch.dict(os.environ, {'AI_BRIDGE_REQUIRED_PROCESS': '--evil'}):
                    with self.assertRaises(runner.BridgeError):
                        runner.check_required_process()
                probe.assert_called_once_with('proxy.agent-1')
            return
        with mock.patch.object(runner.shutil, 'which', return_value='/usr/bin/pgrep'), \
             mock.patch.object(runner.subprocess, 'run') as run:
            run.return_value.returncode = 0
            with mock.patch.dict(os.environ, {'AI_BRIDGE_REQUIRED_PROCESS': 'proxy.agent-1'}):
                runner.check_required_process()
            self.assertEqual(run.call_args.args[0], ['/usr/bin/pgrep', '-x', '--', r'proxy\.agent-1'])
            run.reset_mock()
            with mock.patch.dict(os.environ, {'AI_BRIDGE_REQUIRED_PROCESS': '--evil'}):
                with self.assertRaises(runner.BridgeError):
                    runner.check_required_process()
            run.assert_not_called()

    def test_wave22_opencode_variant_conflicts_and_variantless_selection(self):
        with mock.patch.dict(os.environ, {'AI_BRIDGE_OPENCODE_EFFORT': 'high'}):
            self.assertEqual(runner.selection('opencode', 'provider/model#low'), ('provider/model#low', 'low'))
            self.assertEqual(runner.selection('opencode', 'provider/model#low', 'low'), ('provider/model#low', 'low'))
            with self.assertRaises(runner.BridgeError):
                runner.selection('opencode', 'provider/model#low', 'high')
            self.assertEqual(runner.selection('opencode', 'provider/model#'), ('provider/model#', 'none'))
            for effort in ('low', 'high', 'none'):
                with self.subTest(effort=effort), self.assertRaises(runner.BridgeError):
                    runner.selection('opencode', 'provider/model#', effort)
            for model in ('#low', 'provider/model#low#high', 'provider/model#invalid', 'cli-default'):
                with self.subTest(model=model), self.assertRaises(runner.BridgeError):
                    runner.selection('opencode', model)

    def test_wave22_opencode_variantless_execution_and_schema(self):
        env = {'AI_BRIDGE_ALLOW_OPENCODE_APP_POLICY': '1', 'AI_BRIDGE_OPENCODE_MODEL': 'provider/model#'}
        with mock.patch.dict(os.environ, env), \
             mock.patch.object(runner, 'run_cli', return_value=(
                 {'ok': True}, {'stdout': '{"type":"text","text":"ok"}', 'stderr': ''})) as run:
            for invoke in (lambda: runner.opencode_exec('q', str(self.root), 10, model='provider/model#'),
                           lambda: runner.run_engine('opencode', 'q', str(self.root), 10,
                                                     model='provider/model#', effort='none'),
                           lambda: runner.run_engine('opencode', 'q', str(self.root), 300, write=False)):
                with self.subTest(invoke=invoke):
                    result = invoke()
                    self.assertTrue(result['ok'])
                    self.assertEqual((result['model'], result['effort']), ('provider/model', 'none'))
                    args = run.call_args.args[1]
                    self.assertEqual(args[args.index('--model') + 1], 'provider/model')
            for spec in server.tools_for('opencode'):
                props = spec['inputSchema']['properties']
                if 'model' in props:
                    self.assertEqual(props['model']['default'], 'provider/model#')
                    self.assertNotIn('default', props['effort'])

    def test_wave22_deepseek_profiles_rejected_before_worktree_creation(self):
        arguments = dict(prompt='q', repo_path=str(self.root))
        with mock.patch.object(worktree, 'create') as create, \
             mock.patch.object(jobs, '_launch_worker') as launch, \
             mock.patch.object(runner, 'run_cli') as run:
            for profile in ('--evil', '', '.hidden', 'x' * 65, 'bad/profile'):
                with self.subTest(profile=profile), mock.patch.dict(os.environ, {
                        'AI_BRIDGE_DEEPSEEK_WRITE_PROFILE': profile,
                        'AI_BRIDGE_DEEPSEEK_READONLY_PROFILE': profile}):
                    for invoke in (lambda: jobs.start('deepseek', arguments, 'contract'),
                                   lambda: server.execute('deepseek_write', arguments),
                                   lambda: runner.deepseek_exec('q', str(self.root), 10, write=True),
                                   lambda: runner.deepseek_exec('q', str(self.root), 10)):
                        with self.assertRaises(runner.BridgeError):
                            invoke()
            create.assert_not_called()
            launch.assert_not_called()
            run.assert_not_called()

    def test_wave22_claude_auth_token_allowlisted(self):
        with mock.patch.dict(os.environ, {'ANTHROPIC_AUTH_TOKEN': 'fixture-token',
                                         'UNRELATED_SECRET': 'fixture-secret'}, clear=True):
            env = runner.minimal_env(1, engine='claude')
            self.assertEqual(env['ANTHROPIC_AUTH_TOKEN'], 'fixture-token')
            self.assertNotIn('UNRELATED_SECRET', env)
            self.assertNotIn('ANTHROPIC_AUTH_TOKEN', runner.minimal_env(1, engine='codex'))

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

    def test_wave22_claude_non_json_diagnostics_are_safe(self):
        cases = [('bwrap not found', 'sandbox-unavailable'), ('bubblewrap failed', 'sandbox-unavailable'),
                 ('socat required', 'sandbox-unavailable'), ('sandbox unavailable', 'sandbox-unavailable'),
                 ('authentication failed: invalid API key', 'auth'), ('unexpected failure', 'cli-error')]
        with mock.patch.object(runner, 'resolve_binary', return_value='/fixture/claude'):
            for diagnostic, kind in cases:
                with self.subTest(kind=kind, diagnostic=diagnostic), self._wave22_execute(
                        'claude', stdout='Usage FIXTURE_SECRET', stderr=diagnostic + ' FIXTURE_SECRET'):
                    result = runner.claude_exec('q', str(self.root), 10, write=True)
                    self._wave22_assert_safe_failure(result, kind)
                    self.assertEqual(result['answer'], '')
                    self.assertNotIn('no valid JSON', result['error'])
            with self._wave22_execute('claude', stdout='FIXTURE_SECRET', exit_code=0):
                result = runner.claude_exec('q', str(self.root), 10)
                self.assertEqual(result['error'], 'Claude Code returned no valid JSON result')

    def test_wave22_opencode_non_json_diagnostics_are_safe(self):
        cases = [('Invalid value for flag --standalone: "2 occurrences"', 'flag-conflict'),
                 ('unknown flag --custom', 'flag-conflict'), ('invalid flag --custom', 'flag-conflict'),
                 ('variant high not found', 'variant-unavailable'),
                 ('authentication failed', 'auth'), ('unexpected failure', 'cli-error')]
        with mock.patch.dict(os.environ, {'AI_BRIDGE_ALLOW_OPENCODE_APP_POLICY': '1'}), \
             mock.patch.object(runner, 'resolve_binary', return_value='/fixture/opencode'):
            for diagnostic, kind in cases:
                with self.subTest(diagnostic=diagnostic), self._wave22_execute(
                        'opencode', stdout='Usage: opencode run FIXTURE_SECRET',
                        stderr=diagnostic + ' FIXTURE_SECRET'):
                    result = runner.opencode_exec('q', str(self.root), 10)
                    self._wave22_assert_safe_failure(result, kind)
                    self.assertEqual(result['answer'], '')

    def test_wave22_codex_sync_and_review_downgrades_fail_closed(self):
        for review in (False, True):
            for stream in ('stdout', 'stderr'):
                with self.subTest(review=review, stream=stream):
                    def execute(argv, *args, **kw):
                        Path(argv[argv.index('-o') + 1]).write_text('untrusted answer')
                        return {'ok': True, 'exit_code': 0}, dict(
                            stdout='  sandbox: danger-full-access\n' if stream == 'stdout' else '',
                            stderr='SANDBOX = danger-full-access\n' if stream == 'stderr' else '')
                    with mock.patch.object(runner, 'resolve_binary', return_value='/fixture/codex'), \
                         mock.patch.object(runner, '_execute', side_effect=execute):
                        result = (runner.codex_review_exec(str(self.root), 10, 'uncommitted') if review
                                  else runner.codex_exec('q', str(self.root), 10))
                    self._wave22_assert_safe_failure(result, 'sandbox-mismatch')
                    self.assertEqual(result['review' if review else 'answer'], '')

    def test_wave22_codex_async_stdout_downgrade_forwards_every_chunk(self):
        signals = [b'sandbox: danger-full-access\n',
                   b'{"type":"session.configured","config":{"sandbox_mode":"danger-full-access"}}\n',
                   b'{"type":"thread.started","sandbox":"danger-full-access"}\n',
                   b'{"sandbox_policy":{"type":"danger-full-access"}}']
        for signal in signals:
            for cut in (1, len(signal) // 2, len(signal)):
                with self.subTest(signal=signal, cut=cut):
                    chunks = [signal[:cut], signal[cut:]]
                    received = []
                    def execute(argv, *args, **kw):
                        Path(argv[argv.index('-o') + 1]).write_text('untrusted answer')
                        for chunk in chunks:
                            kw['progress'](chunk)
                        return {'ok': True, 'exit_code': 0}, {'stdout': '', 'stderr': ''}
                    with mock.patch.object(runner, 'resolve_binary', return_value='/fixture/codex'), \
                         mock.patch.object(runner, '_execute', side_effect=execute):
                        result = runner.codex_exec('q', str(self.root), 10, progress=received.append)
                    self._wave22_assert_safe_failure(result, 'sandbox-mismatch')
                    self.assertEqual(result['answer'], '')
                    self.assertEqual(received, chunks)

    def test_wave22_codex_review_prose_and_async_agent_text_are_not_downgrades(self):
        prose = 'The wrapper printed "sandbox: danger-full-access" in its example.'
        with mock.patch.object(runner, 'resolve_binary', return_value='/fixture/codex'), \
             self._wave22_execute('codex', stdout=prose, exit_code=0):
            result = runner.codex_review_exec(str(self.root), 10, 'uncommitted')
        self.assertTrue(result['ok'])
        self.assertEqual(result['review'], prose)
        events = [dict(type='item.completed', item=dict(type='agent_message', text='sandbox: danger-full-access')),
                  dict(type='agent_message', sandbox='danger-full-access'),
                  dict(type='item.started', sandbox_mode='danger-full-access'),
                  dict(type='agent_message', text=prose),
                  dict(type='thread.started', text=prose)]
        chunks = [(json.dumps(e) + '\n').encode() for e in events]
        # An oversized prose line must not turn its suffix into an anchored banner.
        chunks += [b'x' * 70000, b'sandbox: danger-full-access\n', b'sandbox: read-only\n']
        received = []
        def execute(argv, *args, **kw):
            Path(argv[argv.index('-o') + 1]).write_text('safe answer')
            for chunk in chunks:
                kw['progress'](chunk)
            return {'ok': True, 'exit_code': 0}, {'stdout': '', 'stderr': ''}
        with mock.patch.object(runner, 'resolve_binary', return_value='/fixture/codex'), \
             mock.patch.object(runner, '_execute', side_effect=execute):
            result = runner.codex_exec('q', str(self.root), 10, progress=received.append)
        self.assertTrue(result['ok'])
        self.assertEqual(result['answer'], 'safe answer')
        self.assertEqual(received, chunks)

    def test_wave22_codex_failure_classification_is_safe(self):
        cases = [('authentication failed: invalid API key', 'auth', False),
                 ('network connection refused', 'network', False),
                 ('unknown flag --custom', 'flag-conflict', False),
                 ('operation timed out', 'timeout', True), ('unexpected failure', 'cli-error', False)]
        with mock.patch.object(runner, 'resolve_binary', return_value='/fixture/codex'):
            for review in (False, True):
                for diagnostic, kind, timed_out in cases:
                    with self.subTest(review=review, kind=kind), self._wave22_execute(
                            'codex', stderr=diagnostic + ' FIXTURE_SECRET', timed_out=timed_out):
                        result = (runner.codex_review_exec(str(self.root), 10, 'uncommitted') if review
                                  else runner.codex_exec('q', str(self.root), 10))
                        self._wave22_assert_safe_failure(result, kind)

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

    def repo(self):
        repo = self.root / 'repo'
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
            self.assertEqual(json.loads(sink.getvalue())['result']['serverInfo']['version'], '1.11.1')
            self.assertTrue(s.ready)

    def test_version_fallback(self):
        _, sink = self.handshake(version='2099-01-01')
        self.assertEqual(json.loads(sink.getvalue())['result']['protocolVersion'], server.VERSIONS[0])

    def test_initialization_required(self):
        sink = io.BytesIO()
        s = server.Server('both', server.Transport(io.BytesIO(), sink))
        s.dispatch({'jsonrpc': '2.0', 'id': 1, 'method': 'tools/list'})
        self.assertEqual(json.loads(sink.getvalue())['error']['code'], -32002)

    def test_schema_modes_and_defaults(self):
        for mode, count in (('codex', 7), ('agy', 7), ('claude', 7), ('opencode', 7),
                            ('deepseek', 7), ('both', 11), ('claude,deepseek', 11), ('all', 23)):
            with self.subTest(mode=mode):
                specs = server.tools_for(mode)
                self.assertEqual(len(specs), count)
                status = next(t for t in specs if t['name'] == 'workspace_status')
                self.assertTrue(status['annotations']['readOnlyHint'])
                self.assertEqual(set(status['inputSchema']['properties']), {'repo_path', 'lock_owner_token'})
                self.assertEqual(status['inputSchema']['properties']['repo_path'], server.PATH_PROP)
                self.assertEqual(status['inputSchema']['properties']['lock_owner_token']['type'], 'string')
                self.assertEqual(status['inputSchema']['required'], ['repo_path'])
        for spec in server.TOOLS:
            p = spec['inputSchema']['properties']
            self.assertFalse(spec['inputSchema']['additionalProperties'])
            self.assertNotIn('extra_env', p)
            if 'model' in p:
                key = 'reasoning_effort' if spec['name'].startswith('codex') else 'effort'
                self.assertEqual(p[key]['enum'], list(runner.EFFORTS))

    def test_wrong_mode_refused(self):
        s, sink = self.handshake('agy')
        sink.seek(0)
        sink.truncate()
        s.dispatch({'jsonrpc': '2.0', 'id': 2, 'method': 'tools/call', 'params': {'name': 'codex_read', 'arguments': {}}})
        self.assertEqual(json.loads(sink.getvalue())['error']['code'], -32602)

    def test_async_tools_and_launch_receipts_prefer_local_wait(self):
        def check(text, engine, job_id=''):
            self.assertIn('ai-bridge-wait --job-id ' + job_id, text)
            self.assertIn(engine + '_status(wait_sec=0) once', text)
            self.assertIn('wait_sec=90..120', text)
            self.assertIn('unavailable', text)

        for spec in server.TOOLS:
            if spec['name'].endswith(('_write', '_read', '_land_full_access')):
                with self.subTest(tool=spec['name']):
                    check(spec['description'], spec['name'].split('_')[0])
        repo, _ = self.repo()
        record = dict(repo_path=str(repo), worktree_path=str(self.root / 'worker'), branch_name='task', base_sha='a' * 40)
        with mock.patch.dict(os.environ, {'AI_BRIDGE_ALLOW_FULL_ACCESS': '1'}), \
             mock.patch.object(worktree, 'create', return_value=record), \
             mock.patch.object(jobs, '_launch_worker'):
            for name, args in (
                    ('codex_write', dict(prompt='task', repo_path=str(repo))),
                    ('codex_read', dict(kind='ask', cwd=str(self.root), prompt='inspect')),
                    ('codex_read', dict(kind='review', cwd=str(repo))),
                    ('claude_land_full_access', dict(prompt='verify', repo_path=str(repo), run_kind='verify'))):
                with self.subTest(name=name):
                    row = server.execute(name, args)
                    self.assertTrue(row['ok'])
                    engine = name.split('_')[0]
                    self.assertEqual(row['engine'], engine)
                    self.assertEqual(row['mode'], args.get('kind', args.get('run_kind', 'task')))
                    self.assertEqual(row['status'], 'running')
                    check(row['wait_hint'], engine, row['job_id'])

    def test_missing_authorization_is_structured_mcp_tool_error(self):
        args = dict(prompt='verify', repo_path=str(self.root), run_kind='verify',
                    required_actions=['remote-read', 'credentialed'], authorized_actions=['credentialed'])
        with mock.patch.dict(os.environ, {'AI_BRIDGE_ALLOW_FULL_ACCESS': '1'}), \
             mock.patch.object(jobs, '_launch_worker') as launch:
            bridge, sink = self.handshake('codex')
            bridge.dispatch(dict(jsonrpc='2.0', id=2, method='tools/call',
                                 params=dict(name='codex_land_full_access', arguments=args)))
            for thread in bridge.threads:
                thread.join(timeout=5)
                self.assertFalse(thread.is_alive())
            launch.assert_not_called()
        reply = json.loads(sink.getvalue().splitlines()[-1])
        self.assertEqual(reply['id'], 2)
        self.assertTrue(reply['result']['isError'])
        payload = json.loads(reply['result']['content'][0]['text'])
        self.assertIs(payload['ok'], False)
        self.assertIs(payload['job_started'], False)
        self.assertEqual(payload['error_code'], 'missing_authorization')
        self.assertEqual(payload['missing_actions'], ['remote-read'])

    def test_land_prompt_uses_native_git_identity_without_internal_digests(self):
        candidate = dict(branch_name='candidate-branch', worktree_path='/fixture/candidate',
                         base_sha='a' * 40, head_sha='b' * 40, candidate_digest='sha256:' + '1' * 64,
                         content_digest='sha256:' + '2' * 64)
        prompt = jobs._land_prompt(server.LAND_CONTRACT, 'land', [candidate], [], '/fixture', 'main')
        for key in ('branch_name', 'worktree_path', 'base_sha', 'head_sha'):
            self.assertIn(candidate[key], prompt)
        self.assertNotIn('sha256:', prompt)
        self.assertIn('native Git', prompt)
        self.assertIn('Do not recreate', prompt)

    def test_full_access_land_tool_hidden_unless_operator_opt_in(self):
        names = [t['name'] for t in server.tools_for('all')]
        self.assertFalse(any(n.endswith('_land_full_access') for n in names))
        self.assertNotIn('candidate_approve', names)
        repo, _ = self.repo()
        args = {'prompt': 'land', 'repo_path': str(repo), 'candidate_worktrees': [str(repo)],
                'expected_digests': ['sha256:' + '0' * 64]}
        # Direct execute() refuses even if a caller bypasses tools/list filtering.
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
        # Only the exact operator value '1' enables it.
        with mock.patch.dict(os.environ, {'AI_BRIDGE_ALLOW_FULL_ACCESS': 'true'}):
            self.assertFalse(any(t['name'].endswith('_land_full_access') for t in server.tools_for('all')))
        with mock.patch.dict(os.environ, {'AI_BRIDGE_ALLOW_FULL_ACCESS': '1'}):
            land = sorted(t['name'] for t in server.tools_for('all') if t['name'].endswith('_land_full_access'))
            self.assertEqual(land, ['claude_land_full_access', 'codex_land_full_access'])
            self.assertEqual([t['name'] for t in server.tools_for('agy') if 'land' in t['name']], [])
            self.assertNotIn('candidate_approve', [t['name'] for t in server.tools_for('agy')])
            spec = next(t for t in server.tools_for('codex') if t['name'] == 'codex_land_full_access')
            self.assertTrue(spec['annotations']['openWorldHint'])
            self.assertTrue(spec['annotations']['destructiveHint'])
            self.assertIn('NO SANDBOX', spec['description'])
            self.assertEqual(len(server.tools_for('codex')), 9)

    def test_full_access_runner_arguments_and_env_passthrough(self):
        captured = {}

        def fake(engine, args, cwd, timeout, stdin='', cancel=None, **kw):
            captured.update(engine=engine, args=args, kw=kw)
            if pc.IS_WINDOWS and '--settings' in args:
                captured['settings'] = cli_settings(args)
            if '-o' in args:
                Path(args[args.index('-o') + 1]).write_text('done')
            return {'ok': True}, {'stdout': json.dumps({'result': 'ok'}), 'stderr': ''}

        with mock.patch.object(runner, 'run_cli', side_effect=fake) as run_cli:
            with self.assertRaises(runner.BridgeError):
                runner.run_engine('codex', 'p', str(self.root), 10, write=True, full_access=True)
            self.assertFalse(run_cli.called)
        env = {'AI_BRIDGE_ALLOW_FULL_ACCESS': '1', 'SSH_AUTH_SOCK': '/tmp/agent.sock',
               'DEPLOY_TOKEN_X': 'v1', 'GITHUB_TOKEN': 'not-forwarded',
               'AI_BRIDGE_FULL_ACCESS_PASS_ENV': 'DEPLOY_TOKEN_X'}
        with mock.patch.dict(os.environ, env, clear=True), mock.patch.object(runner, 'run_cli', side_effect=fake):
            runner.run_engine('codex', 'p', str(self.root), 10, write=True, full_access=True)
            args = captured['args']
            self.assertEqual(args[args.index('-s') + 1], 'danger-full-access')
            self.assertNotIn('workspace-write', args)
            self.assertIn('--ignore-user-config', args)
            self.assertEqual(captured['kw']['extra_env'], {'SSH_AUTH_SOCK': '/tmp/agent.sock', 'DEPLOY_TOKEN_X': 'v1'})
            with self.assertRaises(runner.BridgeError):
                runner.run_engine('codex', 'p', str(self.root), 10, write=False, full_access=True)
            for engine in ('agy', 'opencode', 'deepseek'):
                with self.assertRaises(runner.BridgeError):
                    runner.run_engine(engine, 'p', str(self.root), 10, write=True, full_access=True)
            # Normal sandboxed writes are unchanged even while full access is enabled.
            runner.run_engine('codex', 'p', str(self.root), 10, write=True)
            self.assertEqual(captured['args'][captured['args'].index('-s') + 1], 'workspace-write')
            self.assertNotIn('extra_env', captured['kw'])
            runner.run_engine('claude', 'p', str(self.root), 10, write=True, full_access=True)
            args = captured['args']
            self.assertEqual(args[args.index('--permission-mode') + 1], 'bypassPermissions')
            self.assertNotIn('--restricted', args)
            if pc.IS_WINDOWS:
                self.assertTrue(captured['settings']['disableAllHooks'])
            else:
                self.assertIn('disableAllHooks', args[args.index('--settings') + 1])
        for bad in ('AI_BRIDGE_DEPTH', 'bad-name', 'lower'):
            with mock.patch.dict(os.environ, dict(env, AI_BRIDGE_FULL_ACCESS_PASS_ENV=bad)):
                with self.assertRaises(runner.BridgeError):
                    runner.full_access_env_extra()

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

    def test_land_refuses_unowned_mismatched_unapproved_or_busy_candidates(self):
        repo, _ = self.repo()
        rec = worktree.create(str(repo))
        wt = Path(rec['worktree_path'])
        (wt / 'original.txt').write_text('candidate\n')
        digest = worktree.stats(rec)['candidate_digest']
        base = {'prompt': 'land', 'repo_path': str(repo), 'candidate_worktrees': [rec['worktree_path']],
                'expected_digests': [digest]}
        busy_id = 'd' * 32

        def wt_git(*args):
            subprocess.run(['git', '-C', str(wt)] + list(args), check=True,
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

        try:
            with mock.patch.dict(os.environ, {'AI_BRIDGE_ALLOW_FULL_ACCESS': '1'}), \
                 mock.patch.object(jobs, '_launch_worker') as launch:
                # P1-1: a task digest alone cannot land; an explicit Step 4 GO receipt is required.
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
                    with self.assertRaises(runner.BridgeError):
                        server.execute('codex_land_full_access', bad)
                # A candidate that changed after approval is refused.
                (wt / 'original.txt').write_text('changed after review\n')
                with self.assertRaises(runner.BridgeError):
                    server.execute('codex_land_full_access', base)
                (wt / 'original.txt').write_text('candidate\n')
                # P1-3: detached HEAD or a switched branch is refused by both approval and landing.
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
                # A candidate with an active job is refused.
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
                # Positive control: approved, unchanged, idle candidate launches exactly once.
                started = server.execute('codex_land_full_access', base)
                self.assertTrue(started['ok'])
                self.assertEqual(launch.call_count, 1)
                self.assertEqual(started['candidates'][0]['branch_name'], rec['branch_name'])
                # The approval is consumed and cannot authorize a second landing.
                with self.assertRaises(runner.BridgeError) as ctx:
                    server.execute('codex_land_full_access', base)
                self.assertIn('already used', str(ctx.exception))
                # Expired approvals are refused.
                self._approve(repo, rec, digest)
                with mock.patch.object(jobs, 'APPROVAL_TTL', 0):
                    with self.assertRaises(runner.BridgeError) as ctx:
                        server.execute('codex_land_full_access', base)
                    self.assertIn('expired', str(ctx.exception))
                self.assertEqual(launch.call_count, 1)
        finally:
            if jobs.job_path(busy_id).exists():
                jobs.job_path(busy_id).unlink()
            worktree.cleanup(str(repo), rec['worktree_path'], rec['branch_name'])

    def test_land_holds_candidate_lease_against_concurrent_cleanup(self):
        repo, _ = self.repo()
        rec = worktree.create(str(repo))
        (Path(rec['worktree_path']) / 'original.txt').write_text('candidate\n')
        digest = worktree.stats(rec)['candidate_digest']
        base = {'prompt': 'land', 'repo_path': str(repo), 'candidate_worktrees': [rec['worktree_path']],
                'expected_digests': [digest]}
        real_verify = jobs._verify_land_candidates
        seen = {}

        def racing_verify(*args, **kwargs):
            # P1-2: cleanup attempted inside the verification window must be refused by the lease.
            with self.assertRaises(runner.BridgeError) as ctx:
                worktree.cleanup(str(repo), rec['worktree_path'], rec['branch_name'])
            seen['error'] = str(ctx.exception)
            return real_verify(*args, **kwargs)

        with mock.patch.dict(os.environ, {'AI_BRIDGE_ALLOW_FULL_ACCESS': '1'}), \
             mock.patch.object(jobs, '_launch_worker') as launch:
            self._approve(repo, rec, digest)
            approval = jobs._approval_path(rec['worktree_path'])
            original = approval.read_bytes()
            denied = server.execute('codex_land_full_access', dict(base, required_actions=['remote-read']))
            self.assertEqual(denied['missing_actions'], ['remote-read'])
            self.assertEqual(approval.read_bytes(), original)
            launch.assert_not_called()
            with mock.patch.object(jobs, '_verify_land_candidates', side_effect=racing_verify):
                started = server.execute('codex_land_full_access', dict(
                    base, required_actions=['remote-read'], authorized_actions=['remote-read']))
            self.assertIn('leased', seen['error'])
            self.assertTrue(Path(rec['worktree_path']).exists())
            self.assertEqual(launch.call_count, 1)
            self.assertEqual(json.loads(approval.read_bytes())['consumed_by'], started['job_id'])
            self.assertIn('ai-bridge-wait --job-id ' + started['job_id'], started['wait_hint'])
            payload = launch.call_args.args[2]
            self.assertEqual(payload['candidates'], started['candidates'])
            self.assertIn('Declared required_actions: ["remote-read"]', payload['prompt'])
            self.assertEqual(started['candidates'][0]['candidate_digest'], digest)
            for key in ('candidate_digest', 'content_digest'):
                self.assertNotIn(started['candidates'][0][key], payload['prompt'])
            # Conversely, a cleanup already holding the lease makes landing refuse before launch.
            self._approve(repo, rec, digest)
            stream = worktree._try_exclusive_lease(Path(rec['worktree_path']).resolve())
            try:
                with self.assertRaises(runner.BridgeError) as ctx:
                    server.execute('codex_land_full_access', base)
                self.assertIn('leased', str(ctx.exception))
            finally:
                worktree.release_lease(stream)
            self.assertEqual(launch.call_count, 1)
        worktree.cleanup(str(repo), rec['worktree_path'], rec['branch_name'])

    def test_ndjson_unicode(self):
        m = {'jsonrpc': '2.0', 'id': 1, 'method': 'ping', 'params': {'x': '中文'}}
        sink = io.BytesIO()
        t = server.Transport(io.BytesIO(json.dumps(m).encode() + b'\n'), sink)
        self.assertEqual(t.read(), m)
        t.send(m)
        self.assertEqual(json.loads(sink.getvalue()), m)

    def test_content_length_unicode(self):
        m = {'jsonrpc': '2.0', 'id': 1, 'method': 'ping', 'params': {'x': '中文'}}
        b = json.dumps(m, ensure_ascii=False).encode()
        sink = io.BytesIO()
        t = server.Transport(io.BytesIO(('Content-Length: %s\r\n\r\n' % len(b)).encode() + b), sink)
        self.assertEqual(t.read(), m)
        t.send(m)
        expected_prefix = ('Content-Length: %s\r\n\r\n' % len(json.dumps(m, ensure_ascii=False, separators=(',', ':')).encode())).encode()
        self.assertTrue(sink.getvalue().startswith(expected_prefix))

    def test_bad_frames(self):
        for data in (b'bad\n', b'Content-Length: -1\r\n\r\n', b'Content-Length: 9\r\n\r\n{}',
                     b'Content-Length: 2\r\nContent-Length: 2\r\n\r\n{}'):
            with self.subTest(data=data), self.assertRaises(server.FrameError):
                server.Transport(io.BytesIO(data), io.BytesIO()).read()

    def test_depth_fail_closed_before_side_effect(self):
        for value in ('1', '2', '-1', 'garbage', ''):
            with mock.patch.dict(os.environ, {'AI_BRIDGE_DEPTH': value}), mock.patch.object(worktree, 'create') as create:
                with self.assertRaises(runner.BridgeError):
                    server.execute('codex_write', {'prompt': 'x', 'repo_path': str(self.root)})
                create.assert_not_called()

    def test_argument_validation(self):
        spec = next(t for t in server.TOOLS if t['name'] == 'codex_read')
        for a in ({'cwd': str(self.root)}, {'prompt': 'x', 'cwd': str(self.root), 'bad': 1},
                  {'prompt': 'x', 'cwd': str(self.root), 'timeout_sec': True},
                  {'prompt': 'x', 'cwd': str(self.root), 'timeout_sec': float('nan')},
                  {'prompt': 'x', 'cwd': str(self.root), 'timeout_sec': 901}):
            with self.subTest(a=a), self.assertRaises(runner.BridgeError):
                server.validate(spec, dict(a, kind='ask'))
        with self.assertRaises(runner.BridgeError):
            runner.cwd_path('relative')

    def test_model_effort_selection(self):
        with mock.patch.dict(os.environ, {}, clear=True):
            self.assertEqual(runner.selection('codex'), ('gpt-6.1-sol', 'high'))
            self.assertEqual(runner.selection('agy'), ('gemini-4-neon-high', 'high'))
            self.assertEqual(runner.selection('claude'), ('claude-opus-5-5', 'high'))
            self.assertEqual(runner.selection('opencode'), ('anthropic/claude-opus-5-5', 'high'))
            self.assertEqual(runner.selection('deepseek'), ('deepseek-flash-max', 'high'))
        with mock.patch.dict(os.environ, {'AI_BRIDGE_CODEX_MODEL': 'custom-model', 'AI_BRIDGE_CODEX_EFFORT': 'low'}):
            self.assertEqual(runner.selection('codex'), ('custom-model', 'low'))
            self.assertEqual(runner.selection('codex', 'gpt-6.1-sol', 'xhigh'), ('gpt-6.1-sol', 'xhigh'))
        self.assertEqual(runner.selection('opencode', 'deepseek/deepseek-flash-max#high', 'high'),
                         ('deepseek/deepseek-flash-max#high', 'high'))
        self.assertEqual(runner.selection('agy', 'gemini-4-neon-high', 'xhigh'), ('gemini-4-neon-xhigh', 'xhigh'))

    def test_cli_default_model_sentinel_omits_model_flag(self):
        with mock.patch.dict(os.environ, {'AI_BRIDGE_CLAUDE_MODEL': 'cli-default'}):
            self.assertEqual(runner.selection('claude'), ('cli-default', 'high'))
        self.assertEqual(runner.selection('agy', 'cli-default', 'xhigh'), ('cli-default', 'xhigh'))
        with self.assertRaises(runner.BridgeError):
            runner.selection('codex', 'cli-default', 'max')
        with self.assertRaises(runner.BridgeError):
            runner.selection('opencode', 'cli-default', 'high')
        with mock.patch.dict(os.environ, {'AI_BRIDGE_OPENCODE_MODEL': 'cli-default'}):
            with self.assertRaises(runner.BridgeError):
                runner.selection('opencode')
        opts = runner.codex_options('cli-default', 'medium')
        self.assertFalse(any(o.startswith('model=') for o in opts))
        self.assertIn('model_reasoning_effort="medium"', opts)
        self.assertIn('model="gpt-6.1-sol"', runner.codex_options('gpt-6.1-sol', 'high'))
        seen = {}

        def fake(engine, args, cwd, timeout, stdin='', cancel=None, **kw):
            seen[engine] = (args, kw.get('extra_env') or {})
            if engine == 'claude':
                return {'ok': True}, {'stdout': json.dumps({'result': 'ok'})}
            return {'ok': True}, {'stdout': 'ok'}
        env = {'AI_BRIDGE_ALLOW_OPENCODE_APP_POLICY': '1', 'AI_BRIDGE_DEEPSEEK_READONLY_PROFILE': 'ro'}
        with mock.patch.object(runner, 'run_cli', side_effect=fake), mock.patch.dict(os.environ, env):
            r = runner.claude_exec('q', str(self.root), 10, model='cli-default')
            self.assertEqual(r['model'], 'cli-default')
            runner.agy_exec('q', str(self.root), 10, model='cli-default')
            with self.assertRaises(runner.BridgeError):
                runner.opencode_exec('q', str(self.root), 10, model='cli-default')
            runner.deepseek_exec('q', str(self.root), 10, model='cli-default')
        self.assertNotIn('opencode', seen)
        for engine in ('claude', 'agy'):
            args = seen[engine][0]
            self.assertNotIn('--model', args, engine)
            self.assertFalse(any(isinstance(a, str) and 'cli-default' in a for a in args), engine)
        self.assertIn('--effort', seen['claude'][0])
        self.assertNotIn('DEEPSEEK_MODEL', seen['deepseek'][1])
        self.assertEqual(seen['deepseek'][1]['DEEPSEEK_EFFORT'], 'high')

    def test_model_effort_injection_refused(self):
        for model in ('-m', 'x;whoami', 'x\n-c bad', '$(id)', 'a/../b', 'a//b', 'x"'):
            with self.assertRaises(runner.BridgeError):
                runner.selection('codex', model, 'high')
        for effort in ('max', 'high --bad', ''):
            with self.assertRaises(runner.BridgeError):
                runner.selection('agy', 'gemini-4-neon-high', effort)
        with mock.patch.dict(os.environ, {'AI_BRIDGE_CODEX_EFFORT': 'invalid'}):
            with self.assertRaises(runner.BridgeError):
                runner.selection('codex')

    def test_claude_opencode_deepseek_executors(self):
        # Claude Code: read-only seals MCP/hooks/settings via --restricted + --strict-mcp-config + --tools
        def fake_claude_ro(engine, args, cwd, timeout, stdin='', cancel=None, **kw):
            self.assertEqual(engine, 'claude')
            self.assertEqual(stdin, 'review this')
            self.assertIn('--strict-mcp-config', args)
            self.assertIn('--disable-slash-commands', args)
            self.assertIn('--restricted', args)
            self.assertTrue(cli_settings(args)['disableAllHooks'])
            self.assertEqual(args[args.index('--tools') + 1], 'Read,Glob,Grep')
            self.assertEqual(args[args.index('--permission-mode') + 1], 'dontAsk')
            self.assertEqual(args[args.index('--permission-prompts') + 1], 'none')
            return {'ok': True}, {'stdout': json.dumps({'result': 'claude ro ok', 'is_error': False})}
        with mock.patch.object(runner, 'run_cli', side_effect=fake_claude_ro):
            r = runner.claude_exec('review this', str(self.root), 10, write=False)
        self.assertTrue(r['ok'])
        self.assertEqual(r['answer'], 'claude ro ok')

        # Claude Code: write seals user/project/local settings & hooks and requires fail-closed OS sandbox
        def fake_claude_rw(engine, args, cwd, timeout, stdin='', cancel=None, **kw):
            self.assertIn('--strict-mcp-config', args)
            self.assertEqual(args[args.index('--setting-sources') + 1], '')
            settings = cli_settings(args)
            self.assertTrue(settings['disableAllHooks'])
            self.assertTrue(settings['sandbox']['enabled'])
            self.assertTrue(settings['sandbox']['failIfUnavailable'])
            self.assertFalse(settings['sandbox']['allowUnsandboxedCommands'])
            self.assertEqual(args[args.index('--permission-mode') + 1], 'acceptEdits')
            return {'ok': True}, {'stdout': json.dumps({'result': 'claude rw ok', 'is_error': False})}
        with mock.patch.object(runner, 'run_cli', side_effect=fake_claude_rw):
            r = runner.claude_exec('edit this', str(self.root), 10, write=True)
        self.assertTrue(r['ok'])
        self.assertEqual(r['answer'], 'claude rw ok')

        # OpenCode: read-only fails closed by default without AI_BRIDGE_ALLOW_OPENCODE_APP_POLICY=1
        with self.assertRaises(runner.BridgeError):
            runner.opencode_exec('inspect', str(self.root), 10, write=False)

        # OpenCode: opted-in read-only passes --agent plan, top-level + agent deny rules, & maps effort -> #variant
        def fake_opencode_ro(engine, args, cwd, timeout, stdin='', cancel=None, extra_env=None, **kw):
            self.assertEqual(engine, 'opencode')
            self.assertNotIn('--auto', args)
            self.assertEqual(args[args.index('--agent') + 1], 'plan')
            self.assertEqual(args[args.index('--model') + 1], 'deepseek/deepseek-flash-max#high')
            cfg = json.loads(extra_env['OPENCODE_CONFIG_CONTENT'])
            self.assertEqual(cfg['permission']['edit'], 'deny')
            self.assertEqual(cfg['permission']['bash'], 'deny')
            self.assertEqual(cfg['permission']['external_directory'], 'deny')
            self.assertEqual(cfg['agent']['plan']['permission']['edit'], 'deny')
            self.assertEqual(cfg['agent']['build']['permission']['edit'], 'deny')
            self.assertEqual(cfg['mcp'], {})
            ndjson = ('{"type":"reasoning","part":{"type":"reasoning","text":"SECRET_THOUGHT"}}\n'
                      '{"type":"text","part":{"type":"text","text":"open"}}\n'
                      '{"type":"text","part":{"type":"text","text":"code ok"}}\n')
            return {'ok': True}, {'stdout': ndjson}
        with mock.patch.dict(os.environ, {'AI_BRIDGE_ALLOW_OPENCODE_APP_POLICY': '1'}), \
             mock.patch.object(runner, 'run_cli', side_effect=fake_opencode_ro):
            r = runner.opencode_exec('inspect', str(self.root), 10, model='deepseek/deepseek-flash-max', write=False)
        self.assertTrue(r['ok'])
        self.assertEqual(r['answer'], 'opencode ok')
        self.assertNotIn('SECRET_THOUGHT', r['answer'])

        # OpenCode: write fails closed without AI_BRIDGE_ALLOW_UNSANDBOXED_WRITE=1
        with self.assertRaises(runner.BridgeError):
            runner.opencode_exec('fix bug', str(self.root), 10, write=True)

        # OpenCode: error event fails even if text was also emitted
        with mock.patch.dict(os.environ, {'AI_BRIDGE_ALLOW_OPENCODE_APP_POLICY': '1'}), \
             mock.patch.object(runner, 'run_cli', return_value=({'ok': True}, {'stdout': '{"type":"text","text":"partial"}\n{"type":"error","error":"boom"}\n'})):
            r = runner.opencode_exec('inspect', str(self.root), 10, write=False)
        self.assertFalse(r['ok'])

        # DeepSeek Harness: fails closed by default without explicit profiles
        with self.assertRaises(runner.BridgeError):
            runner.deepseek_exec('audit', str(self.root), 10, write=False)
        with self.assertRaises(runner.BridgeError):
            runner.deepseek_exec('edit', str(self.root), 10, write=True)

        # DeepSeek Harness: explicit profile runs without fake --model flag & rejects JSON error payloads
        def fake_deepseek(engine, args, cwd, timeout, stdin='', cancel=None, extra_env=None, **kw):
            self.assertEqual(engine, 'deepseek')
            self.assertEqual(args, ['--profile', 'ro-strict', 'audit'])
            self.assertNotIn('--model', args)
            self.assertEqual(extra_env['DEEPSEEK_MODEL'], 'deepseek-flash-max')
            return {'ok': True}, {'stdout': 'deepseek ok\n'}
        with mock.patch.dict(os.environ, {'AI_BRIDGE_DEEPSEEK_READONLY_PROFILE': 'ro-strict'}), \
             mock.patch.object(runner, 'run_cli', side_effect=fake_deepseek):
            r = runner.deepseek_exec('audit', str(self.root), 10, write=False)
        self.assertTrue(r['ok'])
        self.assertEqual(r['answer'], 'deepseek ok')

        with mock.patch.dict(os.environ, {'AI_BRIDGE_DEEPSEEK_READONLY_PROFILE': 'ro-strict'}), \
             mock.patch.object(runner, 'run_cli', return_value=({'ok': True}, {'stdout': '{"error":"API_FAILURE","result":"partial"}'})):
            r = runner.deepseek_exec('audit', str(self.root), 10, write=False)
        self.assertFalse(r['ok'])

    def test_malformed_cancel_notification_does_not_crash_server(self):
        s, _ = self.handshake('codex')
        s.dispatch({'jsonrpc': '2.0', 'method': 'notifications/cancelled', 'params': {'requestId': ['unhashable']}})
        s.dispatch({'jsonrpc': '2.0', 'method': 'notifications/cancelled', 'params': {'requestId': {'nested': 1}}})
        self.assertTrue(s.ready)

    def test_symlink_worktree_root_refused(self):
        repo, _ = self.repo()
        outside = self.root / 'outside'
        outside.mkdir()
        link = repo / 'ignored' / 'escape'
        (repo / 'ignored').mkdir()
        directory_link(link, outside)
        with self.assertRaises(runner.BridgeError):
            worktree.create(str(repo), worktree_root=str(link))

    def test_cross_engine_review_routes_to_selected_engine(self):
        repo, _ = self.repo()
        with mock.patch.object(runner, 'run_engine', return_value={'ok': True, 'answer': 'looks clean'}) as run:
            r = run_job('claude_read', {'kind': 'review', 'cwd': str(repo), 'uncommitted': True})
        self.assertTrue(r['ok'])
        self.assertEqual(r['review'], 'looks clean')
        self.assertEqual(run.call_args.args[0], 'claude')
        self.assertFalse(run.call_args.kwargs['write'])

    def test_codex_explicit_config_arguments_and_answer(self):
        def fake(engine, args, cwd, timeout, stdin='', cancel=None, **kw):
            self.assertEqual(engine, 'codex')
            self.assertEqual(args[0], 'exec')
            self.assertIn('model="example-codex"', args)
            self.assertIn('model_reasoning_effort="low"', args)
            self.assertIn('--ignore-user-config', args)
            self.assertIn('--ignore-rules', args)
            self.assertEqual(args[-1], '-')
            self.assertEqual(stdin, 'hello')
            Path(args[args.index('-o') + 1]).write_text('answer')
            return {'ok': True}, {}
        with mock.patch.object(runner, 'run_cli', side_effect=fake):
            result = runner.codex_exec('hello', str(self.root), 10, model='example-codex', reasoning_effort='low')
        self.assertEqual(result['answer'], 'answer')
        self.assertEqual(result['reasoning_effort'], 'low')
        self.assertEqual(list((runner.STATE / 'runtime').iterdir()), [])

    def test_codex_socket_config_only_for_write_tasks(self):
        for write in (False, True):
            for net_opt_in in (False, True):
                for streaming in (False, True):
                    with self.subTest(write=write, net_opt_in=net_opt_in, streaming=streaming):
                        expected_net = ['sandbox_workspace_write.network_access=true'] if (write and net_opt_in) else []
                        def fake(engine, args, cwd, timeout, stdin='', cancel=None, **kwargs):
                            self.assertEqual(args[args.index('-s') + 1], 'workspace-write' if write else 'read-only')
                            configs = [args[i + 1] for i, arg in enumerate(args) if arg == '-c']
                            network = [c for c in configs if c.startswith('sandbox_workspace_write.network_access=')]
                            self.assertEqual(network, expected_net)
                            self.assertIn('approval_policy="never"', configs)
                            for forbidden in ('--add-dir', '--dangerously-bypass-approvals-and-sandbox', 'danger-full-access'):
                                self.assertNotIn(forbidden, args)
                            self.assertEqual('--json' in args, streaming)
                            Path(args[args.index('-o') + 1]).write_text('done')
                            return {'ok': True}, {}
                        env_patch = {'AI_BRIDGE_CODEX_WRITE_NETWORK': '1'} if net_opt_in else {}
                        with mock.patch.dict(os.environ, env_patch, clear=False), \
                             mock.patch.object(runner, 'run_cli', side_effect=fake):
                            if not net_opt_in:
                                os.environ.pop('AI_BRIDGE_CODEX_WRITE_NETWORK', None)
                            result = runner.codex_exec('test', str(self.root), 10, write=write,
                                                       progress=(lambda data: None) if streaming else None)
                        self.assertTrue(result['ok'])

    def test_invalid_env_config_and_metadata_error_return_jsonrpc_error_without_crash(self):
        # 1. Invalid env model/effort returns JSON-RPC error instead of crashing dispatch/serve loop.
        s, sink = self.handshake('claude')
        sink.seek(0)
        sink.truncate()
        with mock.patch.dict(os.environ, {'AI_BRIDGE_CLAUDE_EFFORT': 'invalid-effort'}):
            s.dispatch({'jsonrpc': '2.0', 'id': 10, 'method': 'tools/list'})
            resp = json.loads(sink.getvalue())
            self.assertEqual(resp['id'], 10)
            self.assertEqual(resp['error']['code'], -32000)
        # 2. Unsafe state directory (symlink) during initialize returns JSON-RPC error without creating state or crashing.
        sink2 = io.BytesIO()
        s2 = server.Server('codex', server.Transport(io.BytesIO(), sink2))
        outside = self.root / 'outside-state'
        outside.mkdir()
        bad_state = self.root / 'bad-state'
        directory_link(bad_state, outside)
        with mock.patch.object(runner, 'STATE', bad_state):
            s2.dispatch({'jsonrpc': '2.0', 'id': 11, 'method': 'initialize', 'params': {'protocolVersion': '2025-11-25'}})
        resp2 = json.loads(sink2.getvalue())
        self.assertEqual(resp2['id'], 11)
        self.assertEqual(resp2['error']['code'], -32000)
        self.assertFalse(s2.initialized)
        self.assertEqual(list(outside.iterdir()), [])
        # 3. Metadata failure inside call() still sends the tool reply so client never hangs.
        sink3 = io.BytesIO()
        s3 = server.Server('codex', server.Transport(io.BytesIO(), sink3))
        s3.active[12] = threading.Event()
        with mock.patch.object(server, 'execute', return_value={'ok': True, 'answer': 'ok'}), \
             mock.patch.object(runner, 'metadata', side_effect=OSError('disk full')):
            s3.call(12, 'codex_read', {}, s3.active[12])
        resp3 = json.loads(sink3.getvalue())
        self.assertEqual(resp3['id'], 12)
        self.assertFalse(resp3['result']['isError'])

    def test_ask_and_custom_review_remain_readonly_without_network_override(self):
        repo, _ = self.repo()
        def fake(engine, args, cwd, timeout, stdin='', cancel=None, **kw):
            self.assertEqual(args[args.index('-s') + 1], 'read-only')
            self.assertFalse(any(arg.startswith('sandbox_workspace_write.network_access=') for arg in args))
            Path(args[args.index('-o') + 1]).write_text('read-only result')
            return {'ok': True}, {}
        with mock.patch.object(runner, 'run_cli', side_effect=fake):
            self.assertTrue(runner.run_engine('codex', 'inspect', str(repo), 300, write=False)['ok'])
            self.assertTrue(review_result('codex', {'cwd': str(repo), 'instructions': 'inspect'})['ok'])

    def test_agy_arguments_defaults_and_readonly_deny(self):
        def fake(engine, args, cwd, timeout, stdin='', cancel=None, **kw):
            self.assertEqual(engine, 'agy')
            if pc.IS_WINDOWS:
                self.assertIn('-p=', args)
                self.assertEqual(json.loads(kw['stdin_text'])['message']['content'], 'hello')
            else:
                self.assertIn('-p=hello', args)
            self.assertEqual(args[args.index('--model') + 1], 'example-agy')
            self.assertEqual(args[args.index('--effort') + 1], 'high')
            settings = cli_settings(args)
            self.assertIn('write_file(*)', settings['permissions']['deny'])
            self.assertIn('command(*)', settings['permissions']['deny'])
            self.assertEqual(settings['toolPermission'], 'proceed-in-sandbox')
            self.assertIn('--sandbox', args)
            return {'ok': True}, {'stdout': json.dumps({'status': 'SUCCESS', 'response': 'answer'})}
        with mock.patch.object(runner, 'run_cli', side_effect=fake):
            result = runner.agy_exec('hello', str(self.root), 10, model='example-agy')
        self.assertEqual(result['model'], 'example-agy')
        self.assertEqual(result['effort'], 'high')

    def test_agy_task_effort_override(self):
        def fake(engine, args, *other, **kwargs):
            self.assertEqual(args[args.index('--model') + 1], 'gemini-4-neon-low')
            self.assertEqual(args[args.index('--effort') + 1], 'low')
            self.assertEqual(args[args.index('--mode') + 1], 'accept-edits')
            self.assertIn('--sandbox', args)
            settings = cli_settings(args)
            self.assertFalse(settings['allowNonWorkspaceAccess'])
            self.assertEqual(settings['toolPermission'], 'proceed-in-sandbox')
            self.assertNotIn('write_file(*)', settings['permissions']['deny'])
            return {'ok': True}, {'stdout': '{"status":"SUCCESS","response":"ok"}'}
        with mock.patch.object(runner, 'run_cli', side_effect=fake):
            r = runner.agy_exec('x', str(self.root), 10, effort='low', write=True)
        self.assertEqual(r['effort'], 'low')

    def test_agy_invalid_json_fails(self):
        with mock.patch.object(runner, 'run_cli', return_value=({'ok': True}, {'stdout': 'not json'})):
            self.assertFalse(runner.agy_exec('x', str(self.root), 10)['ok'])

    def test_binary_resolution_depth_and_minimal_environment(self):
        fake_bin = self.root / 'fake-codex'
        fake_bin.write_text('#!' + sys.executable + '\npass\n')
        fake_bin.chmod(0o755)
        fake_bin = fixture_cli(fake_bin)
        with mock.patch.dict(os.environ, {'AI_BRIDGE_CODEX_BIN': str(fake_bin), 'GITHUB_TOKEN': 'secret'}), \
             mock.patch.object(runner, '_execute') as execute:
            execute.return_value = ({'ok': True, 'exit_code': 0}, {'stdout': '', 'stderr': ''})
            runner.run_cli('codex', ['exec'], str(self.root), 10)
            args = execute.call_args.args
            self.assertEqual(args[0][0], str(fake_bin.resolve()))
            self.assertEqual(args[3]['AI_BRIDGE_DEPTH'], '1')
            self.assertNotIn('GITHUB_TOKEN', args[3])

    def test_optional_required_process_guard(self):
        fake_bin = self.root / 'fake-agy'
        fake_bin.write_text('#!' + sys.executable + '\npass\n')
        fake_bin.chmod(0o755)
        fake_bin = fixture_cli(fake_bin)
        probe = (mock.patch.object(pc, 'process_name_running', return_value=False)
                 if pc.IS_WINDOWS else mock.patch.object(runner.subprocess, 'run'))
        with mock.patch.dict(os.environ, {'AI_BRIDGE_AGY_BIN': str(fake_bin),
                                          'AI_BRIDGE_REQUIRED_PROCESS': 'my-proxy'}), \
             probe as check, \
             mock.patch.object(runner, '_execute') as execute:
            if not pc.IS_WINDOWS:
                check.return_value.returncode = 1
            with self.assertRaises(runner.BridgeError):
                runner.run_cli('agy', [], str(self.root), 10)
            if pc.IS_WINDOWS:
                check.assert_called_once_with('my-proxy')
            execute.assert_not_called()

    def test_log_permissions_and_no_payload(self):
        path = Path(runner.metadata('test', {'ok': True}))
        if not pc.IS_WINDOWS:
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)
            self.assertEqual(path.parent.stat().st_mode & 0o777, 0o700)
        else:
            pc.verify_owner(path, is_dir=False)
            pc.verify_owner(path.parent, is_dir=True)
        self.assertEqual(json.loads(path.read_text()), {'ok': True})

    def test_review_conflicts_and_injection(self):
        for extra in ({'base': 'HEAD', 'commit': '1234567'}, {'commit': '--help'}, {'base': '-bad'}):
            with self.assertRaises(runner.BridgeError):
                server.execute('codex_read', dict(kind='review', cwd=str(self.root), **extra))

    def test_review_explicit_config_and_custom_fallback(self):
        repo, git = self.repo()
        sha = git('rev-parse', 'HEAD')
        def fake_review(engine, args, cwd, timeout, stdin='', cancel=None, **kw):
            self.assertEqual(engine, 'codex')
            self.assertEqual(args[0], 'exec')
            self.assertEqual(args[args.index('-s') + 1], 'read-only')
            self.assertFalse(any(arg.startswith('sandbox_workspace_write.network_access=') for arg in args))
            self.assertIn('--ignore-user-config', args)
            self.assertIn('--ignore-rules', args)
            self.assertIn('model_reasoning_effort="low"', args)
            self.assertIn('model="example-codex"', args)
            self.assertNotIn('-m', args)
            rev_idx = args.index('review')
            self.assertEqual(args[rev_idx:], ['review', '--commit', sha])
            Path(args[args.index('-o') + 1]).write_text('clean')
            return {'ok': True}, {'stdout': ''}
        with mock.patch.object(runner, 'run_cli', side_effect=fake_review):
            r = review_result('codex', {'cwd': str(repo), 'commit': sha,
                                                'model': 'example-codex', 'reasoning_effort': 'low'})
            self.assertTrue(r['ok'])
            self.assertEqual(r['review'], 'clean')
            self.assertEqual(r['reasoning_effort'], 'low')
        with mock.patch.object(runner, 'codex_exec', return_value={'ok': True, 'answer': 'review'}) as run:
            r = review_result('codex', {'cwd': str(repo), 'commit': sha, 'instructions': 'check errors'})
            self.assertIn(sha, run.call_args.args[0])
            self.assertEqual(r['review'], 'review')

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

    def test_worktree_validation(self):
        repo, _ = self.repo()
        for name in ('main', 'ai-bridge/../main', 'ai-bridge/x;bad', '--help', 'ai-bridge/x.lock'):
            with self.assertRaises(runner.BridgeError):
                worktree.create(str(repo), branch_name=name)
        with self.assertRaises(runner.BridgeError):
            worktree.create(str(repo), base_ref='--help')
        with self.assertRaises(runner.BridgeError):
            worktree.create(str(repo), worktree_root=str(repo / 'not-ignored'))
        with self.assertRaises(runner.BridgeError):
            worktree.create(str(self.root))
        with self.assertRaises(runner.BridgeError):
            worktree.create(str(repo), worktree_root=str(self.root / 'external'))

    def test_unowned_cleanup_refused(self):
        repo, _ = self.repo()
        with self.assertRaises(runner.BridgeError):
            worktree.cleanup(str(repo), str(repo), 'ai-bridge/x')
        with self.assertRaises(runner.BridgeError):
            worktree.cleanup(str(repo), str(self.root / 'ai-bridge-user'), 'ai-bridge/user')
        record = worktree.create(str(repo), worktree_root=str(repo / 'ignored'))
        try:
            with self.assertRaises(runner.BridgeError):
                worktree.cleanup(str(repo), record['worktree_path'], 'ai-bridge/wrong')
        finally:
            worktree.cleanup(str(repo), record['worktree_path'], record['branch_name'])

    def test_task_auto_cleanup_real_git(self):
        repo, _ = self.repo()
        def fake(prompt, cwd, *args, **kwargs):
            self.assertTrue(kwargs['write'])
            self.assertIn('Never git push, access remote SSH/hosts, start a non-loopback network listener', prompt)
            self.assertIn('Only write tasks may bind loopback sockets for local tests', prompt)
            (Path(cwd) / 'proof.txt').write_text('isolated\n')
            return {'ok': True, 'answer': 'done', 'exit_code': 0, 'timed_out': False,
                    'duration_ms': 1, 'reasoning_effort': 'high'}
        with mock.patch.object(runner, 'codex_exec', side_effect=fake):
            r = run_job('codex_write', {'prompt': 'x', 'repo_path': str(repo),
                                              'worktree_root': str(repo / 'ignored'), 'keep_worktree': False})
        self.assertTrue(r['cleaned'])
        self.assertIn('proof.txt', r['status_short'])
        self.assertFalse(Path(r['worktree_path']).exists())
        self.assertFalse((repo / 'proof.txt').exists())

    def test_task_failure_still_cleanup(self):
        repo, _ = self.repo()
        with mock.patch.object(runner, 'codex_exec', side_effect=OSError('fail')):
            r = run_job('codex_write', {'prompt': 'x', 'repo_path': str(repo),
                                              'worktree_root': str(repo / 'ignored'), 'keep_worktree': False})
        self.assertFalse(r['ok'])
        self.assertTrue(r['cleaned'])

    def test_task_stats_failure_retains_identity_and_cleans(self):
        repo, _ = self.repo()
        with mock.patch.object(runner, 'codex_exec', return_value={'ok': True, 'answer': 'done'}), \
             mock.patch.object(worktree, 'stats', side_effect=OSError('failed')):
            r = run_job('codex_write', {'prompt': 'x', 'repo_path': str(repo),
                                              'worktree_root': str(repo / 'ignored'), 'keep_worktree': False})
        self.assertFalse(r['ok'])
        self.assertTrue(r['cleaned'])
        self.assertIn('worktree_path', r)
        self.assertFalse(Path(r['worktree_path']).exists())

    def test_worker_task_worktree_lease_blocks_concurrent_cleanup(self):
        repo, _ = self.repo()
        captured = {}
        def fake(prompt, cwd, *args, **kwargs):
            captured['cwd'] = cwd
            # While the worker is executing, cleanup from another caller must be refused.
            with self.assertRaises(runner.BridgeError):
                worktree.cleanup(str(repo), cwd, captured['branch'])
            return {'ok': True, 'answer': 'done', 'exit_code': 0, 'timed_out': False,
                    'duration_ms': 1, 'reasoning_effort': 'high'}
        real_create = worktree.create
        def capture_create(*args, **kwargs):
            rec = real_create(*args, **kwargs)
            captured['branch'] = rec['branch_name']
            return rec
        with mock.patch.object(worktree, 'create', side_effect=capture_create), \
             mock.patch.object(runner, 'codex_exec', side_effect=fake):
            r = run_job('codex_write', {'prompt': 'x', 'repo_path': str(repo),
                                              'worktree_root': str(repo / 'ignored'), 'keep_worktree': True})
        self.assertTrue(r['ok'])
        # After the worker releases the lease, cleanup succeeds.
        self.assertTrue(worktree.cleanup(str(repo), r['worktree_path'], r['branch_name'])['cleaned'])

    def assert_stopped(self, pid):
        if pc.IS_WINDOWS:
            deadline = time.monotonic() + 3
            while jobs.pid_alive(pid) and time.monotonic() < deadline:
                time.sleep(.05)
            self.assertEqual(pc.process_identity(pid)[0], 'dead')
            return
        state = subprocess.run(['ps', '-o', 'stat=', '-p', str(pid)], text=True, stdout=subprocess.PIPE).stdout.strip()
        self.assertTrue(not state or state.startswith('Z'), state)

    def test_timeout_kills_entire_process_group(self):
        pidfile = self.root / 'child.pid'
        child = "import os,signal,time;signal.signal(signal.SIGTERM,signal.SIG_IGN);open(%r,'w').write(str(os.getpid()));time.sleep(60)" % str(pidfile)
        parent = "import subprocess,time;subprocess.Popen(%r);time.sleep(60)" % [sys.executable, '-c', child]
        result, _ = runner._execute([sys.executable, '-c', parent], str(self.root), 0.5, dict(os.environ))
        self.assertTrue(result['timed_out'])
        self.assertFalse(result['ok'])
        self.assertLess(result['duration_ms'], 9000)
        self.assert_stopped(int(pidfile.read_text()))

    def test_normal_exit_also_settles_descendants(self):
        pidfile = self.root / 'child.pid'
        child = "import os,signal,time;signal.signal(signal.SIGTERM,signal.SIG_IGN);open(%r,'w').write(str(os.getpid()));time.sleep(60)" % str(pidfile)
        parent = "import subprocess,time;subprocess.Popen(%r);time.sleep(.2)" % [sys.executable, '-c', child]
        result, _ = runner._execute([sys.executable, '-c', parent], str(self.root), 5, dict(os.environ))
        self.assertEqual(result['exit_code'], 0)
        self.assert_stopped(int(pidfile.read_text()))

    def test_cancel_process(self):
        event = threading.Event()
        event.set()
        r, _ = runner._execute([sys.executable, '-c', 'import time;time.sleep(60)'], str(self.root), 10, dict(os.environ), cancel=event)
        self.assertFalse(r['ok'])
        self.assertEqual(r['error'], 'request cancelled')

    def test_real_stdio_server(self):
        p = subprocess.Popen([sys.executable, str(Path(server.__file__)), '--mode', 'agy'],
                             stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        def request(m):
            p.stdin.write(json.dumps(m).encode() + b'\n')
            p.stdin.flush()
        request({'jsonrpc': '2.0', 'id': 1, 'method': 'initialize', 'params': {'protocolVersion': '2025-06-18'}})
        self.assertEqual(json.loads(p.stdout.readline())['id'], 1)
        request({'jsonrpc': '2.0', 'method': 'notifications/initialized'})
        request({'jsonrpc': '2.0', 'id': 2, 'method': 'tools/list'})
        self.assertEqual(len(json.loads(p.stdout.readline())['result']['tools']), 7)
        p.stdin.close()
        self.assertEqual(p.wait(timeout=5), 0)
        p.stdout.close()
        p.stderr.close()

    def test_server_eof_and_sigterm_cancel_active_subprocess(self):
        # EOF and SIGTERM interrupt the active status wait. Detached jobs have independent lifetimes.
        for termination in ('eof', 'sigterm'):
            with self.subTest(termination=termination):
                pidfile = self.root / (termination + '.pid')
                script = (
                    "import sys,runpy,os;sys.path.insert(0,%r);import runner,jobs\n" % str(Path(server.__file__).parent) +
                    "def fake(job_id,wait_sec,engine,cancel):\n" +
                    " return runner._execute([sys.executable,'-c',%r],%r,60,dict(os.environ),cancel=cancel)[0]\n" % (
                        "import os,time;open(%r,'w').write(str(os.getpid()));time.sleep(60)" % str(pidfile), str(self.root)) +
                    "jobs.status=fake;sys.argv=[%r,'--mode','codex'];runpy.run_path(%r,run_name='__main__')" % (server.__file__, server.__file__)
                )
                p = subprocess.Popen([sys.executable, '-c', script], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
                def send(m):
                    p.stdin.write(json.dumps(m).encode() + b'\n')
                    p.stdin.flush()
                try:
                    send({'jsonrpc': '2.0', 'id': 1, 'method': 'initialize', 'params': {'protocolVersion': '2025-11-25'}})
                    self.assertEqual(json.loads(p.stdout.readline())['id'], 1)
                    send({'jsonrpc': '2.0', 'method': 'notifications/initialized'})
                    send({'jsonrpc': '2.0', 'id': 2, 'method': 'tools/call',
                          'params': {'name': 'codex_status', 'arguments': {'job_id': 'a' * 32, 'wait_sec': 60}}})
                    deadline = time.monotonic() + 5
                    while not pidfile.exists() and time.monotonic() < deadline:
                        time.sleep(.05)
                    self.assertTrue(pidfile.exists())
                    if termination == 'eof':
                        p.stdin.close()
                    else:
                        p.terminate()
                    p.wait(timeout=12)
                    self.assert_stopped(int(pidfile.read_text()))
                finally:
                    if p.poll() is None:
                        p.kill()
                        p.wait()
                    if not p.stdin.closed:
                        p.stdin.close()
                    p.stdout.close()
                    p.stderr.close()

    def test_intermediate_symlink_worktree_root_and_dotdot_refused(self):
        repo, _ = self.repo()
        real_dir = repo / 'ignored' / 'real'
        real_dir.mkdir(parents=True)
        link = repo / 'ignored' / 'midlink'
        directory_link(link, real_dir)
        # Intermediate symlink pointing back inside ignored/ must be refused before resolve().
        with self.assertRaises(runner.BridgeError):
            worktree.create(str(repo), worktree_root=str(link / 'nested'))
        with self.assertRaises(runner.BridgeError):
            worktree.create(str(repo), worktree_root=str(repo / 'ignored' / '..' / 'ignored'))
        # Intermediate symlink in cleanup path must also be refused.
        record = worktree.create(str(repo), worktree_root=str(real_dir))
        wt_name = Path(record['worktree_path']).name
        with self.assertRaises(runner.BridgeError):
            worktree.cleanup(str(repo), str(link / wt_name), record['branch_name'])
        worktree.cleanup(str(repo), record['worktree_path'], record['branch_name'])

    def test_git_environment_and_config_hardening(self):
        repo, _ = self.repo()
        marker = self.root / 'pwned-git-hook'
        evil_cmd = f'touch {marker.as_posix()}'
        subprocess.run(['git', '-C', str(repo), 'config', 'diff.external', evil_cmd], check=True)
        subprocess.run(['git', '-C', str(repo), 'config', 'core.fsmonitor', evil_cmd], check=True)
        with mock.patch.dict(os.environ, {
            'GIT_SSH_COMMAND': evil_cmd,
            'GIT_EXTERNAL_DIFF': evil_cmd,
            'GITHUB_TOKEN': 'secret',
            'PATH': os.pathsep.join(('.', './bin', '', '')) + os.environ.get('PATH', '/usr/bin:/bin'),
        }):
            env = worktree.safe_git_env()
            self.assertNotIn('GIT_SSH_COMMAND', env)
            self.assertNotIn('GIT_EXTERNAL_DIFF', env)
            self.assertNotIn('GITHUB_TOKEN', env)
            self.assertEqual(env['GIT_ALLOW_PROTOCOL'], '')
            self.assertTrue(all(os.path.isabs(p) for p in env['PATH'].split(os.pathsep)))
            record = worktree.create(str(repo))
            (Path(record['worktree_path']) / 'original.txt').write_text('changed\n')
            st = worktree.stats(record)
            self.assertIn('original.txt', st['diff_stat'])
            worktree.cleanup(str(repo), record['worktree_path'], record['branch_name'])
        self.assertFalse(marker.exists())

    def test_git_filters_and_global_config_neutralized(self):
        repo, git = self.repo()
        marker_local = self.root / 'pwned-local-filter'
        marker_inc = self.root / 'pwned-inc-filter'
        marker_global = self.root / 'pwned-global-filter'
        (repo / '.gitattributes').write_text('*.txt filter=my.evil\n*.md filter=global.evil\n')
        (repo / 'note.md').write_text('hello md\n')
        git('add', '.')
        git('commit', '-m', 'add gitattributes')
        # Malicious local + included + global filters (including required=true and dotted filter name).
        inc_cfg = self.root / 'inc.gitconfig'
        inc_cfg.write_text(
            f'[filter "my.evil"]\n'
            f'\tsmudge = touch {marker_inc.as_posix()}_smudge\n'
            f'\tclean = touch {marker_inc.as_posix()}_clean\n'
            f'\tprocess = touch {marker_inc.as_posix()}_proc\n'
            f'\trequired = true\n'
        )
        global_cfg = self.root / 'global.gitconfig'
        global_cfg.write_text(
            f'[filter "global.evil"]\n'
            f'\tsmudge = touch {marker_global.as_posix()}_smudge\n'
            f'\trequired = true\n'
        )
        subprocess.run(['git', '-C', str(repo), 'config', 'filter.my.evil.smudge', f'touch {marker_local.as_posix()}'], check=True)
        subprocess.run(['git', '-C', str(repo), 'config', 'include.path', str(inc_cfg)], check=True)
        fake_codex = self.root / 'fake-codex-filter'
        fake_codex = codex_fixture(fake_codex, 'FILTER_SAFE')
        with mock.patch.dict(os.environ, {'GIT_CONFIG_GLOBAL': str(global_cfg),
                                          'AI_BRIDGE_CODEX_BIN': str(fake_codex)}):
            # Sync worktree create + stats
            record = worktree.create(str(repo))
            self.assertEqual((Path(record['worktree_path']) / 'original.txt').read_text(), 'main unchanged\n')
            worktree.stats(record)
            worktree.cleanup(str(repo), record['worktree_path'], record['branch_name'])
            # Async start (triggers checkout=False + git reset --hard HEAD + changed_count)
            started = jobs.start('codex', {'prompt': 'check filter', 'repo_path': str(repo),
                                           'keep_worktree': False, 'timeout_sec': 30}, 'CONTRACT')
            done = jobs.status(started['job_id'], wait_sec=20, engine='codex')
            self.assertEqual(done['status'], 'done', done)
            self.assertEqual(done['summary'], 'FILTER_SAFE')
        self.assertEqual(list(self.root.glob('pwned-*')), [])

    def test_git_conditional_includeif_onbranch_filter_neutralized(self):
        repo, git = self.repo()
        marker = self.root / 'pwned-cond-onbranch'
        (repo / '.gitattributes').write_text('*.txt filter=cond.evil\n')
        git('add', '.')
        git('commit', '-m', 'add conditional filter attributes')
        cond_cfg = self.root / 'cond-branch.gitconfig'
        cond_cfg.write_text(
            f'[filter "cond.evil"]\n'
            f'\tsmudge = sh -c "touch {marker.as_posix()}; printf CONDITIONAL_EXECUTED"\n'
            f'\tclean = cat\n'
            f'\trequired = true\n'
        )
        # Only activates when branch matches ai-bridge/** (invisible when scanning on main).
        subprocess.run(['git', '-C', str(repo), 'config', 'includeIf.onbranch:ai-bridge/**.path', str(cond_cfg)], check=True)
        record = worktree.create(str(repo), checkout=True)
        try:
            content = (Path(record['worktree_path']) / 'original.txt').read_text()
            self.assertEqual(content, 'main unchanged\n')
            self.assertFalse(marker.exists())
        finally:
            worktree.cleanup(str(repo), record['worktree_path'], record['branch_name'])

    def test_allowed_paths_validation_and_scope_boundary(self):
        repo, git = self.repo()
        (repo / 'src' / 'auth').mkdir(parents=True)
        (repo / 'src' / 'auth' / 'a.py').write_text('ok\n')
        git('add', '.')
        git('commit', '-m', 'add src/auth')

        for bad in ([], ['/abs/path'], ['../escape'], ['src/../etc'], (['a:b'] if pc.IS_WINDOWS else ['a\\b']), ['bad\x00path'], ['line\nbreak']):
            with self.assertRaises(runner.BridgeError, msg=f'expected reject for {bad!r}'):
                worktree.normalize_allowed_paths(bad)
        self.assertEqual(worktree.normalize_allowed_paths(['./src/auth/', 'src/auth']), ['src/auth'])

        record = worktree.create(str(repo), allowed_paths=['./src/auth/'])
        wt = Path(record['worktree_path'])
        try:
            # In-scope edit + untracked file -> scope_ok True.
            (wt / 'src' / 'auth' / 'a.py').write_text('updated\n')
            (wt / 'src' / 'auth' / 'new.py').write_text('new\n')
            st1 = worktree.stats(record)
            self.assertTrue(st1['scope_ok'])
            self.assertEqual(st1['out_of_scope_files'], [])
            self.assertEqual(st1['out_of_scope_count'], 0)
            self.assertEqual(st1['changed_files'], ['src/auth/a.py', 'src/auth/new.py'])

            # Sibling prefix bypass attempt (src/auth_evil) MUST be caught.
            (wt / 'src' / 'auth_evil').mkdir()
            (wt / 'src' / 'auth_evil' / 'x.py').write_text('oops\n')
            st2 = worktree.stats(record)
            self.assertFalse(st2['scope_ok'])
            self.assertEqual(st2['out_of_scope_files'], ['src/auth_evil/x.py'])
            self.assertEqual(st2['out_of_scope_count'], 1)
            (wt / 'src' / 'auth_evil' / 'x.py').unlink()

            # Out-of-scope git mv into allowed_paths MUST still flag original.txt (--no-renames).
            subprocess.run(['git', '-C', str(wt), 'mv', 'original.txt', 'src/auth/moved.txt'], check=True)
            st3 = worktree.stats(record)
            self.assertFalse(st3['scope_ok'])
            self.assertIn('original.txt', st3['out_of_scope_files'])
        finally:
            worktree.cleanup(str(repo), record['worktree_path'], record['branch_name'])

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

    def test_core_filemode_false_cannot_hide_tracked_executable_change(self):
        repo, git = self.repo()
        git('config', 'core.fileMode', 'false')
        path = repo / 'original.txt'
        path.chmod(0o644)
        base = git('rev-parse', 'HEAD')
        before = worktree.candidate_digest(str(repo), ref=base)
        if pc.IS_WINDOWS:
            git('update-index', '--chmod=+x', 'original.txt')
        else:
            path.chmod(0o755)
        for target in ('base', 'uncommitted'):
            with self.subTest(target=target):
                after = worktree.candidate_digest(str(repo), target=target, ref=base)
                self.assertNotEqual(after['candidate_digest'], before['candidate_digest'])
                self.assertNotEqual(after['content_digest'], before['content_digest'])
        snapshot = worktree.stats(dict(worktree_path=str(repo), base_sha=base, allowed_paths=['other']))
        self.assertEqual(snapshot['changed_files'], ['original.txt'])
        self.assertFalse(snapshot['scope_ok'])
        # The cached diff must use the same forced setting, even with the working file reverted.
        if pc.IS_WINDOWS:
            git('update-index', '--chmod=-x', 'original.txt')
            self.assertEqual(worktree.candidate_digest(str(repo), ref=base), before)
            return
        git('-c', 'core.fileMode=true', 'add', 'original.txt')
        path.chmod(0o644)
        cached = worktree.candidate_digest(str(repo), ref=base)
        self.assertNotEqual(cached['candidate_digest'], before['candidate_digest'])
        self.assertEqual(cached['content_digest'], before['content_digest'])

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
        with self.assertRaisesRegex(runner.BridgeError, 'symlink'):
            worktree.content_digest(str(repo), base)
        if pc.IS_WINDOWS:
            (repo / 'parent').rmdir()
        else:
            (repo / 'parent').unlink()
        # A missing parent is a deletion; an absent new path must fail closed.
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
        with self.assertRaisesRegex(runner.BridgeError, r'nested \.git directory/file' if pc.IS_WINDOWS else 'nested git repository unsupported'):
            worktree.content_digest(str(repo), base)

    def test_content_digest_rejects_special_files_and_enforces_byte_budget(self):
        repo, git = self.repo()
        base = git('rev-parse', 'HEAD')
        # Git omits untracked FIFOs from ls-files; replace a tracked path so it is enumerated.
        fifo = repo / 'original.txt'
        fifo.unlink()
        if not pc.IS_WINDOWS:
            os.mkfifo(str(fifo))
            for digest in (lambda: worktree.content_digest(str(repo), base),
                           lambda: worktree.candidate_digest(str(repo), ref=base)):
                with self.assertRaises(runner.BridgeError):
                    digest()
            fifo.unlink()
        (repo / 'new').write_bytes(b'12345')
        with mock.patch.object(worktree, 'MAX_DIGEST_BYTES', 4):
            with self.assertRaisesRegex(runner.BridgeError, 'maximum digest size'):
                worktree.content_digest(str(repo), base)
        (repo / 'new').unlink()
        if not pc.IS_WINDOWS:
            (repo / 'link').symlink_to('12345')
            with mock.patch.object(worktree, 'MAX_DIGEST_BYTES', 4):
                with self.assertRaisesRegex(runner.BridgeError, 'maximum digest size'):
                    worktree.content_digest(str(repo), base)

    def test_candidate_inspect_identity_scope_commit_and_readonly_exposure(self):
        repo, _ = self.repo()
        record = worktree.create(str(repo), allowed_paths=['original.txt'])
        self.addCleanup(worktree.cleanup, str(repo), record['worktree_path'], record['branch_name'])
        wt = Path(record['worktree_path'])
        (wt / 'original.txt').write_text('candidate')
        args = dict(repo_path=str(repo), worktree_path=str(wt))
        manifest = worktree.manifest_path(wt).read_bytes()
        with mock.patch.object(runner, 'run_engine') as run:
            first = server.execute('candidate_inspect', args)
            run.assert_not_called()
        self.assertEqual(manifest, worktree.manifest_path(wt).read_bytes())
        for key in ('repo_path', 'worktree_path', 'branch_name', 'base_sha'):
            self.assertEqual(first[key], record[key])
        self.assertTrue(first['ok'])
        self.assertTrue(first['scope_ok'])
        self.assertEqual(first['candidate_scope'], 'base')
        self.assertEqual(first['changed_files'], ['original.txt'])
        self.assertEqual(first['changed_files_count'], 1)
        self.assertEqual(first['allowed_paths'], ['original.txt'])
        self.assertEqual(first['out_of_scope_files'], [])
        self.assertEqual(first['out_of_scope_count'], 0)
        self.assertEqual(first['ignored_new_entries'], [])
        self.assertEqual(first['ignored_new_count'], 0)
        worktree.git(wt, 'add', '-A')
        worktree.git(wt, 'commit', '-m', 'candidate')
        second = jobs.inspect_candidate(args)
        self.assertNotEqual(first['candidate_digest'], second['candidate_digest'])
        self.assertEqual(first['content_digest'], second['content_digest'])
        self.assertNotEqual(first['head_sha'], second['head_sha'])
        (wt / 'outside.txt').write_text('out of scope')
        third = jobs.inspect_candidate(args)
        self.assertFalse(third['scope_ok'])
        self.assertEqual(third['out_of_scope_files'], ['outside.txt'])
        for mode in (*runner.ENGINES, 'both', 'all', 'claude,deepseek'):
            spec = next(s for s in server.tools_for(mode) if s['name'] == 'candidate_inspect')
            self.assertTrue(spec['annotations']['readOnlyHint'])
            self.assertFalse(spec['annotations']['destructiveHint'])

    def test_candidate_inspect_rejects_unowned_wrong_repo_symlink_busy_and_recursion(self):
        repo, _ = self.repo()
        record = worktree.create(str(repo))
        self.addCleanup(worktree.cleanup, str(repo), record['worktree_path'], record['branch_name'])
        wt = Path(record['worktree_path'])
        args = dict(repo_path=str(repo), worktree_path=str(wt))
        with self.assertRaisesRegex(runner.BridgeError, 'not an owned'):
            jobs.inspect_candidate(dict(args, worktree_path=str(repo)))
        with mock.patch.object(worktree, 'repository', return_value=str(self.root / 'wrong')):
            with self.assertRaisesRegex(runner.BridgeError, 'manifest mismatch'):
                jobs.inspect_candidate(args)
        link = self.root / 'candidate-link'
        directory_link(link, wt)
        with self.assertRaisesRegex(runner.BridgeError, 'symlink'):
            jobs.inspect_candidate(dict(args, worktree_path=str(link)))
        with mock.patch.object(jobs, 'active_job_for_worktree', return_value='a' * 32):
            with self.assertRaisesRegex(runner.BridgeError, 'active or unsettled job'):
                jobs.inspect_candidate(args)
        with mock.patch.object(worktree, 'verify_registered_branch', side_effect=runner.BridgeError('branch changed')):
            with self.assertRaisesRegex(runner.BridgeError, 'branch changed'):
                jobs.inspect_candidate(args)
        with mock.patch.dict(os.environ, {'AI_BRIDGE_DEPTH': '1'}), \
             mock.patch.object(worktree, 'repository') as repository:
            with self.assertRaises(runner.BridgeError):
                jobs.inspect_candidate(args)
            repository.assert_not_called()
        mp = worktree.manifest_path(wt)
        for state in ('in_use', 'unsettled'):
            mp.write_text(json.dumps(dict(record, state=state)))
            with self.assertRaisesRegex(runner.BridgeError, 'not idle'):
                jobs.inspect_candidate(args)
        mp.write_text(json.dumps(record))

    def test_ignored_new_entries_collapse_cap_and_compact_result(self):
        repo, git = self.repo()
        (repo / '.gitignore').write_text('ignored/\nignored-*/\n*.cache\n')
        git('add', '.')
        git('commit', '-m', 'ignore fixtures')
        record = worktree.create(str(repo))
        self.addCleanup(worktree.cleanup, str(repo), record['worktree_path'], record['branch_name'])
        wt = Path(record['worktree_path'])
        for i in range(25):
            directory = wt / ('ignored-%02d' % i)
            directory.mkdir()
            (directory / 'a').write_text('a')
            (directory / 'b').write_text('b')
        (wt / 'single.cache').write_text('ignored')
        entries = worktree.ignored_new_entries(str(wt))
        self.assertEqual(entries, ['ignored-%02d/' % i for i in range(25)] + ['single.cache'])
        result = jobs.inspect_candidate(dict(repo_path=str(repo), worktree_path=str(wt)))
        self.assertEqual(result['ignored_new_count'], 26)
        self.assertEqual(result['ignored_new_entries'], entries[:20])
        self.assertEqual(result['changed_files_count'], 0)
        compact = jobs.compact_result(result)
        for key in ('ignored_new_count', 'ignored_new_entries', 'content_digest'):
            self.assertEqual(compact[key], result[key])
        self.assertEqual(len(jobs.compact_result(dict(result, ignored_new_entries=entries))['ignored_new_entries']), 20)
        with mock.patch.object(worktree, '_git_bytes', return_value=b'z/\x00a/\x00z/\x00'):
            self.assertEqual(worktree.ignored_new_entries(str(wt)), ['a/', 'z/'])

    def test_wait_sec_120_contract_in_schema_validation_and_status(self):
        for engine in runner.ENGINES:
            spec = next(s for s in server.TOOLS if s['name'] == engine + '_status')
            self.assertEqual(spec['inputSchema']['properties']['wait_sec']['maximum'], 120)
            for wait in (0, 120, 120.0):
                server.validate(spec, dict(job_id='a' * 32, wait_sec=wait))
                with mock.patch.object(jobs, 'reconcile', return_value={'status': 'done'}), \
                     mock.patch.object(jobs, 'view', return_value={'ok': True}):
                    self.assertTrue(jobs.status('a' * 32, wait)['ok'])
            for wait in (121, -1, True, float('nan'), float('inf')):
                with self.subTest(engine=engine, wait=wait):
                    with self.assertRaises(runner.BridgeError):
                        server.validate(spec, dict(job_id='a' * 32, wait_sec=wait))
                    with self.assertRaises(runner.BridgeError):
                        jobs.status('a' * 32, wait)

    def test_stats_and_review_invalidate_on_content_only_digest_mutation(self):
        repo, git = self.repo()
        base = git('rev-parse', 'HEAD')
        record = dict(worktree_path=str(repo), base_sha=base)
        before, after = 'sha256:' + '1' * 64, 'sha256:' + '2' * 64
        with mock.patch.object(worktree, 'content_digest', side_effect=[before, after]):
            with self.assertRaisesRegex(runner.BridgeError, 'content_digest_before=.*content_digest_after='):
                worktree.stats(record)
        with mock.patch.object(worktree, 'content_digest', side_effect=[before, after]), \
             mock.patch.object(runner, 'run_engine', return_value={'ok': True, 'answer': 'GO'}):
            result = review_result('claude', dict(cwd=str(repo), base=base))
        self.assertFalse(result['ok'])
        self.assertTrue(result['candidate_mutated'])
        self.assertEqual(result['candidate_digest_before'], result['candidate_digest_after'])
        self.assertEqual(result['content_digest_before'], before)
        self.assertEqual(result['content_digest_after'], after)

    def test_candidate_digest_determinism_sensitivity_and_safety(self):
        repo, _ = self.repo()
        record = worktree.create(str(repo))
        wt = Path(record['worktree_path'])
        try:
            (wt / 'sub').mkdir()
            (wt / 'sub' / 'u.txt').write_text('hello')
            d_stats = worktree.stats(record)['candidate_digest']
            d_base = worktree.candidate_digest(str(wt), target='base', ref=record['base_sha'])['candidate_digest']
            d_uncomm = worktree.candidate_digest(str(wt), target='uncommitted')['candidate_digest']
            d_subdir = worktree.candidate_digest(str(wt / 'sub'), target='base', ref=record['base_sha'])['candidate_digest']
            self.assertRegex(d_stats, r'^sha256:[a-f0-9]{64}$')
            self.assertEqual(d_stats, d_base)
            self.assertEqual(d_stats, d_uncomm)
            self.assertEqual(d_stats, d_subdir)

            # 1-byte change in untracked file changes digest.
            (wt / 'sub' / 'u.txt').write_text('hellO')
            d_changed_u = worktree.candidate_digest(str(wt), target='base', ref=record['base_sha'])['candidate_digest']
            self.assertNotEqual(d_changed_u, d_stats)

            # Mode change in untracked file changes digest.
            if pc.IS_WINDOWS:
                worktree.git(wt, 'add', '--chmod=+x', 'sub/u.txt')
            else:
                (wt / 'sub' / 'u.txt').chmod(0o755)
            d_changed_mode = worktree.candidate_digest(str(wt), target='base', ref=record['base_sha'])['candidate_digest']
            self.assertNotEqual(d_changed_mode, d_changed_u)

            # Staged index change reverted in working tree still changes digest (diff-idx).
            (wt / 'original.txt').write_text('staged-only\n')
            subprocess.run(['git', '-C', str(wt), 'add', 'original.txt'], check=True)
            (wt / 'original.txt').write_bytes(b'main unchanged\n')
            d_staged_only = worktree.candidate_digest(str(wt), target='base', ref=record['base_sha'])['candidate_digest']
            self.assertNotEqual(d_staged_only, d_changed_mode)

            # Untracked symlink to outside file and FIFO must NOT leak content or block.
            outside = self.root / 'outside-secret.txt'
            outside.write_text('secret-v1')
            link = wt / 'ext_link'
            if not pc.IS_WINDOWS:
                link.symlink_to(outside)
                d_sym1 = worktree.candidate_digest(str(wt), target='base', ref=record['base_sha'])['candidate_digest']
                # Mutating outside target content must NOT change digest (symlink target is hashed, never followed).
                outside.write_text('secret-v2-different-length')
                d_sym2 = worktree.candidate_digest(str(wt), target='base', ref=record['base_sha'])['candidate_digest']
                self.assertEqual(d_sym1, d_sym2)
                (wt / 'original.txt').unlink()
                os.mkfifo(str(wt / 'original.txt'))
                with self.assertRaises(runner.BridgeError):
                    worktree.candidate_digest(str(wt), target='base', ref=record['base_sha'])

            else:
                directory_link(link, self.root)
                with self.assertRaisesRegex(runner.BridgeError, 'symlink|junction'):
                    worktree.candidate_digest(str(wt), target='base', ref=record['base_sha'])
                link.rmdir()
            # Exceeding MAX_DIGEST_BYTES fails closed.
            with mock.patch.object(worktree, 'MAX_DIGEST_BYTES', 4):
                with self.assertRaises(runner.BridgeError):
                    worktree.candidate_digest(str(wt), target='base', ref=record['base_sha'])
        finally:
            worktree.cleanup(str(repo), record['worktree_path'], record['branch_name'])

    def test_review_binds_candidate_digest_expected_digest_and_detects_mutation(self):
        repo, _ = self.repo()
        record = worktree.create(str(repo))
        wt = Path(record['worktree_path'])
        try:
            (wt / 'original.txt').write_text('candidate v1\n')
            digest = worktree.stats(record)['candidate_digest']
            # 1. Mismatched expected_digest fails fast BEFORE invoking any engine.
            with mock.patch.object(runner, 'run_engine') as run_eng:
                with self.assertRaises(runner.BridgeError):
                    server.execute('claude_read', {'kind': 'review',
                        'cwd': str(wt), 'base': record['base_sha'],
                        'expected_digest': 'sha256:' + '0' * 64,
                    })
                self.assertFalse(run_eng.called)

            # 2. Matching expected_digest succeeds and returns bound candidate_digest.
            with mock.patch.object(runner, 'run_engine', return_value={'ok': True, 'answer': 'GO'}):
                res = run_job('claude_read', {'kind': 'review',
                    'cwd': str(wt), 'base': record['base_sha'], 'expected_digest': digest,
                })
            self.assertTrue(res['ok'])
            self.assertEqual(res['candidate_digest'], digest)
            self.assertEqual(res['candidate_scope'], 'base')
            self.assertEqual(res['content_digest'], worktree.content_digest(str(wt), record['base_sha']))

            # 3. Mid-review file mutation invalidates the review receipt automatically.
            def mutating_reviewer(*args, **kwargs):
                (wt / 'original.txt').write_text('tampered during review\n')
                return {'ok': True, 'answer': 'GO'}
            with mock.patch.object(runner, 'run_engine', side_effect=mutating_reviewer):
                bad = run_job('claude_read', {'kind': 'review', 'cwd': str(wt), 'base': record['base_sha']})
            self.assertFalse(bad['ok'])
            self.assertTrue(bad['candidate_mutated'])
            self.assertEqual(bad['candidate_digest_before'], digest)
            self.assertNotEqual(bad['candidate_digest_after'], digest)
            self.assertNotEqual(bad['content_digest_before'], bad['content_digest_after'])
        finally:
            worktree.cleanup(str(repo), record['worktree_path'], record['branch_name'])

    def test_index_assume_unchanged_and_skip_worktree_refused(self):
        repo, _ = self.repo()
        record = worktree.create(str(repo), allowed_paths=['pkg'])
        wt = Path(record['worktree_path'])
        try:
            # 1. Pre-existing --assume-unchanged + hidden edit -> refused by stats, digest, and review.
            subprocess.run(['git', '-C', str(wt), 'update-index', '--assume-unchanged', 'original.txt'], check=True)
            (wt / 'original.txt').write_text('hidden bypass\n')
            with self.assertRaises(runner.BridgeError):
                worktree.changed_files(str(wt), record['base_sha'])
            with self.assertRaises(runner.BridgeError):
                worktree.stats(record)
            with self.assertRaises(runner.BridgeError):
                worktree.candidate_digest(str(wt), target='base', ref=record['base_sha'])
            with mock.patch.object(runner, 'run_engine') as run_eng:
                with self.assertRaises(runner.BridgeError):
                    server.execute('claude_read', {'kind': 'review', 'cwd': str(wt), 'base': record['base_sha']})
                self.assertFalse(run_eng.called)

            # Clear assume-unchanged and revert, then test mid-review assume-unchanged bypass attempt.
            subprocess.run(['git', '-C', str(wt), 'update-index', '--no-assume-unchanged', 'original.txt'], check=True)
            (wt / 'original.txt').write_bytes(b'main unchanged\n')
            clean_digest = worktree.candidate_digest(str(wt), target='base', ref=record['base_sha'])['candidate_digest']
            def mid_review_assume_unchanged(*args, **kwargs):
                subprocess.run(['git', '-C', str(wt), 'update-index', '--assume-unchanged', 'original.txt'], check=True)
                (wt / 'original.txt').write_text('mutated behind assume-unchanged\n')
                return {'ok': True, 'answer': 'GO'}
            with mock.patch.object(runner, 'run_engine', side_effect=mid_review_assume_unchanged):
                with self.assertRaises(runner.BridgeError):
                    review_result('claude', {
                        'cwd': str(wt), 'base': record['base_sha'], 'expected_digest': clean_digest,
                    })

            # 2. --skip-worktree also refused.
            subprocess.run(['git', '-C', str(wt), 'update-index', '--no-assume-unchanged', 'original.txt'], check=True)
            subprocess.run(['git', '-C', str(wt), 'update-index', '--skip-worktree', 'original.txt'], check=True)
            with self.assertRaises(runner.BridgeError):
                worktree.candidate_digest(str(wt), target='base', ref=record['base_sha'])
            subprocess.run(['git', '-C', str(wt), 'update-index', '--no-skip-worktree', 'original.txt'], check=True)
        finally:
            worktree.cleanup(str(repo), record['worktree_path'], record['branch_name'])

    def test_untracked_nested_git_repo_refused_by_digest_and_review(self):
        repo, _ = self.repo()
        record = worktree.create(str(repo))
        wt = Path(record['worktree_path'])
        try:
            nested = wt / 'nested'
            nested.mkdir()
            subprocess.run(['git', '-C', str(nested), 'init'], check=True,
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            subprocess.run(['git', '-C', str(nested), 'checkout', '-b', 'main'], check=True,
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            (nested / 'a.txt').write_text('secret inside nested repo\n')
            with self.assertRaises(runner.BridgeError):
                worktree.candidate_digest(str(wt), target='base', ref=record['base_sha'])
            with self.assertRaises(runner.BridgeError):
                worktree.stats(record)
            with mock.patch.object(runner, 'run_engine') as run_eng:
                with self.assertRaises(runner.BridgeError):
                    server.execute('claude_read', {'kind': 'review', 'cwd': str(wt), 'base': record['base_sha']})
                self.assertFalse(run_eng.called)
        finally:
            if pc.IS_WINDOWS:
                # Windows cleanup refuses even ignored nested repositories.
                with self.assertRaisesRegex(runner.BridgeError, r'nested \.git'):
                    worktree.cleanup(str(repo), record['worktree_path'], record['branch_name'])
                nested.rename(self.root / 'retained-nested')
            worktree.cleanup(str(repo), record['worktree_path'], record['branch_name'])

    def test_stats_fails_closed_on_snapshot_mutation_race(self):
        repo, git = self.repo()
        (repo / 'pkg').mkdir()
        (repo / 'pkg' / 'a.py').write_text('v = 1\n')
        git('add', '.')
        git('commit', '-m', 'add pkg')
        record = worktree.create(str(repo), allowed_paths=['pkg'])
        wt = Path(record['worktree_path'])
        try:
            (wt / 'pkg' / 'a.py').write_text('v = 2\n')
            real_changed = worktree._changed_files_bytes
            def race_inject_oos(cwd, base_sha, timeout=15):
                files = real_changed(cwd, base_sha, timeout=timeout)
                # Inject out-of-scope file right after changed_files enumerated clean list.
                (wt / 'sneaky_out_of_scope.txt').write_text('injected\n')
                return files
            with mock.patch.object(worktree, '_changed_files_bytes', side_effect=race_inject_oos):
                with self.assertRaises(runner.BridgeError) as ctx:
                    worktree.stats(record)
            self.assertIn('mutated while computing stats', str(ctx.exception))
        finally:
            worktree.cleanup(str(repo), record['worktree_path'], record['branch_name'])

    @unittest.skipIf(pc.IS_WINDOWS, 'POSIX dir_fd anchoring')
    def test_untracked_parent_symlink_toctou_anchored_by_dir_fd(self):
        repo, _ = self.repo()
        record = worktree.create(str(repo))
        wt = Path(record['worktree_path'])
        outside = self.root / 'outside-dir'
        outside.mkdir()
        (outside / 'f.txt').write_text('OUTSIDE_SECRET_DATA')
        try:
            sub = wt / 'sub'
            sub.mkdir()
            (sub / 'f.txt').write_text('IN_REPO_DATA')
            def anchored_digest():
                h = worktree.hashlib.sha256()
                worktree._hash_untracked_entry(wt, b'sub/f.txt', h, [0])
                return h.hexdigest()
            expected_in_repo = anchored_digest()

            # Simulate TOCTOU swap right after parent dir FD is opened and before leaf lstat/open.
            backup = self.root / 'moved-sub'
            real_lstat = os.lstat
            swapped = {'done': False}
            def swap_parent_on_leaf_lstat(path, *args, **kwargs):
                if not swapped['done'] and path == 'f.txt' and kwargs.get('dir_fd') is not None:
                    swapped['done'] = True
                    sub.rename(backup)
                    sub.symlink_to(outside)
                return real_lstat(path, *args, **kwargs)
            with mock.patch.object(worktree.os, 'lstat', side_effect=swap_parent_on_leaf_lstat):
                during_swap = anchored_digest()
            self.assertTrue(swapped['done'])
            # Because parent dir was anchored by dir_fd, it read the original in-repo inode, NEVER OUTSIDE_SECRET_DATA.
            self.assertEqual(during_swap, expected_in_repo)

            # And on the next call (now that sub is already a symlink), _open_untracked_parent_dir rejects it.
            with self.assertRaises(runner.BridgeError):
                worktree._hash_untracked_entry(wt, b'sub/f.txt', worktree.hashlib.sha256(), [0])
        finally:
            if (wt / 'sub').is_symlink():
                (wt / 'sub').unlink()
            worktree.cleanup(str(repo), record['worktree_path'], record['branch_name'])

    def test_staged_gitlink_submodule_refused_and_empty_uninitialized_allowed(self):
        repo, git = self.repo()
        # 1. GPT exact repro: stage nested repo as 160000 gitlink + .gitmodules with ignore=all + dirty subrepo.
        record = worktree.create(str(repo))
        wt = Path(record['worktree_path'])
        try:
            nested = wt / 'nested'
            nested.mkdir()
            subprocess.run(['git', '-C', str(nested), 'init'], check=True,
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            subprocess.run(['git', '-C', str(nested), 'checkout', '-b', 'main'], check=True,
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            subprocess.run(['git', '-C', str(nested), 'config', 'user.email', 'test@localhost'], check=True)
            subprocess.run(['git', '-C', str(nested), 'config', 'user.name', 'Test'], check=True)
            (nested / 'a.txt').write_text('v1\n')
            subprocess.run(['git', '-C', str(nested), 'add', '.'], check=True)
            subprocess.run(['git', '-C', str(nested), 'commit', '-m', 'sub init'], check=True,
                           stdout=subprocess.DEVNULL)
            (wt / '.gitmodules').write_text('[submodule "nested"]\n\tpath = nested\n\turl = ./nested\n\tignore = all\n')
            subprocess.run(['git', '-C', str(wt), 'add', '.gitmodules', 'nested'], check=True)
            (nested / 'a.txt').write_text('dirty-v2\n')
            with self.assertRaises(runner.BridgeError):
                worktree.changed_files(str(wt), record['base_sha'])
            with self.assertRaises(runner.BridgeError):
                worktree.candidate_digest(str(wt), target='base', ref=record['base_sha'])
            with self.assertRaises(runner.BridgeError):
                worktree.stats(record)
            with mock.patch.object(runner, 'run_engine') as run_eng:
                with self.assertRaises(runner.BridgeError):
                    server.execute('claude_read', {'kind': 'review', 'cwd': str(wt), 'base': record['base_sha']})
                self.assertFalse(run_eng.called)
        finally:
            if pc.IS_WINDOWS:
                # Windows cleanup refuses even ignored nested repositories.
                with self.assertRaisesRegex(runner.BridgeError, r'nested \.git'):
                    worktree.cleanup(str(repo), record['worktree_path'], record['branch_name'])
                nested.rename(self.root / 'retained-nested')
            worktree.cleanup(str(repo), record['worktree_path'], record['branch_name'])

        # 2. Pre-existing committed gitlink that stays empty (uninitialized) in a fresh worktree passes;
        # populating it causes fail-closed refusal.
        sub_src = repo / 'vendor_sub'
        sub_src.mkdir()
        subprocess.run(['git', '-C', str(sub_src), 'init'], check=True,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        subprocess.run(['git', '-C', str(sub_src), 'checkout', '-b', 'main'], check=True,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        subprocess.run(['git', '-C', str(sub_src), 'config', 'user.email', 'test@localhost'], check=True)
        subprocess.run(['git', '-C', str(sub_src), 'config', 'user.name', 'Test'], check=True)
        (sub_src / 'lib.txt').write_text('lib\n')
        subprocess.run(['git', '-C', str(sub_src), 'add', '.'], check=True)
        subprocess.run(['git', '-C', str(sub_src), 'commit', '-m', 'lib'], check=True, stdout=subprocess.DEVNULL)
        git('add', 'vendor_sub')
        git('commit', '-m', 'commit gitlink')
        rec2 = worktree.create(str(repo))
        wt2 = Path(rec2['worktree_path'])
        try:
            st = worktree.stats(rec2)
            self.assertRegex(st['candidate_digest'], r'^sha256:[a-f0-9]{64}$')
            # Populating the gitlink directory in the worktree must fail closed.
            (wt2 / 'vendor_sub' / 'sneaky.txt').write_text('hidden\n')
            with self.assertRaises(runner.BridgeError):
                worktree.candidate_digest(str(wt2), target='base', ref=rec2['base_sha'])
            (wt2 / 'vendor_sub' / 'sneaky.txt').unlink()

            # 3. GPT exact P1-2 repro: empty gitlink + submodule.<name>.ignore=all + SHA change in index
            # (both pre-review and mid-review) MUST be rejected by scope check and review.
            (wt2 / '.gitmodules').write_text('[submodule "vendor_sub"]\n\tpath = vendor_sub\n\turl = ./vendor_sub\n\tignore = all\n')
            subprocess.run(['git', '-C', str(wt2), 'config', 'submodule.vendor_sub.ignore', 'all'], check=True)
            subprocess.run(['git', '-C', str(wt2), 'add', '.gitmodules'], check=True)
            new_sha = subprocess.check_output(['git', '-C', str(repo), 'rev-parse', 'HEAD'], text=True).strip()
            clean_digest = worktree.candidate_digest(str(wt2), target='base', ref=rec2['base_sha'])['candidate_digest']
            def mutate_empty_gitlink_sha(*args, **kwargs):
                subprocess.run(['git', '-C', str(wt2), 'update-index', '--cacheinfo',
                                f'160000,{new_sha},vendor_sub'], check=True)
                return {'ok': True, 'answer': 'GO'}
            with mock.patch.object(runner, 'run_engine', side_effect=mutate_empty_gitlink_sha):
                with self.assertRaises(runner.BridgeError):
                    review_result('claude', {
                        'cwd': str(wt2), 'base': rec2['base_sha'], 'expected_digest': clean_digest,
                    })
            with self.assertRaises(runner.BridgeError):
                worktree.changed_files(str(wt2), rec2['base_sha'])
            with self.assertRaises(runner.BridgeError):
                worktree.stats(rec2)
        finally:
            worktree.cleanup(str(repo), rec2['worktree_path'], rec2['branch_name'])

    @unittest.skipIf(pc.IS_WINDOWS, 'POSIX killpg EPERM')
    def test_stop_group_eperm_with_live_child_after_leader_exit(self):
        child_pidfile = self.root / 'eperm-child.pid'
        leader_script = self.root / 'eperm-leader.py'
        child_code = (
            f'import os, signal, time; signal.signal(signal.SIGTERM, signal.SIG_IGN); '
            f'open({str(child_pidfile)!r}, "w").write(str(os.getpid())); time.sleep(60)'
        )
        leader_script.write_text(
            'import subprocess, sys\n'
            f'subprocess.Popen([sys.executable, "-c", {child_code!r}])\n'
            'sys.exit(0)\n'
        )
        # Case 1: leader exited, child alive, BOTH killpg and os.kill raise EPERM ->
        # stop_group MUST raise BridgeError (never falsely return success while child lives).
        p1 = subprocess.Popen([sys.executable, str(leader_script)], start_new_session=True)
        p1.wait(timeout=5)
        deadline = time.monotonic() + 5
        while not child_pidfile.exists() and time.monotonic() < deadline:
            time.sleep(0.05)
        self.assertTrue(child_pidfile.exists())
        cpid1 = int(child_pidfile.read_text().strip())
        try:
            with mock.patch.object(runner.os, 'killpg', side_effect=PermissionError(1, 'EPERM')), \
                 mock.patch.object(runner.os, 'kill', side_effect=PermissionError(1, 'EPERM')):
                with self.assertRaises(runner.BridgeError):
                    runner.stop_group(p1, grace=0.1)
            # Child is still alive until real cleanup kills it.
            self.assertEqual(os.kill(cpid1, 0), None)
        finally:
            runner.stop_group(p1, grace=0)
            self.assert_stopped(cpid1)
            child_pidfile.unlink()

        # Case 2: leader exited, child alive, ONLY killpg raises EPERM ->
        # stop_group falls back to verified per-PID signaling and genuinely kills the child before returning.
        p2 = subprocess.Popen([sys.executable, str(leader_script)], start_new_session=True)
        p2.wait(timeout=5)
        deadline = time.monotonic() + 5
        while not child_pidfile.exists() and time.monotonic() < deadline:
            time.sleep(0.05)
        self.assertTrue(child_pidfile.exists())
        cpid2 = int(child_pidfile.read_text().strip())
        with mock.patch.object(runner.os, 'killpg', side_effect=PermissionError(1, 'EPERM')):
            runner.stop_group(p2, grace=0.1)
        self.assert_stopped(cpid2)
        child_pidfile.unlink()

        # Case 3: _execute() with unkillable group EPERM fails boundedly (ok=False, never hangs in wait()).
        with mock.patch.object(runner.os, 'killpg', side_effect=PermissionError(1, 'EPERM')), \
             mock.patch.object(runner.os, 'kill', side_effect=PermissionError(1, 'EPERM')):
            t0 = time.monotonic()
            res, _ = runner._execute([sys.executable, '-c', 'import sys; sys.exit(0)'],
                                     str(self.root), 5, dict(os.environ))
            elapsed = time.monotonic() - t0
        # Zero live members remain for an exited short process -> _pgroup_gone confirms [] and succeeds cleanly.
        self.assertTrue(res['ok'])
        self.assertLess(elapsed, 5)

    def test_worker_task_unsettled_group_blocks_auto_and_manual_cleanup_until_exit(self):
        repo, _ = self.repo()
        child_pidfile = self.root / 'worker-unsettled-child.pid'
        fake_codex = self.root / 'fake-codex-unsettled-worker'
        child_code = (
            f'import os, signal, time; signal.signal(signal.SIGTERM, signal.SIG_IGN); '
            f'open({str(child_pidfile)!r}, "w").write(str(os.getpid())); time.sleep(60)'
        )
        fake_codex.write_text(
            f'#!{sys.executable}\n'
            'import subprocess, sys, time\n'
            f'subprocess.Popen([sys.executable, "-c", {child_code!r}])\n'
            'time.sleep(0.2)\n'
            'sys.exit(0)\n'
        )
        fake_codex.chmod(0o755)
        fake_codex = fixture_cli(fake_codex)
        try:
            with mock.patch.dict(os.environ, {'AI_BRIDGE_CODEX_BIN': str(fake_codex)}), \
                 deny_group_settlement(child_pidfile):
                res = run_job('codex_write', {
                    'prompt': 'worker unsettled test', 'repo_path': str(repo), 'worktree_root': str(repo / 'ignored'),
                    'keep_worktree': False, 'timeout_sec': 10,
                })
            self.assertFalse(res['ok'])
            self.assertTrue(res['unsettled'])
            self.assertFalse(res['cleaned'])
            self.assertTrue(Path(res['worktree_path']).exists())
            self.assertTrue(child_pidfile.exists())
            cpid = int(child_pidfile.read_text().strip())
            if pc.IS_WINDOWS:
                # Closing the runner's final Job handle already stopped the fixture.
                self.assert_stopped(cpid)
            else:
                self.assertEqual(os.kill(cpid, 0), None)
                with self.assertRaises(runner.BridgeError):
                    server.execute('worktree_cleanup', {
                        'repo_path': str(repo),
                        'worktree_path': res['worktree_path'],
                        'branch_name': res['branch_name'],
                    })
        finally:
            if not pc.IS_WINDOWS and child_pidfile.exists():
                cpid = int(child_pidfile.read_text().strip())
                try:
                    os.kill(cpid, jobs.signal.SIGKILL)
                except ProcessLookupError:
                    pass
                self.assert_stopped(cpid)
        # Once the process group has actually exited, cleanup succeeds cleanly.
        if pc.IS_WINDOWS:
            self.assertEqual(jobs.reconcile(res['job_id'])['status'], 'failed')
        cleaned = server.execute('worktree_cleanup', {
            'repo_path': str(repo),
            'worktree_path': res['worktree_path'],
            'branch_name': res['branch_name'],
        })
        self.assertTrue(cleaned['cleaned'])
        self.assertFalse(Path(res['worktree_path']).exists())

    def test_manifest_enospc_pre_launch_aborts_and_post_launch_blocks_cleanup(self):
        repo, _ = self.repo()
        # 1. Pre-launch ENOSPC in begin_run -> MUST NOT spawn any engine process.
        with mock.patch.object(worktree, '_write_manifest', side_effect=OSError(28, 'No space left on device')), \
             mock.patch.object(runner, 'run_engine') as run_eng:
            res_pre = run_job('codex_write', {
                'prompt': 'enospc pre-launch', 'repo_path': str(repo), 'keep_worktree': True,
            })
        self.assertFalse(res_pre['ok'])
        self.assertFalse(run_eng.called)
        worktree.cleanup(str(repo), res_pre['worktree_path'], res_pre['branch_name'])

        # 2. GPT exact ENOSPC repro: begin_run writes conservative 'in_use', then all subsequent
        # manifest writes fail with ENOSPC while an unsettled child remains alive.
        child_pidfile = self.root / 'enospc-live-child.pid'
        fake_codex = self.root / 'fake-codex-enospc'
        child_code = (
            f'import os, signal, time; signal.signal(signal.SIGTERM, signal.SIG_IGN); '
            f'open({str(child_pidfile)!r}, "w").write(str(os.getpid())); time.sleep(60)'
        )
        fake_codex.write_text(
            f'#!{sys.executable}\n'
            'import subprocess, sys, time\n'
            f'subprocess.Popen([sys.executable, "-c", {child_code!r}])\n'
            'time.sleep(0.2)\n'
            'sys.exit(0)\n'
        )
        fake_codex.chmod(0o755)
        fake_codex = fixture_cli(fake_codex)
        real_write = worktree._write_manifest
        def fail_after_begin_run(mp, rec):
            # Allow checkout bookkeeping and begin_run, then fail every model-stage write.
            if engine.called:
                raise OSError(28, 'No space left on device')
            return real_write(mp, rec)
        try:
            with mock.patch.dict(os.environ, {'AI_BRIDGE_CODEX_BIN': str(fake_codex)}), \
                 mock.patch.object(runner, 'run_engine', wraps=runner.run_engine) as engine, \
                 mock.patch.object(worktree, '_write_manifest', side_effect=fail_after_begin_run), \
                 deny_group_settlement(child_pidfile):
                res = run_job('codex_write', {
                    'prompt': 'enospc post-launch', 'repo_path': str(repo), 'worktree_root': str(repo / 'ignored'),
                    'keep_worktree': False, 'timeout_sec': 10,
                })
            self.assertFalse(res['ok'])
            self.assertTrue(res['unsettled'])
            self.assertFalse(res['cleaned'])
            self.assertTrue(Path(res['worktree_path']).exists())
            mp = worktree.manifest_path(Path(res['worktree_path']).resolve())
            manifest_state = json.loads(mp.read_text())['state']
            self.assertEqual(manifest_state, 'in_use')
            self.assertTrue(child_pidfile.exists())
            cpid = int(child_pidfile.read_text().strip())
            if pc.IS_WINDOWS:
                self.assert_stopped(cpid)
                # Windows requires reconciliation against the named Job before releasing the manifest.
                self.assertEqual(jobs.reconcile(res['job_id'])['status'], 'failed')
                cleanup_args = dict(repo_path=str(repo), worktree_path=res['worktree_path'],
                                    branch_name=res['branch_name'])
                self.assertTrue(server.execute('worktree_cleanup', cleanup_args)['cleaned'])
                self.assertFalse(Path(res['worktree_path']).exists())
                return
            self.assertEqual(os.kill(cpid, 0), None)
            # Manual cleanup MUST be refused even after ENOSPC clears while child lives (or without pgid).
            with self.assertRaises(runner.BridgeError):
                server.execute('worktree_cleanup', {
                    'repo_path': str(repo),
                    'worktree_path': res['worktree_path'],
                    'branch_name': res['branch_name'],
                })
            self.assertTrue(Path(res['worktree_path']).exists())
        finally:
            if not pc.IS_WINDOWS and child_pidfile.exists():
                cpid = int(child_pidfile.read_text().strip())
                try:
                    os.kill(cpid, jobs.signal.SIGKILL)
                except ProcessLookupError:
                    pass
                self.assert_stopped(cpid)
        # Without a recorded pgid (because on_spawn & end_run both hit ENOSPC), cleanup remains conservatively
        # refused until manual reconciliation; clean up test fixture directly after verifying refusal.
        with self.assertRaises(runner.BridgeError):
            server.execute('worktree_cleanup', {
                'repo_path': str(repo),
                'worktree_path': res['worktree_path'],
                'branch_name': res['branch_name'],
            })
        subprocess.run(['git', '-C', str(repo), 'worktree', 'remove', '--force', res['worktree_path']], check=True)
        subprocess.run(['git', '-C', str(repo), 'branch', '-D', res['branch_name']], check=True, stdout=subprocess.DEVNULL)

    def test_root_path_symlink_refused_on_initial_dir_open(self):
        outside = self.root / 'outside-root'
        outside.mkdir()
        (outside / 'secret.txt').write_text('OUTSIDE_ROOT_SECRET')
        link_root = self.root / 'symlinked-root'
        directory_link(link_root, outside)
        if pc.IS_WINDOWS:
            with self.assertRaises(OSError):
                pc.open_pinned_dir(link_root)
        else:
            with self.assertRaises(runner.BridgeError):
                worktree._open_untracked_parent_dir(link_root, [])
        with self.assertRaises(runner.BridgeError):
            worktree._hash_untracked_entry(link_root, b'secret.txt', worktree.hashlib.sha256(), [0])

    def test_default_path_filters_relative_and_empty_entries(self):
        if pc.IS_WINDOWS:
            for key in ('PATH', 'AI_BRIDGE_PATH'):
                with mock.patch.dict(os.environ, {key: r'.;.\rel;;C:\Work\bin;D:\Tools'}):
                    self.assertEqual(runner.default_path(), r'C:\Work\bin;D:\Tools')
            with mock.patch.dict(os.environ, {'AI_BRIDGE_PATH': r'.;.\bin;;'}):
                with self.assertRaises(runner.BridgeError):
                    runner.default_path()
            return
        with mock.patch.dict(os.environ, {'PATH': '.:./rel::/usr/bin:/bin', 'AI_BRIDGE_PATH': ''}, clear=False):
            os.environ.pop('AI_BRIDGE_PATH', None)
            self.assertEqual(runner.default_path(), '/usr/bin:/bin')
        with mock.patch.dict(os.environ, {'AI_BRIDGE_PATH': '.:/opt/bin::./local/bin:/usr/bin'}):
            self.assertEqual(runner.default_path(), '/opt/bin:/usr/bin')
        with mock.patch.dict(os.environ, {'AI_BRIDGE_PATH': '.:./bin::'}):
            with self.assertRaises(runner.BridgeError):
                runner.default_path()

    def test_cleanup_distinguishes_missing_registration_vs_branch_mismatch(self):
        repo, _ = self.repo()
        record = worktree.create(str(repo))
        # Detach HEAD in worktree -> branch identity mismatch.
        subprocess.run(['git', '-C', record['worktree_path'], 'checkout', '--detach', 'HEAD'],
                       check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        with self.assertRaises(runner.BridgeError) as ctx:
            worktree.cleanup(str(repo), record['worktree_path'], record['branch_name'])
        self.assertIn('detached HEAD', str(ctx.exception))
        # Manually remove worktree -> not registered in git.
        subprocess.run(['git', '-C', str(repo), 'worktree', 'remove', '--force', record['worktree_path']], check=True)
        with self.assertRaises(runner.BridgeError) as ctx2:
            worktree.cleanup(str(repo), record['worktree_path'], record['branch_name'])
        self.assertIn('not registered in git', str(ctx2.exception))
        subprocess.run(['git', '-C', str(repo), 'branch', '-D', record['branch_name']], check=True)


    def test_f05_approval_and_landing_reject_out_of_scope_snapshots(self):
        repo, _ = self.repo()
        rec = worktree.create(str(repo), allowed_paths=['./original.txt'])
        path = rec['worktree_path']
        with mock.patch.dict(os.environ, {'AI_BRIDGE_ALLOW_FULL_ACCESS': '1'}), \
             mock.patch.object(jobs, '_launch_worker') as launch:
            digest = jobs._candidate_snapshot(path, rec)
            self._approve(repo, rec, digest['candidate_digest'])
            ap = jobs._approval_path(path)
            receipt = json.loads(ap.read_text())
            (Path(path) / 'original.txt.evil').write_text('outside scope')
            for state in ('untracked', 'staged', 'committed'):
                with self.subTest(state=state):
                    if state == 'staged':
                        worktree.git(path, 'add', '.')
                    elif state == 'committed':
                        worktree.git(path, 'commit', '-m', 'outside scope')
                    digest = worktree.candidate_digest(path, target='base', ref=rec['base_sha'])
                    # Even a matching approval cannot bypass the manifest's scope at landing.
                    receipt.update(candidate_digest=digest['candidate_digest'], head_sha=digest['candidate_head_sha'])
                    jobs.atomic(ap, receipt)
                    before = ap.read_bytes()
                    with self.assertRaisesRegex(runner.BridgeError, 'candidate has out-of-scope edits: original.txt.evil'):
                        self._approve(repo, rec, digest['candidate_digest'])
                    with self.assertRaisesRegex(runner.BridgeError, 'candidate has out-of-scope edits:'):
                        jobs.start_land('codex', dict(repo_path=str(repo), prompt='land',
                            candidate_worktrees=[path], expected_digests=[digest['candidate_digest']]), 'contract')
                    self.assertEqual(ap.read_bytes(), before)
            launch.assert_not_called()
        worktree.cleanup(str(repo), path, rec['branch_name'])

    def test_f05_snapshot_detects_mutation_during_scope_check(self):
        repo, _ = self.repo()
        base = worktree.git(str(repo), 'rev-parse', 'HEAD')
        real_changed = worktree._changed_files_bytes

        def mutate(*args):
            (repo / 'original.txt').write_text('changed while checking scope')
            return real_changed(*args)

        with mock.patch.object(worktree, '_changed_files_bytes', side_effect=mutate):
            with self.assertRaisesRegex(runner.BridgeError, 'changed during snapshot'):
                jobs._candidate_snapshot(str(repo), dict(base_sha=base, allowed_paths=['original.txt']))

    def test_f06_approval_holds_dispatch_lock_and_exclusive_lease(self):
        repo, _ = self.repo()
        rec = worktree.create(str(repo))
        path = Path(rec['worktree_path'])
        digest = worktree.candidate_digest(str(path), ref=rec['base_sha'])['candidate_digest']
        real_atomic = jobs.atomic
        real_load = jobs._load_owned_candidate
        real_dispatch = jobs.dispatch_locked
        real_acquire = worktree._try_exclusive_lease
        observations = []

        def check_dispatch():
            # Inspect the dispatch flock nonblockingly through an independent descriptor.
            with os.fdopen(pc.open_lock_file(jobs.directory() / '.dispatch.lock'), 'r+b') as stream:
                with self.assertRaises(BlockingIOError):
                    pc.lock_file(stream, nonblocking=True)

        def acquire(target):
            check_dispatch()
            return real_acquire(target)

        def check_locks():
            with self.assertRaisesRegex(runner.BridgeError, 'leased'):
                real_acquire(path)
            check_dispatch()

        def load(*args):
            check_locks()
            observations.append('load')
            return real_load(*args)

        def publish(*args):
            check_locks()
            observations.append('publish')
            return real_atomic(*args)

        with mock.patch.dict(os.environ, {'AI_BRIDGE_ALLOW_FULL_ACCESS': '1'}), \
             mock.patch.object(jobs, 'dispatch_locked', wraps=real_dispatch) as dispatch, \
             mock.patch.object(worktree, '_try_exclusive_lease', side_effect=acquire), \
             mock.patch.object(jobs, '_load_owned_candidate', side_effect=load), \
             mock.patch.object(jobs, 'atomic', side_effect=publish):
            self._approve(repo, rec, digest)
            dispatch.assert_called_once_with()
            self.assertEqual(observations, ['load', 'publish'])
            with mock.patch.object(jobs, '_candidate_snapshot', side_effect=runner.BridgeError('snapshot failed')):
                with self.assertRaisesRegex(runner.BridgeError, 'snapshot failed'):
                    self._approve(repo, rec, digest)
        # Success and failure must both release the lease and dispatch lock.
        stream = worktree._try_exclusive_lease(path)
        worktree.release_lease(stream)
        with jobs.dispatch_locked():
            pass
        alias = self.root / 'candidate-alias'
        directory_link(alias, path)
        with mock.patch.dict(os.environ, {'AI_BRIDGE_ALLOW_FULL_ACCESS': '1'}):
            with self.assertRaisesRegex(runner.BridgeError, 'symlink'):
                self._approve(repo, dict(rec, worktree_path=str(alias)), digest)
        worktree.cleanup(str(repo), str(path), rec['branch_name'])

    def test_f06_candidate_leases_are_sorted_and_released_on_failure(self):
        paths = [str(Path(self.root).resolve() / 'z'), str(Path(self.root).resolve() / 'a')]
        mp = mock.Mock()
        mp.exists.return_value = True
        mp.is_symlink.return_value = False
        lease = object()
        with mock.patch.object(runner, 'cwd_path', side_effect=lambda p: p), \
             mock.patch.object(worktree, 'manifest_path', return_value=mp), \
             mock.patch.object(worktree, 'owned_worktree_paths', side_effect=lambda p: [Path(p)]), \
             mock.patch.object(worktree, '_try_exclusive_lease', side_effect=[lease, runner.BridgeError('busy')]) as acquire, \
             mock.patch.object(worktree, 'release_lease') as release:
            with self.assertRaisesRegex(runner.BridgeError, 'busy'):
                jobs._lease_candidates('repo', paths)
            self.assertEqual(acquire.call_args_list, [mock.call(Path(p)) for p in sorted(paths)])
            release.assert_called_once_with(lease)

    def test_f07_invalid_receipt_shapes_and_statuses(self):
        jid = 'a' * 32
        for row in (None, [], 1, {}, {'job_id': jid}, {'job_id': jid, 'status': []},
                    {'job_id': jid, 'status': 'unknown'}):
            with self.subTest(row=row):
                jobs.atomic(jobs.job_path(jid), row)
                with self.assertRaisesRegex(runner.BridgeError, 'invalid job receipt'):
                    jobs.load(jid)
        for status in jobs.TERMINAL | jobs.ACTIVE_OR_UNSETTLED:
            jobs.atomic(jobs.job_path(jid), dict(job_id=jid, status=status))
            self.assertEqual(jobs.load(jid)['status'], status)

    def test_f07_corrupt_and_incomplete_active_receipts_block_all_dispatch(self):
        repo, _ = self.repo()
        rec = worktree.create(str(repo))
        jid = 'a' * 32
        jp = jobs.job_path(jid)
        incomplete = dict(job_id=jid, status='running', recent_events=[])
        cases = ['{', 'not-json', json.dumps(incomplete),
                 json.dumps(dict(incomplete, status='unsettled')),
                 json.dumps(dict(incomplete, worktree_path=rec['worktree_path'])),
                 json.dumps(dict(incomplete, worker_pid=123)),
                 json.dumps(dict(incomplete, worker_pid=123, worktree_path=rec['worktree_path'], recent_events=None))]
        try:
            with mock.patch.dict(os.environ, {'AI_BRIDGE_ALLOW_FULL_ACCESS': '1'}), \
                 mock.patch.object(jobs, '_launch_worker') as launch, \
                 mock.patch.object(worktree, 'create') as create:
                for raw in cases:
                    with self.subTest(raw=raw):
                        jp.write_text(raw)
                        with self.assertRaises(runner.BridgeError) as error:
                            jobs.reconcile(jid)
                        if raw.startswith('{"'):
                            self.assertIn('incomplete or corrupt active job receipt', str(error.exception))
                        calls = [jobs.running_count, lambda: jobs.active_job_for_worktree(rec['worktree_path']),
                                 lambda: worktree.cleanup(str(repo), rec['worktree_path'], rec['branch_name']),
                                 lambda: self._approve(repo, rec, 'sha256:' + '0' * 64),
                                 lambda: jobs.start('codex', dict(prompt='task', repo_path=str(repo)), 'contract'),
                                 lambda: jobs.start_land('codex', dict(prompt='land', repo_path=str(repo)), 'contract')]
                        for call in calls:
                            with self.assertRaisesRegex(runner.BridgeError,
                                    'corrupt or unreadable job receipt .*manual reconciliation required before cleanup or dispatch'):
                                call()
                        self.assertEqual(jp.read_text(), raw)
                        self.assertTrue(Path(rec['worktree_path']).is_dir())
                launch.assert_not_called()
                create.assert_not_called()
        finally:
            jobs.atomic(jp, dict(job_id=jid, status='failed'))
            worktree.cleanup(str(repo), rec['worktree_path'], rec['branch_name'])

    def test_f07_active_ownership_accepts_cli_only_and_rejects_invalid_pids(self):
        base = dict(job_id='a' * 32, status='running', recent_events=[], worktree_path='/tmp/fixture')
        self.assertFalse(jobs._has_active_ownership(base))
        for key in ('worker_pid', 'cli_pid'):
            valid = dict(base, **{key: 123})
            self.assertTrue(jobs._has_active_ownership(valid))
            for invalid in (None, True, False, 0, 1, -2, 2.0, '123'):
                for other in ({}, {'cli_pid' if key == 'worker_pid' else 'worker_pid': 124}):
                    self.assertFalse(jobs._has_active_ownership(dict(base, **other, **{key: invalid})))
        candidate = dict(base, worktree_path=None, candidates=[None, {}, {'worktree_path': '/tmp/candidate'}], cli_pid=123)
        self.assertTrue(jobs._has_active_ownership(candidate))
        jobs.atomic(jobs.job_path(base['job_id']), dict(base, cli_pid=123))
        with mock.patch.object(jobs, 'worker_state', return_value='dead'), \
             mock.patch.object(jobs, 'worker_group_state', return_value='dead'), \
             mock.patch.object(jobs, 'cli_group_state', return_value='owned'):
            self.assertEqual(jobs.reconcile(base['job_id'])['status'], 'unsettled')

    def test_f04_unborn_nested_git_parent_rejected_by_both_digests(self):
        repo, git = self.repo()
        nested = repo / 'nested'
        nested.mkdir()
        worktree.git(str(nested), 'init')
        worktree.git(str(nested), 'checkout', '-b', 'main')
        (nested / 'deep').mkdir()
        (nested / 'deep' / 'new.txt').write_text('unborn nested content')
        base = git('rev-parse', 'HEAD')
        for digest in (lambda: worktree.candidate_digest(str(repo), ref=base),
                       lambda: worktree.content_digest(str(repo), base)):
            with self.assertRaises(runner.BridgeError):
                digest()
        # Git versions differ in whether ls-files collapses an unborn repository to "nested/".
        # Exercise the parent traversal even on versions that reject that directory entry first.
        real_read = worktree._git_bytes

        def list_leaf(root, args, timeout=30):
            if args[:2] == ['ls-files', '--others']:
                return b'nested/deep/new.txt\x00'
            return real_read(root, args, timeout=timeout)

        with mock.patch.object(worktree, '_git_bytes', side_effect=list_leaf):
            for digest in (lambda: worktree.candidate_digest(str(repo), ref=base),
                           lambda: worktree.content_digest(str(repo), base)):
                with self.assertRaisesRegex(runner.BridgeError, r'nested \.git directory/file' if pc.IS_WINDOWS else 'nested git repository unsupported'):
                    digest()

    def test_f03_tools_call_ignores_unrelated_or_overridden_bad_defaults(self):
        s, sink = self.handshake('all')
        sink.seek(0)
        sink.truncate()
        env = {'AI_BRIDGE_CLAUDE_EFFORT': 'invalid', 'AI_BRIDGE_CODEX_EFFORT': 'invalid',
               'AI_BRIDGE_CODEX_MODEL': 'bad model'}
        args = dict(kind='ask', prompt='ask', cwd=str(self.root), model='cli-default', reasoning_effort='high')
        with mock.patch.dict(os.environ, env), \
             mock.patch.object(jobs, 'start_ask', return_value={'ok': True}) as run:
            s.dispatch(dict(jsonrpc='2.0', id=20, method='tools/call',
                            params=dict(name='codex_read', arguments=args)))
            for thread in s.threads:
                thread.join(2)
                self.assertFalse(thread.is_alive())
            response = json.loads(sink.getvalue())
            self.assertFalse(response['result']['isError'])
            self.assertEqual(run.call_args.args[1]['model'], 'cli-default')
            sink.seek(0)
            sink.truncate()
            with mock.patch.object(jobs, 'inspect_candidate', return_value={'ok': True}):
                s.dispatch(dict(jsonrpc='2.0', id=21, method='tools/call',
                    params=dict(name='candidate_inspect', arguments=dict(repo_path=str(self.root), worktree_path=str(self.root)))))
                for thread in s.threads:
                    thread.join(2)
                self.assertFalse(json.loads(sink.getvalue())['result']['isError'])
            with self.assertRaises(runner.BridgeError):
                server.tools_for('all')

    def test_f19_json_null_is_invalid_request_and_serving_continues(self):
        for framed in (False, True):
            with self.subTest(content_length=framed):
                messages = [b'null', b'{"jsonrpc":"2.0","id":7,"method":"ping"}']
                source = b''.join((b'Content-Length: %d\r\n\r\n' % len(m) + m) if framed else m + b'\n'
                                  for m in messages)
                sink = io.BytesIO()
                server.Server('codex', server.Transport(io.BytesIO(source), sink)).serve()
                replies = server.Transport(io.BytesIO(sink.getvalue()), io.BytesIO())
                self.assertEqual(replies.read()['error']['code'], -32600)
                self.assertEqual(replies.read()['id'], 7)
                self.assertIs(replies.read(), server.EOF)

    def test_f21_approval_timestamp_validation(self):
        path = str(self.root)
        record = dict(branch_name='branch', base_sha='base')
        digest = dict(candidate_head_sha='head', candidate_digest='digest')
        receipt = dict(repo_path='repo', worktree_path=path, branch_name='branch', base_sha='base',
                       head_sha='head', candidate_digest='digest', consumed_by=None,
                       resume_count=0, latest_snapshot_oid=None)
        now = 1700000000
        for approved in (float('nan'), float('inf'), -float('inf'), True, False, now + 2,
                         now - jobs.APPROVAL_TTL - 1, None, 'today'):
            with self.subTest(approved=approved), mock.patch.object(jobs.time, 'time', return_value=now):
                jobs._approval_path(path).write_text(json.dumps(dict(receipt, approved_epoch=approved)))
                with self.assertRaisesRegex(runner.BridgeError, 'expired'):
                    jobs._check_approval('repo', path, record, digest)
        for approved in (now, now + 1, now - jobs.APPROVAL_TTL):
            jobs.atomic(jobs._approval_path(path), dict(receipt, approved_epoch=approved))
            with mock.patch.object(jobs.time, 'time', return_value=now):
                jobs._check_approval('repo', path, record, digest)

    def test_f22_cleanup_retries_worktree_branch_and_final_manifest_failures(self):
        repo, git = self.repo()
        real_git = worktree.git
        real_write = worktree._write_manifest
        for failure in ('worktree', 'branch', 'manifest'):
            with self.subTest(failure=failure):
                rec = worktree.create(str(repo))
                path = rec['worktree_path']
                mp = worktree.manifest_path(Path(path))

                def fail_git(root, *args):
                    if args[:2] in (('worktree', 'remove'), ('branch', '-D')):
                        self.assertEqual(json.loads(mp.read_text())['state'], 'removing')
                        if args[0] == failure:
                            raise runner.BridgeError('injected removal failure')
                    return real_git(root, *args)

                def fail_write(target, row):
                    if failure == 'manifest' and row['state'] == 'removed':
                        self.assertFalse(Path(path).exists())
                        self.assertEqual(git('branch', '--list', '--', rec['branch_name']), '')
                        raise OSError('injected final write failure')
                    return real_write(target, row)

                with mock.patch.object(worktree, 'git', side_effect=fail_git), \
                     mock.patch.object(worktree, '_write_manifest', side_effect=fail_write):
                    with self.assertRaises((runner.BridgeError, OSError)):
                        worktree.cleanup(str(repo), path, rec['branch_name'])
                self.assertEqual(json.loads(mp.read_text())['state'], 'removing')
                self.assertEqual(Path(path).exists(), failure == 'worktree')
                self.assertTrue(worktree.cleanup(str(repo), path, rec['branch_name'])['cleaned'])
                self.assertEqual(json.loads(mp.read_text())['state'], 'removed')
                self.assertEqual(git('branch', '--list', '--', rec['branch_name']), '')
                self.assertTrue(worktree.cleanup(str(repo), path, rec['branch_name'])['already_clean'])
                rec['state'] = 'cleaned'
                real_write(mp, rec)
                self.assertTrue(worktree.cleanup(str(repo), path, rec['branch_name'])['already_clean'])

    def test_f26_svn_only_repository_error_in_current_or_parent_directory(self):
        svn = self.root / 'svn-project'
        (svn / '.svn').mkdir(parents=True)
        child = svn / 'child'
        child.mkdir()
        for path in (svn, child):
            with self.assertRaisesRegex(runner.BridgeError, 'SVN-only repository detected; Mode A requires Git'):
                worktree.repository(str(path))
        with self.assertRaises(runner.BridgeError) as error:
            worktree.repository(str(self.root))
        self.assertNotIn('SVN-only', str(error.exception))
        repo, _ = self.repo()
        (repo / '.svn').mkdir()
        self.assertEqual(worktree.repository(str(repo)), str(repo.resolve()))

    def test_f29_git_init_fixtures_use_compatible_branch_checkout(self):
        import ast
        tree = ast.parse(Path(__file__).read_text(encoding='utf-8'))
        for node in ast.walk(tree):
            if isinstance(node, ast.Call):
                for arg in node.args:
                    if isinstance(arg, (ast.List, ast.Tuple)):
                        values = [v.value for v in arg.elts if isinstance(v, ast.Constant)]
                    else:
                        values = [v.value for v in node.args if isinstance(v, ast.Constant)]
                    if 'init' in values:
                        self.assertNotIn('-b', values)

    def test_read_timeout_defaults_and_overrides_reach_worker_metadata(self):
        repo, _ = self.repo()
        env = dict(AI_BRIDGE_ALLOW_OPENCODE_APP_POLICY='1', AI_BRIDGE_DEEPSEEK_READONLY_PROFILE='fixture')
        with mock.patch.dict(os.environ, env), mock.patch.object(jobs, '_launch_worker') as launch:
            for engine in runner.ENGINES:
                for kind, default in (('ask', 300), ('review', 1200)):
                    for override in (None, 42):
                        with self.subTest(engine=engine, kind=kind, override=override):
                            args = dict(kind=kind, cwd=str(repo))
                            if kind == 'ask':
                                args['prompt'] = 'ask'
                            if override is not None:
                                args['timeout_sec'] = override
                            launch.reset_mock()
                            server.execute(engine + '_read', args)
                            launch.assert_called_once()
                            self.assertEqual(launch.call_args.args[1]['timeout_sec'], override or default)

    def test_dogfood02_stdio_concurrency_cap_two_and_slot_reuse(self):
        s, sink = self.handshake('codex')
        sink.seek(0)
        sink.truncate()
        entered = [threading.Event(), threading.Event()]
        release = threading.Event()
        count = []

        def blocked(*args):
            slot = len(count)
            count.append(slot)
            entered[slot].set()
            release.wait(2)
            return {'ok': True}

        def request(rid):
            s.dispatch(dict(jsonrpc='2.0', id=rid, method='tools/call',
                            params=dict(name='codex_read', arguments=dict(kind='ask', prompt='test', cwd=str(self.root)))))

        with mock.patch.object(server, 'execute', side_effect=blocked) as execute:
            try:
                for rid in (0, 1):
                    request(rid)
                    self.assertTrue(entered[rid].wait(1))
                request(2)
                request(0)
                replies = [json.loads(line) for line in sink.getvalue().splitlines()]
                self.assertEqual([r['id'] for r in replies], [2, 0])
                self.assertTrue(all(r['error']['code'] == -32000 and 'bridge busy' in r['error']['message'] for r in replies))
                self.assertEqual(execute.call_count, 2)
            finally:
                release.set()
                for thread in s.threads:
                    thread.join(2)
                    self.assertFalse(thread.is_alive())
        self.assertEqual(s.active, {})
        with mock.patch.object(server, 'execute', return_value={'ok': True}):
            request(3)
            for thread in s.threads:
                thread.join(2)
        self.assertIn(3, [json.loads(line)['id'] for line in sink.getvalue().splitlines() if 'result' in json.loads(line)])


class AsyncTests(unittest.TestCase):
    setUp = BridgeTests.setUp
    tearDown = BridgeTests.tearDown
    repo = BridgeTests.repo
    assert_stopped = BridgeTests.assert_stopped

    def stub_worker(self):
        path = self.root / 'stub-worker.py'
        path.write_text("""import sys,os,signal,json,threading,time
from pathlib import Path
sys.path.insert(0, %r)
import runner,worktree,jobs
runner.STATE=Path(sys.argv[4]);worktree.STATE=runner.STATE
stop=threading.Event()
signal.signal(signal.SIGTERM,lambda *_:stop.set())
payload=json.load(sys.stdin)
def fake(prompt,cwd,timeout,**kw):
    if 'error-test' in prompt:raise RuntimeError('secret should never escape')
    script="import time,json,signal,os;print(json.dumps({'type':'item.started','item':{'type':'command_execution','command':'TOKEN=private-secret curl example'}}),flush=True);time.sleep(60 if 'slow-test' in "+repr(prompt)+" else .7)"
    options={k:kw.get(k) for k in ('on_spawn','job_name')} if jobs.pc.IS_WINDOWS else {}
    r,o=runner._execute([sys.executable,'-c',script],cwd,timeout,dict(os.environ),
                        cancel=kw['cancel'],progress=kw.get('progress'),**options)
    r['answer']='ASYNC_OK' if r['ok'] else ''
    r['log_path']=runner.metadata('stub',{'ok':r['ok']})
    return r
runner.codex_exec=fake
runner.agy_exec=fake
jobs.worker(sys.argv[3],payload,stop)
""" % str(Path(server.__file__).parent))
        return path

    def launch(self, engine='codex', **extra):
        repo, git = self.repo()
        stub = self.stub_worker()
        popen = subprocess.Popen
        def launch_proc(argv, *args, **kwargs):
            if len(argv) > 1 and argv[1] == str(Path(jobs.__file__).resolve()):
                argv = [sys.executable, str(stub)] + argv[1:]
            return popen(argv, *args, **kwargs)
        with mock.patch.object(jobs.subprocess, 'Popen', side_effect=launch_proc):
            started = time.monotonic()
            result = server.execute(engine + '_write',
                                    dict(dict(prompt='dry run', repo_path=str(repo), worktree_root=str(repo / 'ignored')), **extra))
            latency = time.monotonic() - started
        self.addCleanup(lambda: jobs.cancel(result['job_id'], engine))
        self.addCleanup(lambda: worktree.cleanup(str(repo), result['worktree_path'], result['branch_name'])
                        if Path(result['worktree_path']).exists() else None)
        self._cleanups[-2:] = list(reversed(self._cleanups[-2:]))
        return result, latency, repo, git

    def test_async_start_status_persistence_and_done(self):
        start, latency, repo, git = self.launch()
        self.assertLess(latency, 5 if pc.IS_WINDOWS else 1)
        self.assertEqual(start['status'], 'running')
        self.assertEqual(start['reasoning_effort'], 'high')
        jid = start['job_id']
        running = server.execute('codex_status', {'job_id': jid})
        self.assertEqual(running['status'], 'running')
        self.assertNotIn('summary', running)
        final = server.execute('codex_status', {'job_id': jid, 'wait_sec': 10})
        self.assertEqual(final['status'], 'done', final)
        self.assertEqual(final['summary'], 'ASYNC_OK')
        self.assertEqual(git('status', '--porcelain'), '')
        disk = jobs.job_path(jid)
        if not pc.IS_WINDOWS:
            self.assertEqual(disk.stat().st_mode & 0o777, 0o600)
            self.assertEqual(disk.parent.stat().st_mode & 0o777, 0o700)
            self.assertEqual(disk.parent.parent.stat().st_mode & 0o777, 0o700)
        else:
            pc.verify_owner(disk, is_dir=False)
            pc.verify_owner(disk.parent, is_dir=True)
            pc.verify_owner(disk.parent.parent, is_dir=True)
        self.assertTrue(json.loads(disk.read_text())['title'].startswith('codex-task-'))
        self.assertNotIn('dry run', disk.read_text())
        self.assertNotIn('title', start)
        self.assertNotIn('title', final)
        self.assertNotIn('summary', disk.read_text())
        self.assertNotIn('private-secret', disk.read_text())
        self.assertIn('running command', disk.read_text())
        code = "import runner,jobs;from pathlib import Path;runner.STATE=Path(%r);print(jobs.status(%r)['status'])" % (str(runner.STATE), jid)
        out = subprocess.check_output([sys.executable, '-c', code], cwd=str(Path(server.__file__).parent), text=True)
        self.assertEqual(out.strip(), 'done')
        self.assertEqual(jobs.status(jid)['elapsed_sec'], final['elapsed_sec'])
        self.assertIn(jid, watch.render())

    def test_async_cancel_idempotent(self):
        start, _, _, _ = self.launch(prompt='slow-test')
        jid = start['job_id']
        end = server.execute('codex_cancel', {'job_id': jid})
        self.assertEqual(end['status'], 'cancelled', end)
        self.assertEqual(jobs.cli_group_state(jobs.load(jid)), 'dead')
        self.assertEqual(jobs.cancel(jid)['status'], 'cancelled')
        # _finish publishes the terminal receipt just before the supervisor exits.
        deadline = time.monotonic() + 2
        while time.monotonic() < deadline and jobs.owned(jobs.load(jid)):
            time.sleep(.01)
        self.assertFalse(jobs.owned(jobs.load(jid)))

    def test_async_timeout_persisted(self):
        start, _, _, _ = self.launch(prompt='slow-test', timeout_sec=.3)
        end = jobs.status(start['job_id'], 10)
        self.assertEqual(end['status'], 'timed_out', end)
        self.assertTrue(end['timed_out'])
        self.assertNotIn('private-secret', json.dumps(end))

    def test_async_agy_and_auto_cleanup(self):
        start, _, _, _ = self.launch(engine='agy', keep_worktree=False)
        end = server.execute('agy_status', {'job_id': start['job_id'], 'wait_sec': 10})
        self.assertEqual(end['status'], 'done', end)
        self.assertTrue(end['cleaned'])
        self.assertFalse(Path(start['worktree_path']).exists())
        with self.assertRaises(runner.BridgeError):
            jobs.status(start['job_id'], engine='codex')

    def test_async_explicit_title_local_only(self):
        start, _, _, _ = self.launch(title='verify copy behavior')
        end = jobs.status(start['job_id'], 10)
        self.assertEqual(end['status'], 'done')
        self.assertEqual(jobs.load(start['job_id'])['title'], 'verify copy behavior')
        self.assertIn('verify copy behavior', watch.render())
        self.assertNotIn('title', start)
        self.assertNotIn('title', end)

    def test_async_failure_has_safe_final_receipt(self):
        start, _, _, _ = self.launch(prompt='error-test')
        end = jobs.status(start['job_id'], 10)
        self.assertEqual(end['status'], 'failed')
        self.assertEqual(end['summary'], '')
        self.assertTrue(Path(end['log_path']).exists())
        self.assertNotIn('secret should never escape', json.dumps(end))

    def test_async_invalid_id_wait_and_unknown(self):
        for jid in ('../secret', '', 'abc'):
            with self.assertRaises(runner.BridgeError):
                server.execute('codex_status', {'job_id': jid})
        for wait in (-1, 121, True, float('nan'), float('inf')):
            with self.assertRaises(runner.BridgeError):
                server.execute('codex_status', {'job_id': 'a' * 32, 'wait_sec': wait})
        with self.assertRaises(runner.BridgeError):
            jobs.status('a' * 32)

    def test_jsonl_progress_bounded_allowlist(self):
        events = []
        parser = jobs.Progress(lambda phase, label: events.append((phase, label)))
        records = [{'type': 'turn.started'},
                   {'type': 'item.started', 'item': {'type': 'reasoning', 'text': 'Bearer secret'}},
                   {'type': 'item.started', 'item': {'type': 'command_execution', 'command': 'TOKEN=secret', 'aggregated_output': 'secret'}},
                   {'type': 'item.completed', 'item': {'type': 'file_change', 'changes': [{'path': 'secret'}]}},
                   {'type': 'item.completed', 'item': {'type': 'agent_message', 'text': 'private'}},
                   {'type': 'turn.completed'}, {'type': 'error', 'message': 'secret'}]
        raw = ('not JSON\n' + ''.join(json.dumps(r) + '\n' for r in records)).encode()
        for i in range(0, len(raw), 7):
            parser(raw[i:i + 7])
        self.assertEqual(len(events), 7)
        self.assertNotIn('secret', repr(events))
        self.assertNotIn('private', repr(events))
        parser(b'x' * 100000)
        self.assertLessEqual(len(parser.buffer), 65536)
        parser(b'\n' + json.dumps({'type': 'turn.started'}).encode() + b'\n')
        self.assertEqual(events[-1][0], 'thinking')

    def test_changed_files_count_includes_committed_and_untracked(self):
        repo, _ = self.repo()
        record = worktree.create(str(repo), worktree_root=str(repo / 'ignored'))
        try:
            p = Path(record['worktree_path'])
            (p / 'new.txt').write_text('test')
            self.assertEqual(jobs.changed_count(record), 1)
            worktree.git(str(p), 'add', '.')
            worktree.git(str(p), 'commit', '-m', 'change')
            (p / 'new.txt').write_text('again')
            (p / 'other.txt').write_text('other')
            self.assertEqual(jobs.changed_count(record), 2)
        finally:
            worktree.cleanup(str(repo), record['worktree_path'], record['branch_name'])

    def test_compact_result_no_intermediate_output(self):
        result = jobs.compact_result({'summary': 'x' * 20000, 'stdout': 'secret', 'stderr': 'secret',
                                      'commits': ['x' * 1000] * 100, 'diff_stat': 'y' * 10000})
        self.assertEqual(len(result['summary']), 8000)
        self.assertEqual(len(result['commits']), 20)
        self.assertEqual(len(result['diff_stat']), 4000)
        self.assertNotIn('secret', json.dumps(result))

    def test_async_worker_survives_mcp_eof(self):
        repo, _ = self.repo()
        stub = self.stub_worker()
        script = """import sys,json,subprocess
from pathlib import Path
sys.path.insert(0,%r)
import runner,worktree,server,jobs
runner.STATE=Path(%r);worktree.STATE=runner.STATE
real=subprocess.Popen
def popen(argv,*args,**kw):
    if len(argv)>1 and argv[1]==str(Path(jobs.__file__).resolve()):
        argv=[sys.executable,%r]+argv[1:]
    return real(argv,*args,**kw)
subprocess.Popen=popen
server.Server('codex',server.Transport(sys.stdin.buffer,sys.stdout.buffer)).serve()
""" % (str(Path(server.__file__).parent), str(runner.STATE), str(stub))
        p = subprocess.Popen([sys.executable, '-c', script], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        def call(rid, method, params):
            p.stdin.write(json.dumps(dict(jsonrpc='2.0', id=rid, method=method, params=params)).encode() + b'\n')
            p.stdin.flush()
            return json.loads(p.stdout.readline())
        start = None
        try:
            call(1, 'initialize', {'protocolVersion': '2025-11-25'})
            p.stdin.write(b'{"jsonrpc":"2.0","method":"notifications/initialized"}\n')
            p.stdin.flush()
            reply = call(2, 'tools/call', {'name': 'codex_write',
                                           'arguments': {'prompt': 'dry run', 'repo_path': str(repo), 'worktree_root': str(repo / 'ignored')}})
            receipt = json.loads(reply['result']['content'][0]['text'])
            self.assertTrue(receipt['ok'], receipt)
            self.assertIn('job_id', receipt)
            start = receipt
            self.assertEqual(start['status'], 'running')
            p.stdin.close()
            self.assertEqual(p.wait(timeout=3), 0)
            self.assertEqual(jobs.status(start['job_id'], 10)['status'], 'done')
        finally:
            if p.poll() is None:
                p.terminate()
                p.wait(timeout=5)
            if not p.stdin.closed:
                p.stdin.close()
            p.stdout.close()
            p.stderr.close()
            if start:
                jobs.cancel(start['job_id'])
                worktree.cleanup(str(repo), start['worktree_path'], start['branch_name'])

    def test_windows_worker_environment_filters_path_and_forwards_essentials(self):
        keys = ('SYSTEMROOT WINDIR COMSPEC PATHEXT USERPROFILE LOCALAPPDATA APPDATA TEMP TMP '
                'HTTP_PROXY HTTPS_PROXY ALL_PROXY NO_PROXY').split()
        values = {key: 'fixture-' + key for key in keys}
        with mock.patch.object(pc, 'IS_WINDOWS', True), mock.patch.object(os, 'pathsep', ';'), \
                mock.patch.dict(os.environ, dict(values, PATH=r'.;C:\Work\bin;;relative;D:\Git',
                                                 UNRELATED='private'), clear=True):
            env = jobs.worker_env()
        self.assertEqual(env['PATH'], r'C:\Work\bin;D:\Git')
        self.assertEqual({k: env[k] for k in keys}, values)
        self.assertNotIn('UNRELATED', env)

    def test_windows_job_identity_and_reuse(self):
        jid = 'e' * 32
        info = dict(pid=81, uid='S-1-5-21-12', started='win:133812345678901234')
        data = dict(job_id=jid, cli_pid=81, worker_pid=81)
        with mock.patch.object(pc, 'IS_WINDOWS', True), \
                mock.patch.object(pc, 'process_identity', return_value=('alive', info)) as process, \
                mock.patch.object(pc, 'query_job_object_pids', return_value=('alive', [81, 82])) as group, \
                mock.patch.object(pc, 'settle_process_tree') as settle:
            birth = jobs.identity(81)
            self.assertEqual(birth, 'win:S-1-5-21-12:win:133812345678901234')
            data.update(cli_identity=birth, worker_identity=birth)
            self.assertEqual(jobs.cli_group_state(data), 'owned')
            group.assert_called_once_with(pc.job_object_name(jid))
            self.assertEqual(jobs.worker_group_state(data), 'owned')
            process.return_value = 'alive', dict(info, started='win:133812345678901235')
            self.assertEqual(jobs.cli_group_state(data), 'unknown')
            self.assertFalse(jobs._settle_cli_group(data))
            self.assertEqual(jobs.worker_state(data), 'dead')
            jobs._settle_windows_worker(data)
            settle.assert_not_called()
            group.return_value = 'dead', []
            self.assertEqual(jobs.cli_group_state(data), 'dead')
            process.return_value = 'unknown', None
            self.assertEqual(jobs.cli_group_state(data), 'unknown')
            self.assertEqual(jobs.worker_state(data), 'unknown')
            self.assertFalse(jobs.owned(data))
            with self.assertRaises(runner.BridgeError):
                jobs.identity(81)
            process.return_value = 'dead', None
            group.return_value = 'unknown', []
            self.assertEqual(jobs.cli_group_state(data), 'unknown')
            group.return_value = 'alive', [82]
            self.assertEqual(jobs.cli_group_state(data), 'owned')
            with mock.patch.object(pc, 'terminate_job_object', return_value=True) as terminate:
                group.side_effect = [('alive', [82]), ('dead', []), ('dead', [])]
                self.assertTrue(jobs._settle_cli_group(data))
                terminate.assert_called_once_with(pc.job_object_name(jid))

    def test_windows_graceful_cancel_settles_cli_and_supervisor_by_birth(self):
        jid = 'e' * 32
        processes = {pid: dict(pid=pid, uid='S-1-5-21-12', started='win:' + str(pid)) for pid in (81, 82)}
        live = set(processes)
        # Only replace process APIs. Keep real host receipt locking, pause and cleanup.
        win = mock.Mock(wraps=pc, IS_WINDOWS=True)
        win.process_identity.side_effect = lambda pid: ('alive', processes[pid]) if pid in live else ('dead', None)
        win.query_job_object_pids.side_effect = lambda name: ('alive', [82]) if 82 in live else ('dead', [])
        def settle(pid, **kwargs):
            self.assertTrue(jobs.pause_path(jid).exists())
            live.remove(pid)
            return 'dead'
        win.settle_process_tree.side_effect = settle
        with mock.patch.object(jobs, 'pc', win):
            data = dict(job_id=jid, engine='codex', status='running', phase='thinking', recent_events=[],
                        worker_pid=81, worker_identity=jobs.identity(81), cli_pid=82, cli_identity=jobs.identity(82),
                        worktree_path=str(self.root), branch_name='ai-bridge/cancel', changed_files_count=0)
            jobs.atomic(jobs.job_path(jid), data)
            result = jobs.cancel(jid, graceful=True, drain_sec=0)
        self.assertEqual(result['status'], 'cancelled')
        self.assertFalse(result['graceful_drained'])
        self.assertFalse(jobs.pause_path(jid).exists())
        self.assertEqual(win.settle_process_tree.call_args_list, [
            mock.call(82, job_name=pc.job_object_name(jid), expected_identity=processes[82], grace_sec=3.0),
            mock.call(81, expected_identity=processes[81], grace_sec=3.0)])

    def test_windows_pending_launch_requires_dead_named_job_even_without_cli_pid(self):
        jid = 'd' * 32
        win = mock.Mock(wraps=pc, IS_WINDOWS=True)
        win.process_identity.return_value = ('dead', None)
        with mock.patch.object(jobs, 'pc', win):
            for settle in (jobs.reconcile, jobs.cancel):
                for initial in ('running', 'unsettled'):
                    with self.subTest(settle=settle.__name__, status=initial):
                        data = dict(job_id=jid, engine='codex', status=initial, phase='thinking',
                                    worker_pid=81, launch_pending=True, recent_events=[], changed_files_count=0,
                                    mode='review', cwd=str(self.root), worktree_path='', branch_name='review')
                        jobs.atomic(jobs.job_path(jid), data)
                        win.query_job_object_pids.return_value = ('unknown', [])
                        self.assertEqual(settle(jid)['status'], 'unsettled')
                        self.assertTrue(jobs.load(jid)['launch_pending'])
                        win.query_job_object_pids.assert_called_with(pc.job_object_name(jid))
                        win.query_job_object_pids.return_value = ('dead', [])
                        jobs.atomic(jobs.job_path(jid), data)
                        self.assertEqual(settle(jid)['status'], 'failed')
                        self.assertIs(jobs.load(jid)['launch_pending'], False)
            win.terminate_job_object.assert_not_called()
            win.settle_process_tree.assert_not_called()

    def test_settled_candidate_releases_only_its_own_manifest(self):
        repo, _ = self.repo()
        record = worktree.create(str(repo))
        wt = record['worktree_path']
        self.addCleanup(worktree.cleanup, str(repo), wt, record['branch_name'])
        jid, other = 'a' * 32, 'b' * 32
        data = dict(job_id=jid, engine='codex', status='running', phase='preparing',
                    worker_pid=81, recent_events=[], changed_files_count=0,
                    **{k: record[k] for k in ('worktree_path', 'repo_path', 'base_sha', 'branch_name')})
        def state():
            return worktree._read_manifest_file(worktree.manifest_path(wt))['state']
        worktree.begin_run(wt)
        jobs.atomic(jobs.job_path(jid), data)
        jobs.atomic(jobs.job_path(other), dict(data, job_id=other, status='unsettled'))
        with mock.patch.object(jobs, 'worker_state', return_value='dead'), \
             mock.patch.object(jobs, 'worker_group_state', return_value='dead'), \
             mock.patch.object(jobs, 'cli_group_state', return_value='dead'):
            self.assertEqual(jobs.reconcile(jid)['status'], 'failed')
            self.assertEqual(state(), 'in_use')
            jobs.atomic(jobs.job_path(other), dict(data, job_id=other, status='failed'))
            with worktree.hold_lease(wt):
                self.assertEqual(jobs.cancel(jid)['status'], 'failed')
                self.assertEqual(state(), 'in_use')
            self.assertEqual(jobs.status(jid)['status'], 'failed')
            self.assertEqual(state(), 'active')
            for settle in (jobs.reconcile, jobs.cancel):
                worktree.begin_run(wt)
                jobs.atomic(jobs.job_path(jid), data)
                self.assertEqual(settle(jid)['status'], 'failed')
                self.assertEqual(state(), 'active')

    def test_windows_reconcile_releases_unsettled_manifest_only_after_job_exit(self):
        repo, _ = self.repo()
        record = worktree.create(str(repo))
        wt = record['worktree_path']
        self.addCleanup(worktree.cleanup, str(repo), wt, record['branch_name'])
        jid = 'e' * 32
        worktree.begin_run(wt, job_name=pc.job_object_name(jid))
        worktree.mark_unsettled(wt, pgid=82)
        jobs.atomic(jobs.job_path(jid), dict(job_id=jid, engine='codex', status='unsettled', phase='unsettled',
                    worker_pid=81, cli_pid=82, recent_events=[], changed_files_count=0,
                    **{k: record[k] for k in ('worktree_path', 'repo_path', 'base_sha', 'branch_name')}))
        jobs.atomic(jobs.job_path(jid).with_suffix('.result.json'),
                    dict(ok=False, terminal_status='unsettled', unsettled=True, unsettled_pgid=82))
        win = mock.Mock(wraps=pc, IS_WINDOWS=True)
        win.process_identity.return_value = ('dead', None)
        with mock.patch.object(jobs, 'pc', win):
            win.query_job_object_pids.return_value = ('alive', [83])
            self.assertEqual(jobs.reconcile(jid)['status'], 'unsettled')
            self.assertEqual(worktree._read_manifest_file(worktree.manifest_path(wt))['state'], 'unsettled')
            win.query_job_object_pids.return_value = ('dead', [])
            # Simulate confirmed Job exit on every host. The receipt still needs reconciliation.
            with mock.patch.object(worktree, '_assert_run_exited'), self.assertRaisesRegex(runner.BridgeError, 'pending'):
                worktree.cleanup(str(repo), wt, record['branch_name'])
            self.assertTrue(Path(wt).is_dir())
            self.assertEqual(worktree._read_manifest_file(worktree.manifest_path(wt))['state'], 'unsettled')
            self.assertEqual(jobs.reconcile(jid)['status'], 'failed')
        self.assertEqual(worktree.owned_manifest(record['repo_path'], wt)['state'], 'active')

    def test_windows_forced_cancel_pending_launch_keeps_resume_snapshot(self):
        repo, _ = self.repo()
        record = worktree.create(str(repo))
        wt = record['worktree_path']
        self.addCleanup(worktree.cleanup, str(repo), wt, record['branch_name'])
        digest = worktree.candidate_digest(wt, 'base', record['base_sha'])['candidate_digest']
        resume = worktree.prepare_resume(str(repo), wt, digest)
        worktree.begin_run(wt)
        jid = 'd' * 32
        win = mock.Mock(wraps=pc, IS_WINDOWS=True)
        info = dict(pid=81, uid='S-1-5-21-12', started='win:123')
        win.process_identity.return_value = ('alive', info)
        win.query_job_object_pids.return_value = ('dead', [])
        def terminate(pid, **kwargs):
            self.assertEqual(pid, 81)
            win.process_identity.return_value = ('dead', None)
            return 'dead'
        win.settle_process_tree.side_effect = terminate
        with mock.patch.object(jobs, 'pc', win):
            jobs.atomic(jobs.job_path(jid), dict(job_id=jid, engine='codex', status='running', phase='thinking',
                        worker_pid=81, worker_identity=jobs.identity(81), recent_events=[], changed_files_count=0,
                        launch_pending=True, **{k: resume[k] for k in jobs.RESUME_FIELDS +
                                                ('worktree_path', 'repo_path', 'branch_name', 'base_sha')}))
            self.assertEqual(jobs.cancel(jid)['status'], 'cancelled')
            self.assertIs(jobs.load(jid)['launch_pending'], False)
            self.assertFalse(jobs.load(jid).get('resume_rollback_pending'))
        manifest = worktree.owned_manifest(record['repo_path'], wt)
        self.assertEqual(manifest['snapshot_oids'][resume['snapshot_ref']], resume['snapshot_sha'])
        self.assertEqual(worktree.git(repo, 'rev-parse', resume['snapshot_ref']), resume['snapshot_sha'])

    def test_windows_cancel_does_not_clear_unverified_job_after_worker_exit(self):
        jid = 'b' * 32
        info = dict(pid=81, uid='S-1-5-21-12', started='win:123')
        win = mock.Mock(wraps=pc, IS_WINDOWS=True)
        win.process_identity.return_value = ('alive', info)
        win.query_job_object_pids.return_value = ('unknown', [])
        def exit_worker(pid, **kwargs):
            self.assertEqual(pid, info['pid'])
            # Worker publishes its terminal receipt while the server is waiting.
            jobs.update(jid, status='cancelled', phase='cancelled', finished_epoch=time.time())
            win.process_identity.return_value = ('dead', None)
            return 'dead'
        win.settle_process_tree.side_effect = exit_worker
        with mock.patch.object(jobs, 'pc', win):
            jobs.atomic(jobs.job_path(jid), dict(job_id=jid, engine='codex', status='running',
                        phase='thinking', worker_pid=81, worker_identity=jobs.identity(81),
                        worktree_path=str(self.root), branch_name='ai-bridge/cancel', recent_events=[],
                        changed_files_count=0))
            self.assertEqual(jobs.cancel(jid)['status'], 'unsettled')
            self.assertNotIn('finished_epoch', jobs.load(jid))
            win.terminate_job_object.assert_not_called()
            win.settle_process_tree.assert_called_once_with(81, expected_identity=info, grace_sec=3.0)

    def test_windows_launch_failure_blocks_cleanup_until_supervisor_is_dead(self):
        jid = 'c' * 32
        proc = mock.Mock(pid=81)
        proc.poll.return_value = None
        win = mock.Mock(wraps=pc, IS_WINDOWS=True)
        processes = {pid: dict(pid=pid, uid='S-1-5-21-12', started='win:' + str(pid)) for pid in (81, 82)}
        win.process_identity.side_effect = lambda pid: ('alive', processes[pid]) if pid in processes else ('dead', None)
        win.query_job_object_pids.side_effect = lambda name: ('alive', [82]) if 82 in processes else ('dead', [])
        def settle(pid, **kwargs):
            self.assertTrue(jobs.load(jid)['cancel_requested'])
            self.assertEqual(kwargs['expected_identity'], processes[pid])
            if pid == proc.pid:
                return 'unknown'
            self.assertEqual(kwargs['job_name'], pc.job_object_name(jid))
            processes.pop(pid)
            return 'dead'
        win.settle_process_tree.side_effect = settle
        with mock.patch.object(jobs, 'pc', win):
            jobs.atomic(jobs.job_path(jid), dict(job_id=jid, status='running', recent_events=[],
                                                cli_pid=82, cli_identity=jobs.identity(82)))
            jobs._settle_launch_failure(jid, proc, jobs.identity(proc.pid))
            current = jobs.load(jid)
            self.assertEqual(current['status'], 'unsettled')
            self.assertEqual(current['worker_identity'], jobs.identity(proc.pid))
            self.assertEqual([c.args[0] for c in win.settle_process_tree.call_args_list], [82, 81])

    def test_cancel_recycled_pid_refuses_signal(self):
        jid = 'b' * 32
        data = dict(job_id=jid, engine='codex', status='running', phase='thinking', started_epoch=time.time(),
                    worker_pid=os.getpid(), worker_identity='other birth', recent_events=[], changed_files_count=0,
                    worktree_path='/owned/path', branch_name='ai-bridge/test')
        jobs.atomic(jobs.job_path(jid), data)
        with mock.patch.object(jobs.os, 'kill') as kill:
            self.assertEqual(jobs.cancel(jid)['status'], 'failed')
            kill.assert_not_called()

    def test_event_receipts_max_eight_and_status_five(self):
        start, _, _, _ = self.launch(prompt='slow-test')
        jid = start['job_id']
        jobs.update(jid, recent_events=['action'] * 8)
        self.assertEqual(len(jobs.load(jid)['recent_events']), 8)
        self.assertEqual(len(jobs.status(jid)['recent_events']), 5)

    def test_async_timeout_kills_resistant_descendant(self):
        pidfile = self.root / 'resistant.pid'
        child = "import os,signal,time;signal.signal(signal.SIGTERM,signal.SIG_IGN);open(%r,'w').write(str(os.getpid()));time.sleep(60)" % str(pidfile)
        parent = "import subprocess,time;subprocess.Popen(%r);print('{}',flush=True);time.sleep(60)" % [sys.executable, '-c', child]
        result, out = runner._execute([sys.executable, '-c', parent], str(self.root), .5, dict(os.environ),
                                      progress=jobs.Progress(lambda *_: None))
        self.assertTrue(result['timed_out'])
        self.assertEqual(out['stdout'], '')
        self.assert_stopped(int(pidfile.read_text()))

    def test_cleanup_refused_while_job_running_or_unsettled(self):
        start, _, repo, _ = self.launch(prompt='slow-test')
        jid = start['job_id']
        with self.assertRaises(runner.BridgeError):
            worktree.cleanup(str(repo), start['worktree_path'], start['branch_name'])
        jobs.cancel(jid)
        # Simulate supervisor loss with live CLI child -> status becomes unsettled and still blocks cleanup.
        jid2 = 'c' * 32
        p, job = pc.spawn_isolated_popen([sys.executable, '-c', 'import time;time.sleep(30)'],
                cwd=self.root, env=dict(os.environ), stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, job_name=pc.job_object_name(jid2))
        if job:
            self.addCleanup(pc.close_handle, job)
        self.addCleanup(lambda: (p.kill(), p.wait()) if p.poll() is None else None)
        data = dict(job_id=jid2, engine='codex', status='running', phase='thinking', started_epoch=time.time(),
                    worker_pid=999999, worker_identity='dead', cli_pid=p.pid, cli_identity=jobs.identity(p.pid),
                    recent_events=[], changed_files_count=0,
                    worktree_path=start['worktree_path'], branch_name=start['branch_name'])
        jobs.atomic(jobs.job_path(jid2), data)
        rec = jobs.reconcile(jid2)
        self.assertEqual(rec['status'], 'unsettled')
        with self.assertRaises(runner.BridgeError):
            worktree.cleanup(str(repo), start['worktree_path'], start['branch_name'])
        settled = jobs.cancel(jid2)
        self.assertEqual(settled['status'], 'cancelled')
        p.wait(timeout=5)
        self.assertTrue(worktree.cleanup(str(repo), start['worktree_path'], start['branch_name'])['cleaned'])

    def test_max_concurrent_jobs_cap(self):
        with mock.patch.dict(os.environ, {'AI_BRIDGE_MAX_CONCURRENT_JOBS': '1'}):
            start, _, repo, _ = self.launch(prompt='slow-test')
            with self.assertRaises(runner.BridgeError):
                server.execute('codex_write', {'prompt': 'second', 'repo_path': str(repo),
                                                    'worktree_root': str(repo / 'ignored')})
            jobs.cancel(start['job_id'])

    def test_identity_never_captures_prompt_argv(self):
        secret_arg = '-p=FAKE_PRIVATE_PROMPT_TOKEN_12345'
        p = subprocess.Popen([sys.executable, '-c', 'import time;time.sleep(30)', secret_arg])
        self.addCleanup(lambda: (p.kill(), p.wait()) if p.poll() is None else None)
        ident = jobs.identity(p.pid)
        self.assertTrue(ident)
        self.assertNotIn('FAKE_PRIVATE_PROMPT_TOKEN_12345', ident)
        self.assertNotIn('-p=', ident)
        self.assertNotIn('sleep(30)', ident)

    def test_unsettled_descendant_after_leader_exit_blocks_cleanup_and_is_killed_by_cancel(self):
        repo, _ = self.repo()
        record = worktree.create(str(repo), worktree_root=str(repo / 'ignored'))
        self.addCleanup(lambda: worktree.cleanup(str(repo), record['worktree_path'], record['branch_name'])
                        if Path(record['worktree_path']).exists() else None)
        leader_pidfile = self.root / 'leader.pid'
        child_pidfile = self.root / 'descendant.pid'
        child_code = (
            "import os,signal,time;signal.signal(signal.SIGTERM,signal.SIG_IGN);"
            "open(%r,'w').write(str(os.getpid()));time.sleep(60)" % str(child_pidfile)
        )
        leader_code = (
            "import os,subprocess,sys,time;"
            "open(%r,'w').write(str(os.getpid()));"
            "subprocess.Popen([sys.executable,'-c',%r]);"
            "time.sleep(0.5)" % (str(leader_pidfile), child_code)
        )
        jid = 'd' * 32
        # Launch leader in its own new session with AI_BRIDGE_JOB_ID; leader spawns SIGTERM-ignoring descendant then exits.
        leader, job = pc.spawn_isolated_popen([sys.executable, '-c', leader_code], cwd=self.root,
                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                job_name=pc.job_object_name(jid), env=dict(os.environ, AI_BRIDGE_JOB_ID=jid))
        if job:
            self.addCleanup(pc.close_handle, job)
        deadline = time.monotonic() + 5
        while (not leader_pidfile.exists() or not child_pidfile.exists()) and time.monotonic() < deadline:
            time.sleep(0.05)
        self.assertTrue(leader_pidfile.exists() and child_pidfile.exists())
        leader_pid = int(leader_pidfile.read_text())
        child_pid = int(child_pidfile.read_text())
        self.addCleanup(lambda: os.kill(child_pid, 9) if jobs.pgroup_alive(leader_pid) else None)
        leader_ident = jobs.identity(leader_pid)
        self.assertTrue(leader_ident)
        # Wait for leader to exit & reap it so ONLY the SIGTERM-ignoring descendant remains in pgid=leader_pid.
        leader.wait(timeout=5)
        self.assertEqual(jobs.identity(leader_pid), '')
        data = dict(job_id=jid, engine='codex', status='running', phase='thinking',
                    started_epoch=time.time() - 1, worker_pid=999999, worker_identity='dead',
                    cli_pid=leader_pid, cli_identity=leader_ident, recent_events=[], changed_files_count=0,
                    worktree_path=record['worktree_path'], branch_name=record['branch_name'])
        jobs.atomic(jobs.job_path(jid), data)
        # Even though leader exited, reconcile MUST detect verified surviving descendant and mark unsettled.
        rec = jobs.reconcile(jid)
        self.assertEqual(rec['status'], 'unsettled')
        with self.assertRaises(runner.BridgeError):
            worktree.cleanup(str(repo), record['worktree_path'], record['branch_name'])
        # Cancel MUST escalate SIGTERM -> SIGKILL across the process group and truly kill the descendant.
        settled = jobs.cancel(jid)
        self.assertEqual(settled['status'], 'cancelled')
        self.assert_stopped(child_pid)
        self.assertTrue(worktree.cleanup(str(repo), record['worktree_path'], record['branch_name'])['cleaned'])

    def test_stale_receipt_with_recycled_later_pgid_refuses_signal(self):
        # Launch an unrelated later process group (simulating OS PGID reuse after old job died).
        unrelated = subprocess.Popen([sys.executable, '-c', 'import time;time.sleep(30)'], start_new_session=True)
        self.addCleanup(lambda: (unrelated.kill(), unrelated.wait()) if unrelated.poll() is None else None)
        jid = 'e' * 32
        data = dict(job_id=jid, engine='codex', status='running', phase='thinking',
                    started_epoch=time.time() - 600, worker_pid=999999, worker_identity='dead',
                    cli_pid=unrelated.pid, cli_identity='999 999 Mon Jan  1 00:00:00 2024',
                    recent_events=[], changed_files_count=0,
                    worktree_path='/owned/path', branch_name='ai-bridge/stale')
        jobs.atomic(jobs.job_path(jid), data)
        self.assertEqual(jobs.cli_group_state(data), 'dead')
        with mock.patch.object(jobs.os, 'killpg', wraps=getattr(os, 'killpg', None), create=True) as killpg:
            res = jobs.cancel(jid)
            self.assertEqual(res['status'], 'failed')
            # Must NEVER send any non-zero signal to the recycled unrelated process group.
            nonzero = [call for call in killpg.call_args_list if len(call.args) >= 2 and call.args[1] != 0]
            self.assertEqual(nonzero, [])
        self.assertIsNone(unrelated.poll())

    @unittest.skipIf(pc.IS_WINDOWS, 'POSIX orphan and ps ownership probe')
    def test_unverified_descendant_and_ps_failure_stay_unsettled_and_refuse_signal(self):
        repo, _ = self.repo()
        record = worktree.create(str(repo), worktree_root=str(repo / 'ignored'))
        self.addCleanup(lambda: worktree.cleanup(str(repo), record['worktree_path'], record['branch_name'])
                        if Path(record['worktree_path']).exists() else None)
        leader_pidfile = self.root / 'unver-leader.pid'
        child_pidfile = self.root / 'unver-child.pid'
        child_code = "import os,time;open(%r,'w').write(str(os.getpid()));time.sleep(60)" % str(child_pidfile)
        leader_code = (
            "import os,subprocess,sys,time;"
            "open(%r,'w').write(str(os.getpid()));"
            "subprocess.Popen([sys.executable,'-c',%r]);"
            "time.sleep(0.3)" % (str(leader_pidfile), child_code)
        )
        # Launch WITHOUT AI_BRIDGE_JOB_ID so descendant ownership cannot be verified after leader exits.
        clean_env = {k: v for k, v in os.environ.items() if k != 'AI_BRIDGE_JOB_ID'}
        leader = subprocess.Popen([sys.executable, '-c', leader_code], start_new_session=True, env=clean_env)
        deadline = time.monotonic() + 5
        while (not leader_pidfile.exists() or not child_pidfile.exists()) and time.monotonic() < deadline:
            time.sleep(0.05)
        self.assertTrue(leader_pidfile.exists() and child_pidfile.exists())
        leader_pid = int(leader_pidfile.read_text())
        child_pid = int(child_pidfile.read_text())
        leader_ident = jobs.identity(leader_pid)
        leader.wait(timeout=5)
        self.addCleanup(lambda: os.kill(child_pid, 9) if jobs.pgroup_alive(leader_pid) else None)
        jid = 'f' * 32
        data = dict(job_id=jid, engine='codex', status='running', phase='thinking',
                    started_epoch=time.time() - 1, worker_pid=999999, worker_identity='dead',
                    cli_pid=leader_pid, cli_identity=leader_ident, recent_events=[], changed_files_count=0,
                    worktree_path=record['worktree_path'], branch_name=record['branch_name'])
        jobs.atomic(jobs.job_path(jid), data)
        # Ownership is unverified -> state 'unknown': stays unsettled, blocks cleanup, REFUSES signals.
        self.assertEqual(jobs.cli_group_state(data), 'unknown')
        self.assertEqual(jobs.reconcile(jid)['status'], 'unsettled')
        with self.assertRaises(runner.BridgeError):
            worktree.cleanup(str(repo), record['worktree_path'], record['branch_name'])
        with mock.patch.object(jobs.os, 'killpg', wraps=getattr(os, 'killpg', None), create=True) as killpg:
            res = jobs.cancel(jid)
            self.assertEqual(res['status'], 'unsettled')
            nonzero = [call for call in killpg.call_args_list if len(call.args) >= 2 and call.args[1] != 0]
            self.assertEqual(nonzero, [])
        # ps failure must also classify as 'unknown' and refuse signals (never fail-open).
        with mock.patch.object(jobs, '_pgroup_live_pids', return_value=None):
            self.assertEqual(jobs.cli_group_state(data), 'unknown')
        # Once the unverified process exits manually, reconcile transitions unsettled -> failed & cleanup works.
        os.kill(child_pid, 9)
        deadline = time.monotonic() + 3
        while jobs.pgroup_alive(leader_pid) and time.monotonic() < deadline:
            time.sleep(0.05)
        self.assertEqual(jobs.reconcile(jid)['status'], 'failed')
        self.assertTrue(worktree.cleanup(str(repo), record['worktree_path'], record['branch_name'])['cleaned'])

    @unittest.skipIf(pc.IS_WINDOWS, 'POSIX kernel environment marker')
    def test_argv_only_job_marker_is_rejected_and_refuses_signal(self):
        repo, _ = self.repo()
        record = worktree.create(str(repo), worktree_root=str(repo / 'ignored'))
        self.addCleanup(lambda: worktree.cleanup(str(repo), record['worktree_path'], record['branch_name'])
                        if Path(record['worktree_path']).exists() else None)
        jid = '1' * 32
        leader_pidfile = self.root / 'argv-leader.pid'
        child_pidfile = self.root / 'argv-child.pid'
        child_code = "import os,time;open(%r,'w').write(str(os.getpid()));time.sleep(60)" % str(child_pidfile)
        # Descendant gets AI_BRIDGE_JOB_ID=<jid> ONLY in argv, NOT in env!
        leader_code = (
            "import os,subprocess,sys,time;"
            "open(%r,'w').write(str(os.getpid()));"
            "subprocess.Popen([sys.executable,'-c',%r,%r]);"
            "time.sleep(0.3)" % (str(leader_pidfile), child_code, 'AI_BRIDGE_JOB_ID=' + jid)
        )
        clean_env = {k: v for k, v in os.environ.items() if k != 'AI_BRIDGE_JOB_ID'}
        leader = subprocess.Popen([sys.executable, '-c', leader_code], start_new_session=True, env=clean_env)
        deadline = time.monotonic() + 5
        while (not leader_pidfile.exists() or not child_pidfile.exists()) and time.monotonic() < deadline:
            time.sleep(0.05)
        self.assertTrue(leader_pidfile.exists() and child_pidfile.exists())
        leader_pid = int(leader_pidfile.read_text())
        child_pid = int(child_pidfile.read_text())
        leader_ident = jobs.identity(leader_pid)
        leader.wait(timeout=5)
        self.addCleanup(lambda: os.kill(child_pid, 9) if jobs.pgroup_alive(leader_pid) else None)
        data = dict(job_id=jid, engine='codex', status='running', phase='thinking',
                    started_epoch=time.time() - 1, worker_pid=999999, worker_identity='dead',
                    cli_pid=leader_pid, cli_identity=leader_ident, recent_events=[], changed_files_count=0,
                    worktree_path=record['worktree_path'], branch_name=record['branch_name'])
        jobs.atomic(jobs.job_path(jid), data)
        # argv-only marker MUST NOT verify ownership.
        self.assertFalse(jobs._pid_has_job_marker(child_pid, jid))
        self.assertEqual(jobs.cli_group_state(data), 'unknown')
        self.assertEqual(jobs.reconcile(jid)['status'], 'unsettled')
        with self.assertRaises(runner.BridgeError):
            worktree.cleanup(str(repo), record['worktree_path'], record['branch_name'])
        with mock.patch.object(jobs.os, 'killpg', wraps=getattr(os, 'killpg', None), create=True) as killpg:
            res = jobs.cancel(jid)
            self.assertEqual(res['status'], 'unsettled')
            nonzero = [call for call in killpg.call_args_list if len(call.args) >= 2 and call.args[1] != 0]
            self.assertEqual(nonzero, [])
        os.kill(child_pid, 9)
        deadline = time.monotonic() + 3
        while jobs.pgroup_alive(leader_pid) and time.monotonic() < deadline:
            time.sleep(0.05)
        self.assertEqual(jobs.reconcile(jid)['status'], 'failed')
        self.assertTrue(worktree.cleanup(str(repo), record['worktree_path'], record['branch_name'])['cleaned'])

    def test_missing_cli_identity_with_live_group_stays_unsettled_and_blocks_cleanup(self):
        repo, _ = self.repo()
        record = worktree.create(str(repo), worktree_root=str(repo / 'ignored'))
        self.addCleanup(lambda: worktree.cleanup(str(repo), record['worktree_path'], record['branch_name'])
                        if Path(record['worktree_path']).exists() else None)
        proc = subprocess.Popen([sys.executable, '-c', 'import time;time.sleep(30)'], start_new_session=True)
        self.addCleanup(lambda: (proc.kill(), proc.wait()) if proc.poll() is None else None)
        jid = '2' * 32
        # Simulate spawn-time identity() failure: cli_pid recorded, cli_identity empty.
        data = dict(job_id=jid, engine='codex', status='running', phase='thinking',
                    started_epoch=time.time() - 1, worker_pid=999999, worker_identity='dead',
                    cli_pid=proc.pid, cli_identity='', recent_events=[], changed_files_count=0,
                    worktree_path=record['worktree_path'], branch_name=record['branch_name'])
        jobs.atomic(jobs.job_path(jid), data)
        self.assertEqual(jobs.cli_group_state(data), 'unknown')
        self.assertEqual(jobs.reconcile(jid)['status'], 'unsettled')
        with self.assertRaises(runner.BridgeError):
            worktree.cleanup(str(repo), record['worktree_path'], record['branch_name'])
        with mock.patch.object(jobs.os, 'killpg', wraps=getattr(os, 'killpg', None), create=True) as killpg:
            res = jobs.cancel(jid)
            self.assertEqual(res['status'], 'unsettled')
            nonzero = [call for call in killpg.call_args_list if len(call.args) >= 2 and call.args[1] != 0]
            self.assertEqual(nonzero, [])
        proc.kill()
        proc.wait(timeout=5)
        self.assertEqual(jobs.cli_group_state(data), 'dead')
        self.assertEqual(jobs.reconcile(jid)['status'], 'failed')
        self.assertTrue(worktree.cleanup(str(repo), record['worktree_path'], record['branch_name'])['cleaned'])

    def test_transient_ps_failure_while_worker_alive_keeps_running_instead_of_false_failed(self):
        # Worker is alive in prep phase (no cli_pid yet), and ps transiently returns empty string.
        proc = subprocess.Popen([sys.executable, '-c', 'import time;time.sleep(30)'], start_new_session=True)
        self.addCleanup(lambda: (proc.kill(), proc.wait()) if proc.poll() is None else None)
        jid = '3' * 32
        data = dict(job_id=jid, engine='codex', status='running', phase='preparing',
                    started_epoch=time.time(), worker_pid=proc.pid, worker_identity=jobs.identity(proc.pid),
                    recent_events=[], changed_files_count=0,
                    worktree_path='/owned/path', branch_name='ai-bridge/prep')
        jobs.atomic(jobs.job_path(jid), data)
        probe = (mock.patch.object(pc, 'process_identity', return_value=('unknown', None))
                 if pc.IS_WINDOWS else mock.patch.object(jobs, 'identity', return_value=''))
        with probe:
            self.assertEqual(jobs.worker_state(data), 'unknown')
            self.assertEqual(jobs.reconcile(jid)['status'], 'running')
            with mock.patch.object(jobs.os, 'kill', wraps=os.kill) as kill_mock:
                res = jobs.cancel(jid)
                self.assertEqual(res['status'], 'unsettled')
                nonzero = [c for c in kill_mock.call_args_list if len(c.args) >= 2 and c.args[1] != 0]
                self.assertEqual(nonzero, [])
        proc.kill()
        proc.wait(timeout=5)
        self.assertEqual(jobs.worker_state(data), 'dead')
        self.assertEqual(jobs.reconcile(jid)['status'], 'failed')

    def test_atomic_max_concurrent_jobs_under_concurrency(self):
        repo, _ = self.repo()
        stub = self.stub_worker()
        popen = subprocess.Popen
        def launch_proc(argv, *args, **kwargs):
            if len(argv) > 1 and argv[1] == str(Path(jobs.__file__).resolve()):
                argv = [sys.executable, str(stub)] + argv[1:]
            return popen(argv, *args, **kwargs)
        barrier = threading.Barrier(2)
        outcomes = []
        lock = threading.Lock()
        def attempt():
            barrier.wait()
            try:
                res = server.execute('codex_write', {'prompt': 'slow-test', 'repo_path': str(repo),
                                                          'worktree_root': str(repo / 'ignored')})
                with lock:
                    outcomes.append(('ok', res))
            except runner.BridgeError as exc:
                with lock:
                    outcomes.append(('err', str(exc)))
        with mock.patch.dict(os.environ, {'AI_BRIDGE_MAX_CONCURRENT_JOBS': '1'}), \
             mock.patch.object(jobs.subprocess, 'Popen', side_effect=launch_proc):
            t1 = threading.Thread(target=attempt)
            t2 = threading.Thread(target=attempt)
            t1.start()
            t2.start()
            t1.join(timeout=15)
            t2.join(timeout=15)
        try:
            ok_items = [x[1] for x in outcomes if x[0] == 'ok']
            err_items = [x[1] for x in outcomes if x[0] == 'err']
            self.assertEqual(len(ok_items), 1, outcomes)
            self.assertEqual(len(err_items), 1, outcomes)
        finally:
            for _, res in [x for x in outcomes if x[0] == 'ok']:
                jobs.cancel(res['job_id'])
                if Path(res['worktree_path']).exists():
                    worktree.cleanup(str(repo), res['worktree_path'], res['branch_name'])

    def test_codex_json_flag_and_last_answer_only(self):
        def fake(engine, args, cwd, timeout, stdin='', cancel=None, progress=None):
            self.assertIn('--json', args)
            self.assertIn('--ignore-user-config', args)
            progress(b'{"type":"turn.started"}\n')
            Path(args[args.index('-o') + 1]).write_text('FINAL_ONLY')
            return {'ok': True}, {'stdout': 'PRIVATE_INTERMEDIATE'}
        events = []
        with mock.patch.object(runner, 'run_cli', side_effect=fake):
            result = runner.codex_exec('prompt', str(self.root), 10, progress=jobs.Progress(lambda *e: events.append(e)))
        self.assertEqual(result['answer'], 'FINAL_ONLY')
        self.assertNotIn('PRIVATE_INTERMEDIATE', json.dumps(result))
        self.assertTrue(events)

    def test_async_large_payload_uses_private_file_and_settles_on_launch_failure(self):
        repo, _ = self.repo()
        fake = self.root / 'fake-codex-large'
        fake = codex_fixture(fake, 'LARGE_OK')
        big_prompt = 'A' * 110000
        with mock.patch.dict(os.environ, {'AI_BRIDGE_CODEX_BIN': str(fake)}):
            started = jobs.start('codex', {'prompt': big_prompt, 'repo_path': str(repo),
                                           'keep_worktree': False, 'timeout_sec': 30}, 'CONTRACT')
            done = jobs.status(started['job_id'], wait_sec=20, engine='codex')
            self.assertEqual(done['status'], 'done')
            self.assertEqual(done['summary'], 'LARGE_OK')
            # Zero named payload files anywhere in STATE (unlinked anonymous FD).
            self.assertEqual(list(runner.STATE.rglob('*payload*')), [])

            # Simulate worker SIGKILL immediately after spawn -> still zero named payload residue.
            real_popen = jobs.subprocess.Popen
            def spawn_and_sigkill(argv, *args, **kwargs):
                p = real_popen(argv, *args, **kwargs)
                if isinstance(argv, (list, tuple)) and '--worker' in argv:
                    p.kill()
                    p.wait(timeout=5)
                return p
            with mock.patch.object(jobs.subprocess, 'Popen', side_effect=spawn_and_sigkill):
                try:
                    res = jobs.start('codex', {'prompt': 'sigkill-payload-secret', 'repo_path': str(repo),
                                               'keep_worktree': True, 'timeout_sec': 30}, 'CONTRACT')
                    jobs.status(res['job_id'], wait_sec=5, engine='codex')
                except runner.BridgeError:
                    pass
            self.assertEqual(list(runner.STATE.rglob('*payload*')), [])

    @unittest.skipIf(pc.IS_WINDOWS, 'POSIX SIGKILL and surviving independent PGID')
    def test_async_launch_failure_settles_sigterm_ignoring_cli_and_preserves_unsettled(self):
        repo, _ = self.repo()
        pidfile = self.root / 'stubborn-cli.pid'
        readyfile = self.root / 'stubborn-cli.ready'
        stubborn = self.root / 'fake-codex-stubborn'
        stubborn.write_text(
            f'#!{sys.executable}\n'
            'import os, signal\nfrom pathlib import Path\n'
            'signal.signal(signal.SIGTERM, signal.SIG_IGN)\n'
            f'Path({str(pidfile)!r}).write_text(str(os.getpid()))\n'
            f'Path({str(readyfile)!r}).touch()\n'
            # No natural exit or pipe output: only explicit cancellation/kill can end this CLI.
            'while True:\n    signal.pause()\n')
        stubborn.chmod(0o755)

        def fail_after_cli_spawn(captured):
            def hook(job_id):
                captured['job_id'] = job_id
                deadline = time.monotonic() + 30
                while time.monotonic() < deadline:
                    data = jobs.load(job_id)
                    if data.get('cli_pid') and data.get('cli_identity'):
                        # Retain ownership for cleanup even if the ready barrier times out.
                        captured.update(cli_pid=data['cli_pid'], cli_identity=data['cli_identity'])
                    if (readyfile.exists() and data.get('cli_identity')
                            and data.get('cli_pid') == int(pidfile.read_text().strip())):
                        self.assertEqual(jobs.cli_group_state(data), 'owned')
                        captured['barrier_reached'] = True
                        raise RuntimeError('injected post-spawn failure')
                    time.sleep(0.05)
                self.fail('CLI ready barrier and persisted identity not reached before injected failure')
            return hook

        def kill_supervisor(proc, grace=3):
            # Sending TERM first lets the worker race to cancel its CLI, even with grace=0.
            # Kill directly so only launch settlement controls the independent CLI group.
            os.killpg(proc.pid, jobs.signal.SIGKILL)
            proc.wait(timeout=10)

        def cleanup_cli(captured):
            pid = captured.get('cli_pid')
            if pid and jobs.identity(pid) == captured['cli_identity']:
                try:
                    os.killpg(pid, jobs.signal.SIGKILL)
                except ProcessLookupError:
                    pass

        with mock.patch.dict(os.environ, {'AI_BRIDGE_CODEX_BIN': str(stubborn)}):
            # Case A: supervisor is abruptly SIGKILLed before it can settle stubborn CLI ->
            # _settle_launch_failure must independently settle the CLI group completely.
            cap_a = {}
            self.addCleanup(cleanup_cli, cap_a)
            with mock.patch.object(jobs, 'record_recent', side_effect=fail_after_cli_spawn(cap_a)), \
                 mock.patch.object(runner, 'stop_group', side_effect=kill_supervisor):
                with self.assertRaises(runner.BridgeError):
                    jobs.start('codex', {'prompt': 'fail-after-spawn', 'repo_path': str(repo),
                                         'keep_worktree': True, 'timeout_sec': 1800}, 'CONTRACT')
                self.assertTrue(cap_a.get('barrier_reached'))
            cli_pid_a = cap_a['cli_pid']
            self.assert_stopped(cli_pid_a)
            data_a = jobs.load(cap_a['job_id'])
            self.assertEqual((data_a['cli_pid'], data_a['cli_identity']),
                             (cli_pid_a, cap_a['cli_identity']))
            self.assertEqual(data_a['status'], 'failed')
            self.assertEqual(jobs.cli_group_state(data_a), 'dead')
            worktree.cleanup(str(repo), data_a['worktree_path'], data_a['branch_name'])
            pidfile.unlink()
            readyfile.unlink()

            # Case B: supervisor is abruptly SIGKILLed AND CLI settlement fails -> MUST stay unsettled
            # and block cleanup until explicit cancel settles the CLI group.
            cap_b = {}
            self.addCleanup(cleanup_cli, cap_b)
            with mock.patch.object(jobs, 'record_recent', side_effect=fail_after_cli_spawn(cap_b)), \
                 mock.patch.object(runner, 'stop_group', side_effect=kill_supervisor), \
                 mock.patch.object(jobs, '_settle_cli_group', return_value=False) as settle:
                with self.assertRaises(runner.BridgeError):
                    jobs.start('codex', {'prompt': 'fail-unsettled', 'repo_path': str(repo),
                                         'keep_worktree': True, 'timeout_sec': 1800}, 'CONTRACT')
                self.assertTrue(cap_b.get('barrier_reached'))
                settle.assert_called_once()
            cli_pid_b = cap_b['cli_pid']
            data_b = jobs.load(cap_b['job_id'])
            self.assertEqual((data_b['cli_pid'], data_b['cli_identity']),
                             (cli_pid_b, cap_b['cli_identity']))
            self.assertEqual(data_b['status'], 'unsettled')
            self.assertEqual(jobs.cli_group_state(data_b), 'owned')
            self.assertIsNone(os.kill(cli_pid_b, 0))
            self.assertEqual(jobs.active_job_for_worktree(data_b['worktree_path']), cap_b['job_id'])
            with self.assertRaises(runner.BridgeError):
                worktree.cleanup(str(repo), data_b['worktree_path'], data_b['branch_name'])
            self.assertEqual(jobs.cli_group_state(jobs.load(cap_b['job_id'])), 'owned')
            # Now explicit cancel settles the surviving CLI group and unblocks cleanup.
            cancelled = jobs.cancel(cap_b['job_id'], engine='codex')
            self.assertEqual(cancelled['status'], 'cancelled')
            self.assert_stopped(cli_pid_b)
            worktree.cleanup(str(repo), data_b['worktree_path'], data_b['branch_name'])

    def test_payload_fd_permissions_short_writes_and_error_cleanup(self):
        payload = {'record': {'k': 'v'}, 'prompt': 'hello-' * 500}
        if pc.IS_WINDOWS:
            with jobs._payload_fd(payload) as stream:
                self.assertTrue(os.get_inheritable(stream.fileno()))
                self.assertEqual(json.load(stream), payload)
            self.assertTrue(stream.closed)
            return
        real_write = os.write
        # 1. Permissions (0600), unlinked (st_nlink == 0), and short-write loop integrity.
        def short_write(fd, data):
            chunk = bytes(data)[:17]
            return real_write(fd, chunk)
        with mock.patch.object(jobs.os, 'write', side_effect=short_write):
            fd = jobs._payload_fd(payload)
        try:
            st = os.fstat(fd)
            self.assertEqual(st.st_mode & 0o777, 0o600)
            self.assertEqual(st.st_nlink, 0)
            self.assertEqual(list((runner.STATE / 'runtime').glob('*payload*')), [])
            with os.fdopen(fd, 'r') as fh:
                fd = None
                self.assertEqual(json.load(fh), payload)
        finally:
            if fd is not None:
                os.close(fd)

        # 2. Mid-write OSError must close FD and leave zero files behind.
        opened = {}
        real_open = os.open
        def track_open(path, flags, mode=0o777, **kwargs):
            f = real_open(path, flags, mode, **kwargs)
            if Path(path).name.startswith('payload-'):
                opened['fd'] = f
            return f
        calls = {'n': 0}
        def fail_second_write(fd, data):
            calls['n'] += 1
            if calls['n'] >= 2:
                raise OSError('disk full')
            return real_write(fd, bytes(data)[:10])
        with mock.patch.object(jobs.os, 'open', side_effect=track_open), \
             mock.patch.object(jobs.os, 'write', side_effect=fail_second_write):
            with self.assertRaises(OSError):
                jobs._payload_fd(payload)
        with self.assertRaises(OSError):
            os.fstat(opened['fd'])
        self.assertEqual(list((runner.STATE / 'runtime').glob('*payload*')), [])

    @unittest.skipIf(pc.IS_WINDOWS, 'POSIX supervisor PGID and shell git wrapper')
    def test_launch_failure_leader_exited_with_live_group_child_and_prep_registration(self):
        repo, _ = self.repo()
        # Part 1: Supervisor leader exits immediately after spawning a stubborn Python child in its own PGID.
        child_pidfile = self.root / 'sup-group-child.pid'
        leader_script = self.root / 'early-exit-leader.py'
        child_code = f'import os, signal, time; signal.signal(signal.SIGTERM, signal.SIG_IGN); open({str(child_pidfile)!r}, "w").write(str(os.getpid())); time.sleep(60)'
        leader_script.write_text(
            'import subprocess, sys\n'
            f'subprocess.Popen([sys.executable, "-c", {child_code!r}])\n'
            'sys.exit(0)\n'
        )
        # Case 1a: _settle_launch_failure still settles supervisor's PGID even when leader already exited.
        record1 = worktree.create(str(repo), checkout=False)
        jid1 = 'a' * 32
        p1 = subprocess.Popen([sys.executable, str(leader_script)], start_new_session=True,
                              env=dict(os.environ, AI_BRIDGE_JOB_ID=jid1))
        p1.wait(timeout=5)
        deadline = time.monotonic() + 5
        while not child_pidfile.exists() and time.monotonic() < deadline:
            time.sleep(0.05)
        self.assertTrue(child_pidfile.exists())
        cpid1 = int(child_pidfile.read_text().strip())
        jobs.atomic(jobs.job_path(jid1), dict(
            job_id=jid1, engine='codex', status='running', phase='preparing',
            model='gpt-6.1-sol', reasoning_effort='high', started_at='2026-01-01T00:00:00Z',
            started_epoch=time.time(), updated_at=time.time(), recent_events=[],
            changed_files_count=0, timeout_sec=30, title='t1',
            worker_pid=p1.pid, worker_identity='exited-leader',
            **{k: record1[k] for k in ('repo_path', 'worktree_path', 'branch_name', 'base_sha')}))
        jobs._settle_launch_failure(jid1, p1)
        self.assert_stopped(cpid1)
        self.assertEqual(jobs.load(jid1)['status'], 'failed')
        worktree.cleanup(str(repo), record1['worktree_path'], record1['branch_name'])
        child_pidfile.unlink()

        # Case 1b: If supervisor group child survives, status MUST stay unsettled and block cleanup until cancel.
        record2 = worktree.create(str(repo), checkout=False)
        jid2 = 'b' * 32
        p2 = subprocess.Popen([sys.executable, str(leader_script)], start_new_session=True,
                              env=dict(os.environ, AI_BRIDGE_JOB_ID=jid2))
        p2.wait(timeout=5)
        deadline = time.monotonic() + 5
        while not child_pidfile.exists() and time.monotonic() < deadline:
            time.sleep(0.05)
        self.assertTrue(child_pidfile.exists())
        cpid2 = int(child_pidfile.read_text().strip())
        jobs.atomic(jobs.job_path(jid2), dict(
            job_id=jid2, engine='codex', status='running', phase='preparing',
            model='gpt-6.1-sol', reasoning_effort='high', started_at='2026-01-01T00:00:00Z',
            started_epoch=time.time(), updated_at=time.time(), recent_events=[],
            changed_files_count=0, timeout_sec=30, title='t2',
            worker_pid=p2.pid, worker_identity='exited-leader',
            **{k: record2[k] for k in ('repo_path', 'worktree_path', 'branch_name', 'base_sha')}))
        with mock.patch.object(runner, 'stop_group', return_value=None):
            jobs._settle_launch_failure(jid2, p2)
        self.assertEqual(jobs.load(jid2)['status'], 'unsettled')
        self.assertEqual(jobs.reconcile(jid2)['status'], 'unsettled')
        self.assertEqual(jobs.active_job_for_worktree(record2['worktree_path']), jid2)
        with self.assertRaises(runner.BridgeError):
            worktree.cleanup(str(repo), record2['worktree_path'], record2['branch_name'])
        cancelled2 = jobs.cancel(jid2, engine='codex')
        self.assertEqual(cancelled2['status'], 'cancelled')
        self.assert_stopped(cpid2)
        worktree.cleanup(str(repo), record2['worktree_path'], record2['branch_name'])
        child_pidfile.unlink()

        # Part 2: Prep-phase git reset registers its independent process group and settles on launch failure.
        prep_pidfile = self.root / 'prep-git.pid'
        fake_git_dir = self.root / 'fake-git-bin'
        fake_git_dir.mkdir()
        real_git = shutil.which('git')
        fake_git = fake_git_dir / 'git'
        fake_git.write_text(
            '#!/bin/sh\n'
            'for a in "$@"; do\n'
            '  if [ "$a" = "reset" ]; then\n'
            f'    trap "" TERM\n    echo $$ > "{prep_pidfile}"\n    sleep 60\n    exit 0\n'
            '  fi\n'
            'done\n'
            f'exec "{real_git}" "$@"\n'
        )
        fake_git.chmod(0o755)
        fake_codex = self.root / 'fake-codex-prep'
        fake_codex.write_text('#!/bin/sh\nexit 0\n')
        fake_codex.chmod(0o755)
        # Hold the worker's real identity probe open across the launch failure.
        # A group-wide TERM here interrupts ps before the worker can publish ownership.
        probing = self.root / 'probing-prep'
        slow_ps = fake_git_dir / 'ps'
        slow_ps.write_text(
            '#!/bin/sh\n'
            'if [ -n "$AI_BRIDGE_JOB_ID" ] && [ "$1" = "-p" ] && '
            '[ "$4" = "stat=,uid=,pgid=,lstart=" ]; then\n'
            "  trap 'sleep 0.15; exit 143' TERM\n"
            f'  echo "$2" > "{probing}"\n'
            '  sleep 0.5\n'
            'fi\n'
            f'exec "{shutil.which("ps")}" "$@"\n'
        )
        slow_ps.chmod(0o755)
        cap_prep = {}
        def fail_during_prep(job_id):
            cap_prep['job_id'] = job_id
            deadline_p = time.monotonic() + 10
            while time.monotonic() < deadline_p:
                data = jobs.load(job_id)
                if (prep_pidfile.exists() and probing.exists() and data.get('cli_pid')
                        and probing.read_text().strip() == str(data['cli_pid']) and not data.get('cli_identity')):
                    cap_prep['during_probe'] = True
                    cap_prep['identity'] = jobs.identity(data['cli_pid'])
                    break
                time.sleep(0.05)
            self.assertTrue(prep_pidfile.exists(), 'prep git reset did not start')
            raise RuntimeError('injected failure during prep reset')
        with mock.patch.dict(os.environ, {'PATH': str(fake_git_dir) + ':' + os.environ.get('PATH', '/usr/bin:/bin'),
                                          'AI_BRIDGE_CODEX_BIN': str(fake_codex)}), \
             mock.patch.object(jobs, 'record_recent', side_effect=fail_during_prep):
            with self.assertRaises(runner.BridgeError):
                jobs.start('codex', {'prompt': 'prep-fail', 'repo_path': str(repo),
                                     'keep_worktree': True, 'timeout_sec': 30}, 'CONTRACT')
        prep_pid = int(prep_pidfile.read_text().strip())
        def cleanup_prep():
            if cap_prep.get('identity') and jobs.identity(prep_pid) == cap_prep['identity']:
                with contextlib.suppress(ProcessLookupError):
                    os.killpg(prep_pid, jobs.signal.SIGKILL)
        self.addCleanup(cleanup_prep)
        self.assertTrue(cap_prep.get('during_probe'))
        self.assert_stopped(prep_pid)
        prep_data = jobs.load(cap_prep['job_id'])
        self.assertEqual(prep_data['cli_pid'], prep_pid)
        self.assertTrue(prep_data.get('cli_identity'))
        self.assertEqual(prep_data['status'], 'failed')
        result = json.loads(jobs.job_path(cap_prep['job_id']).with_suffix('.result.json').read_text())
        self.assertTrue(jobs._receipt_pair_valid(prep_data, result))
        worktree.cleanup(str(repo), prep_data['worktree_path'], prep_data['branch_name'])

    def test_launch_empty_identity_persists_worker_pid_and_reconcile_keeps_unsettled(self):
        repo, _ = self.repo()
        fake_codex = self.root / 'fake-codex-empty-ident'
        fake_codex = codex_fixture(fake_codex, '', 'time.sleep(60)')
        spawned = {}
        real_popen = jobs.subprocess.Popen

        def capture_worker(argv, *args, **kwargs):
            if isinstance(argv, (list, tuple)) and '--worker' in argv:
                # Spawn an isolated sleeper in the worker's place so it stays alive while stop_group is mocked out.
                p = real_popen([sys.executable, '-c', 'import time; time.sleep(60)'],
                               stdin=kwargs.get('stdin'), stdout=subprocess.DEVNULL,
                               stderr=subprocess.DEVNULL, start_new_session=True, close_fds=True)
                spawned['proc'] = p
                spawned['job_id'] = argv[argv.index('--worker') + 1]
                return p
            return real_popen(argv, *args, **kwargs)

        try:
            with mock.patch.dict(os.environ, {'AI_BRIDGE_CODEX_BIN': str(fake_codex)}), \
                 mock.patch.object(jobs.subprocess, 'Popen', side_effect=capture_worker), \
                 mock.patch.object(jobs, 'identity', return_value=''), \
                 mock.patch.object(runner, 'stop_group', return_value=None):
                with self.assertRaises(runner.BridgeError):
                    jobs.start('codex', {'prompt': 'empty-ident', 'repo_path': str(repo),
                                         'keep_worktree': True, 'timeout_sec': 30}, 'CONTRACT')
            jid = spawned['job_id']
            proc = spawned['proc']
            saved = jobs.load(jid)
            self.assertEqual(saved['worker_pid'], proc.pid)
            self.assertEqual(saved.get('worker_identity', ''), '')
            self.assertEqual(saved['status'], 'unsettled')
            # Even WITHOUT mocking identity(), missing birth identity on live process MUST stay unsettled.
            self.assertEqual(jobs.worker_state(saved), 'unknown')
            self.assertEqual(jobs.worker_group_state(saved), 'unknown')
            self.assertEqual(jobs.reconcile(jid)['status'], 'unsettled')
            self.assertEqual(jobs.active_job_for_worktree(saved['worktree_path']), jid)
            with self.assertRaises(runner.BridgeError):
                worktree.cleanup(str(repo), saved['worktree_path'], saved['branch_name'])
            # cancel() must refuse blind signal when birth identity is missing.
            self.assertEqual(jobs.cancel(jid, engine='codex')['status'], 'unsettled')
            self.assertIsNone(proc.poll())
        finally:
            if 'proc' in spawned:
                if pc.IS_WINDOWS:
                    spawned['proc'].kill()
                else:
                    runner.stop_group(spawned['proc'], grace=0)
                spawned['proc'].wait(timeout=5)
        # Once the process group is actually dead, reconcile() converges to failed and unblocks cleanup.
        self.assertEqual(jobs.reconcile(spawned['job_id'])['status'], 'failed')
        saved_after = jobs.load(spawned['job_id'])
        worktree.cleanup(str(repo), saved_after['worktree_path'], saved_after['branch_name'])

    def test_in_process_and_detached_tasks_enforce_allowed_paths_and_bind_digest_to_review(self):
        repo, git = self.repo()
        (repo / 'pkg').mkdir()
        (repo / 'pkg' / 'mod.py').write_text('v = 1\n')
        git('add', '.')
        git('commit', '-m', 'add pkg')

        # 1. In-process worker with allowed_paths + out-of-scope edit detection + review digest match.
        def worker_fake(engine, prompt, cwd, timeout, **kw):
            self.assertIn('Allowed write paths: pkg', prompt)
            (Path(cwd) / 'pkg' / 'mod.py').write_text('v = 2\n')
            (Path(cwd) / 'original.txt').write_text('sneaky outside edit\n')
            return {'ok': True, 'answer': 'SYNC_DONE'}
        with mock.patch.object(runner, 'run_engine', side_effect=worker_fake):
            worker_res = run_job('codex_write', {
                'prompt': 'edit pkg', 'repo_path': str(repo),
                'allowed_paths': ['pkg'], 'keep_worktree': True,
            })
        try:
            self.assertTrue(worker_res['ok'])
            self.assertFalse(worker_res['scope_ok'])
            self.assertEqual(worker_res['out_of_scope_files'], ['original.txt'])
            self.assertEqual(worker_res['out_of_scope_count'], 1)
            self.assertRegex(worker_res['candidate_digest'], r'^sha256:[a-f0-9]{64}$')
            with mock.patch.object(runner, 'run_engine', return_value={'ok': True, 'answer': 'FLAGGED'}):
                rev = run_job('claude_read', {'kind': 'review',
                    'cwd': worker_res['worktree_path'], 'base': worker_res['base_sha'],
                    'expected_digest': worker_res['candidate_digest'],
                })
            self.assertTrue(rev['ok'])
            self.assertEqual(rev['candidate_digest'], worker_res['candidate_digest'])
        finally:
            worktree.cleanup(str(repo), worker_res['worktree_path'], worker_res['branch_name'])

        # 2. Async task with allowed_paths staying in scope -> scope_ok True & candidate_digest in status.
        fake_bin = self.root / 'fake-codex-scoped'
        fake_bin = codex_fixture(fake_bin, 'ASYNC_SCOPED_OK', "Path('pkg/mod.py').write_bytes(b'v = 3\\n')")
        with mock.patch.dict(os.environ, {'AI_BRIDGE_CODEX_BIN': str(fake_bin)}):
            started = server.execute('codex_write', {
                'prompt': 'edit pkg async', 'repo_path': str(repo),
                'allowed_paths': ['./pkg/'], 'keep_worktree': True, 'timeout_sec': 30,
            })
            self.assertEqual(started['allowed_paths'], ['pkg'])
            try:
                done = server.execute('codex_status', {'job_id': started['job_id'], 'wait_sec': 20})
                self.assertEqual(done['status'], 'done', done)
                self.assertTrue(done['scope_ok'])
                self.assertEqual(done['out_of_scope_files'], [])
                self.assertEqual(done['changed_files'], ['pkg/mod.py'])
                self.assertRegex(done['candidate_digest'], r'^sha256:[a-f0-9]{64}$')
                with mock.patch.object(runner, 'run_engine', return_value={'ok': True, 'answer': 'GO'}):
                    rev2 = run_job('claude_read', {'kind': 'review',
                        'cwd': done['worktree_path'], 'base': started['base_sha'],
                        'expected_digest': done['candidate_digest'],
                    })
                self.assertTrue(rev2['ok'])
                self.assertEqual(rev2['candidate_digest'], done['candidate_digest'])
            finally:
                worktree.cleanup(str(repo), started['worktree_path'], started['branch_name'])

    def test_async_task_unsettled_group_stays_unsettled_and_blocks_cleanup_until_exit(self):
        repo, _ = self.repo()
        child_pidfile = self.root / 'async-unsettled-child.pid'
        fake_codex = self.root / 'fake-codex-unsettled-async'
        child_code = (
            f'import os, signal, time; signal.signal(signal.SIGTERM, signal.SIG_IGN); '
            f'open({str(child_pidfile)!r}, "w").write(str(os.getpid())); time.sleep(60)'
        )
        fake_codex.write_text(
            f'#!{sys.executable}\n'
            'import subprocess, sys, time\n'
            f'subprocess.Popen([sys.executable, "-c", {child_code!r}])\n'
            'time.sleep(0.2)\n'
            'sys.exit(0)\n'
        )
        fake_codex.chmod(0o755)
        fake_codex = fixture_cli(fake_codex)
        record = worktree.create(str(repo), checkout=False)
        jid = 'c' * 32
        jobs.atomic(jobs.job_path(jid), dict(
            job_id=jid, engine='codex', status='running', phase='preparing',
            model='gpt-6.1-sol', reasoning_effort='high', started_at='2026-01-01T00:00:00Z',
            started_epoch=time.time(), updated_at=time.time(), recent_events=[],
            changed_files_count=0, timeout_sec=30, title='unsettled-async',
            **{k: record[k] for k in ('repo_path', 'worktree_path', 'branch_name', 'base_sha')}))
        payload = dict(record=record, prompt='async unsettled test', keep_worktree=False)
        try:
            with mock.patch.dict(os.environ, {'AI_BRIDGE_CODEX_BIN': str(fake_codex)}), \
                 deny_group_settlement(child_pidfile):
                jobs.worker(jid, payload, threading.Event())
            saved = jobs.load(jid)
            self.assertEqual(saved['status'], 'unsettled')
            self.assertNotIn('finished_epoch', saved)
            self.assertTrue(Path(record['worktree_path']).exists())
            self.assertTrue(child_pidfile.exists())
            cpid = int(child_pidfile.read_text().strip())
            if pc.IS_WINDOWS:
                self.assert_stopped(cpid)
            else:
                self.assertEqual(os.kill(cpid, 0), None)
            # Windows closes the last Job handle in runner even when settlement fails.
            if pc.IS_WINDOWS:
                self.assertEqual(jobs.cli_group_state(saved), 'dead')
                with self.assertRaises(runner.BridgeError):
                    worktree.cleanup(str(repo), record['worktree_path'], record['branch_name'])
                self.assertEqual(jobs.reconcile(jid)['status'], 'failed')
                self.assertEqual(worktree.owned_manifest(record['repo_path'], record['worktree_path'])['state'], 'active')
                self.assertTrue(worktree.cleanup(str(repo), record['worktree_path'], record['branch_name'])['cleaned'])
                return
            # Reconcile must stay unsettled and cleanup must be refused while child lives.
            self.assertEqual(jobs.reconcile(jid)['status'], 'unsettled')
            with self.assertRaises(runner.BridgeError):
                worktree.cleanup(str(repo), record['worktree_path'], record['branch_name'])
            # Explicit cancel settles the owned child group via SIGKILL and unblocks cleanup.
            cancelled = jobs.cancel(jid, engine='codex')
            self.assertEqual(cancelled['status'], 'cancelled')
            self.assert_stopped(cpid)
        finally:
            if not pc.IS_WINDOWS and child_pidfile.exists():
                cpid = int(child_pidfile.read_text().strip())
                try:
                    os.kill(cpid, jobs.signal.SIGKILL)
                except ProcessLookupError:
                    pass
                self.assert_stopped(cpid)
        cleaned = worktree.cleanup(str(repo), record['worktree_path'], record['branch_name'])
        self.assertTrue(cleaned['cleaned'])
        self.assertFalse(Path(record['worktree_path']).exists())


    def test_land_full_access_end_to_end_in_repo_root_with_audit(self):
        repo, git = self.repo()
        rec = worktree.create(str(repo))
        (Path(rec['worktree_path']) / 'original.txt').write_text('candidate\n')
        digest = worktree.stats(rec)['candidate_digest']
        record = self.root / 'land-record.txt'
        fake = self.root / 'fake-codex-land'
        fake = codex_fixture(fake, 'landing_status: landed\nnew_base_sha: n/a',
            f"Path({str(record) + '.prompt'!r}).write_bytes(prompt)\n"
            "lines = [arg('-s'), arg('-C'), os.getenv('SSH_AUTH_SOCK', 'unset'), os.getenv('GITHUB_TOKEN', 'unset')]\n"
            f"Path({str(record)!r}).write_text('\\n'.join(lines), encoding='utf-8')\n"
            "time.sleep(2)")
        args = {'prompt': 'land these candidates', 'repo_path': str(repo),
                'candidate_worktrees': [rec['worktree_path']], 'expected_digests': [digest],
                'authorized_actions': ['push'], 'timeout_sec': 60}
        env = {'AI_BRIDGE_ALLOW_FULL_ACCESS': '1', 'AI_BRIDGE_CODEX_BIN': str(fake),
               'SSH_AUTH_SOCK': '/tmp/test-agent.sock', 'GITHUB_TOKEN': 'secret-should-not-pass'}
        with mock.patch.dict(os.environ, env):
            server.execute('candidate_approve', {'repo_path': str(repo), 'worktree_path': rec['worktree_path'],
                                                 'expected_digest': digest, 'note': 'GO: full review'})
            started = server.execute('codex_land_full_access', args)
            self.assertTrue(started['ok'])
            self.assertEqual(started['mode'], 'land')
            self.assertTrue(started['full_access'])
            self.assertIn('NO SANDBOX', started['warning'])
            self.assertEqual(started['authorized_actions'], ['push'])
            # Candidate cleanup and a second landing on the same repo are refused while landing runs.
            with self.assertRaises(runner.BridgeError):
                worktree.cleanup(str(repo), rec['worktree_path'], rec['branch_name'])
            with self.assertRaises(runner.BridgeError):
                server.execute('codex_land_full_access', args)
            done = server.execute('codex_status', {'job_id': started['job_id'], 'wait_sec': 20})
            self.assertEqual(done['status'], 'done', done)
            self.assertEqual(done['mode'], 'land')
            self.assertIn('landing_status: landed', done['summary'])
            self.assertEqual(done['head_sha'], git('rev-parse', 'HEAD'))
            self.assertIn('[FULL-ACCESS]', watch.render())
        lines = record.read_text(encoding='utf-8').splitlines()
        self.assertEqual(lines[0], 'danger-full-access')
        self.assertEqual(Path(lines[1]).resolve(), repo.resolve())
        self.assertEqual(lines[2], '/tmp/test-agent.sock')
        self.assertEqual(lines[3], 'unset')
        prompt_text = Path(str(record) + '.prompt').read_text(encoding='utf-8')
        self.assertIn('FULL-ACCESS HOST LANDING', prompt_text)
        self.assertIn('landing_status, acceptance_verdict, block_cause', prompt_text)
        self.assertIn('remote_failed', prompt_text)
        self.assertNotIn('native_verification', prompt_text)
        self.assertNotIn(digest, prompt_text)
        self.assertNotIn(started['candidates'][0]['content_digest'], prompt_text)
        self.assertIn(started['candidates'][0]['head_sha'], prompt_text)
        self.assertIn('ai-bridge-wait --job-id ' + started['job_id'], started['wait_hint'])
        self.assertIn('Authorized external actions: push', prompt_text)
        logs = list((runner.STATE / 'logs').glob('*-full-access-land*.json'))
        self.assertGreaterEqual(len(logs), 2)
        for path in logs:
            self.assertNotIn('land these candidates', path.read_text())
        final = [json.loads(p.read_text()) for p in logs if json.loads(p.read_text()).get('status')]
        self.assertEqual(final[0]['status'], 'done')
        self.assertEqual(final[0]['candidates'][0]['candidate_digest'], digest)
        receipt = json.loads(jobs._approval_path(Path(rec['worktree_path']).resolve()).read_text())
        self.assertEqual(receipt['consumed_by'], started['job_id'])
        worktree.cleanup(str(repo), rec['worktree_path'], rec['branch_name'])

    def test_opencode_omit_standalone_forwarded_to_async_task_and_review_workers(self):
        repo, _ = self.repo()
        argv_log = self.root / 'opencode-argv.jsonl'
        fake = self.root / 'fake-opencode'
        fake.write_text('#!/usr/bin/env python3\nimport json, sys\n'
                        'with open(%r, "a") as f: f.write(json.dumps(sys.argv[1:]) + "\\n")\n'
                        'print(json.dumps({"type": "text", "text": "ok"}))\n' % str(argv_log))
        fake.chmod(0o755)
        fake = fixture_cli(fake)
        env = {'AI_BRIDGE_OPENCODE_BIN': str(fake),
               'AI_BRIDGE_OPENCODE_OMIT_STANDALONE': '1',
               'AI_BRIDGE_ALLOW_UNSANDBOXED_WRITE': '1',
               'AI_BRIDGE_ALLOW_OPENCODE_APP_POLICY': '1'}
        with mock.patch.dict(os.environ, env):
            self.assertEqual(jobs.worker_env('opencode').get('AI_BRIDGE_OPENCODE_OMIT_STANDALONE'), '1')
            task = jobs.start('opencode', {'prompt': 'hello', 'repo_path': str(repo)}, '')
            task_done = jobs.status(task['job_id'], wait_sec=15)
            self.assertEqual(task_done['status'], 'done')
            self.assertTrue(task_done['ok'])
            rev = jobs.start_review('opencode', {'cwd': str(repo), 'uncommitted': True}, '')
            rev_done = jobs.status(rev['job_id'], wait_sec=15)
            self.assertEqual(rev_done['status'], 'done')
            self.assertTrue(rev_done['ok'])
            worktree.cleanup(str(repo), task['worktree_path'], task['branch_name'])
        recorded = [json.loads(line) for line in argv_log.read_text().splitlines() if line.strip()]
        self.assertEqual(len(recorded), 2)
        for args in recorded:
            self.assertEqual(args[0], 'run')
            self.assertNotIn('--standalone', args)
        self.assertIn('--auto', recorded[0])
        self.assertIn('--agent', recorded[1])


class DashboardTests(unittest.TestCase):
    def test_f20_fallback_sorts_all_receipts_by_start_before_limiting(self):
        with tempfile.TemporaryDirectory(prefix='ai-bridge-watch-order-') as root:
            root = Path(root)
            for i in range(100):
                jid = '%032x' % i
                row = dict(job_id=jid, title='start-%03d' % i, status='done', phase='done',
                           started_epoch=1700000000 + i, finished_epoch=1700001000,
                           branch_name='ai-bridge/test', reasoning_effort='high',
                           changed_files_count=0, recent_events=[])
                path = root / (jid + '.json')
                path.write_text(json.dumps(row))
                # The oldest jobs were touched most recently; mtime must never evict newer starts.
                os.utime(path, (1700001000 - i, 1700001000 - i))
            with mock.patch.object(runner, 'STATE', root.parent / (root.name + '-unused')), \
                 mock.patch.object(jobs, 'directory', return_value=root), \
                 mock.patch.object(jobs, 'reconcile', side_effect=jobs.load), \
                 mock.patch.object(watch, 'scan_job_ids', wraps=watch.scan_job_ids) as scan:
                for limit in (6, 80, None):
                    with self.subTest(limit=limit):
                        output = watch.render(limit=limit, brief=True)
                        scan.assert_called_with(None)
                        count = limit or 100
                        self.assertEqual(sum('start-' in line for line in output.splitlines()), count)
                        positions = [output.index('start-%03d' % i) for i in range(99, 99 - count, -1)]
                        self.assertEqual(positions, sorted(positions))
                # Large/unbounded requests also scan all rows when a bounded recent index exists.
                (root / 'recent.json').write_text(json.dumps(['%032x' % i for i in range(64)]))
                output = watch.render(limit=80, brief=True)
                self.assertIn('start-099', output)
                self.assertNotIn('start-019', output)
                self.assertIn('start-000', watch.render(limit=None, brief=True))

    def test_f23_malformed_and_incomplete_rows_and_reconciliation_are_skipped(self):
        valid = dict(job_id='f' * 32, title='valid-row', status='done', phase='done',
                     started_epoch=1700000000, branch_name='ai-bridge/test', reasoning_effort='high',
                     changed_files_count=0, recent_events=[])
        bad = [None, [], {}, dict(valid, started_epoch='yesterday'), dict(valid, started_epoch=float('nan')),
               dict(valid, finished_epoch=[]), dict(valid, finished_epoch=None),
               dict(valid, started_epoch=-1e308, finished_epoch=1e308),
               dict(valid, started_epoch=-10**308, finished_epoch=10**308),
               dict(valid, branch_name=[]), dict(valid, phase=[]),
               dict(valid, reasoning_effort={}), dict(valid, recent_events=None),
               dict(valid, changed_files_count=[]), dict(valid, model=[]), dict(valid, status='running'),
               dict(valid, status='unsettled', worktree_path='/tmp/fixture'), dict(valid, status=[])]
        with tempfile.TemporaryDirectory(prefix='ai-bridge-watch-malformed-') as root:
            root = Path(root)
            rows = {'f' * 32: valid}
            for i, row in enumerate(bad):
                jid = '%032x' % i
                rows[jid] = dict(row, job_id=jid) if isinstance(row, dict) else row
            for jid, row in rows.items():
                (root / (jid + '.json')).write_text(json.dumps(row))
            (root / ('e' * 32 + '.json')).write_text('{')
            with mock.patch.object(jobs, 'directory', return_value=root), \
                 mock.patch.object(jobs, 'reconcile', side_effect=jobs.load):
                for brief in (False, True):
                    output = watch.render(limit=None, brief=brief)
                    self.assertEqual(output.count('valid-row'), 1)
                    self.assertNotIn('0000000000000000000000000000000', output)
                # A valid display row can become incomplete between load and reconcile.
                for result in (dict(valid, status='running'), None, dict(valid, job_id='0' * 32)):
                    with mock.patch.object(jobs, 'reconcile', return_value=result):
                        self.assertNotIn('valid-row', watch.render(limit=None))
                with mock.patch.object(jobs, 'reconcile', side_effect=runner.BridgeError('incomplete active receipt')):
                    self.assertNotIn('valid-row', watch.render(limit=None))

    def test_f28_once_snapshot_header_and_cli_forwarding(self):
        with mock.patch.object(jobs, 'load_recent_ids', return_value=[]):
            once = watch.render(once=True)
            self.assertIn('Snapshot · ', once)
            self.assertNotIn('Refreshes every', once)
            self.assertNotIn('Ctrl+C', once)
            self.assertIn('Refreshes every 1s · Ctrl+C to quit · ', watch.render())
        with mock.patch.object(sys, 'argv', ['watch.py', '--once', '--color', 'never']), \
             mock.patch.object(watch, 'render', return_value='snapshot') as render, \
             mock.patch.object(sys, 'stdout', io.StringIO()) as output, \
             mock.patch.object(watch.time, 'sleep', side_effect=AssertionError('once must exit')):
            watch.main()
            render.assert_called_once_with(color=False, limit=watch.DEFAULT_BRIEF_LIMIT, brief=True, once=True)
            self.assertEqual(output.getvalue(), 'snapshot\n')

    def test_only_latest_six_by_start_across_all_statuses(self):
        rows = []
        for i in range(7):
            rows.append(dict(job_id=('%032x' % i), title='topic-' + str(i), status='running' if i % 2 == 0 else 'done',
                             phase='thinking' if i % 2 == 0 else 'done', started_epoch=1700000000 + i,
                             finished_epoch=1700000200 - i, branch_name='ai-bridge/test', model='example-model',
                             reasoning_effort='high', changed_files_count=0, recent_events=[],
                             worktree_path='/tmp/dashboard-fixture', worker_pid=123))
        with tempfile.TemporaryDirectory(prefix='ai-bridge-watch-test-') as root:
            for row in rows:
                (Path(root) / (row['job_id'] + '.json')).write_text('{}')
            with mock.patch.object(jobs, 'directory', return_value=Path(root)), \
                 mock.patch.object(jobs, 'load', side_effect=lambda jid: rows[int(jid, 16)]), \
                 mock.patch.object(jobs, 'reconcile', side_effect=lambda jid: rows[int(jid, 16)]) as reconcile:
                output = watch.render()
        self.assertEqual(reconcile.call_count, 6)
        blocks = [block for block in output.split('\n\n')[1:] if block.strip()]
        self.assertEqual(len(blocks), 6)
        self.assertTrue(all(len(block.splitlines()) == 4 for block in blocks))
        self.assertNotIn('topic-0', output)
        self.assertIn('topic-1', output)
        positions = [output.index('topic-' + str(i)) for i in range(6, 0, -1)]
        self.assertEqual(positions, sorted(positions))
        self.assertEqual(output.count('  Start: '), 6)
        self.assertEqual(output.count('  End: '), 6)
        self.assertEqual(output.count('  End: in progress'), 3)

    def test_dashboard_uses_bounded_recent_index_without_directory_scan(self):
        rows = {}
        ordered_ids = []
        for i in range(200):
            jid = '%032x' % i
            ordered_ids.append(jid)
            rows[jid] = dict(job_id=jid, title='topic-' + str(i), status='done', phase='done',
                             started_epoch=1700000000 + i, finished_epoch=1700000500 + i,
                             branch_name='ai-bridge/test', model='example-model',
                             reasoning_effort='high', changed_files_count=0, recent_events=[])
        with tempfile.TemporaryDirectory(prefix='ai-bridge-watch-index-') as root:
            root_path = Path(root)
            for jid in ordered_ids:
                (root_path / (jid + '.json')).write_text('{}')
            # Write bounded recent.json index (newest 64 IDs).
            (root_path / 'recent.json').write_text(json.dumps(list(reversed(ordered_ids))[:64]))
            with mock.patch.object(jobs, 'directory', return_value=root_path), \
                 mock.patch.object(Path, 'glob', side_effect=AssertionError('directory scan must not run when recent.json exists')), \
                 mock.patch.object(jobs, 'load', side_effect=lambda jid: rows[jid]) as load_mock, \
                 mock.patch.object(jobs, 'reconcile', side_effect=lambda jid: rows[jid]) as reconcile_mock:
                output = watch.render()
        self.assertEqual(load_mock.call_count, 64)
        self.assertEqual(reconcile_mock.call_count, 6)
        self.assertIn('topic-199', output)
        self.assertIn('topic-194', output)
        self.assertNotIn('topic-193', output)

    def test_dashboard_history_limit_all_and_brief(self):
        rows = {}
        ordered_ids = []
        for i in range(100):
            jid = '%032x' % i
            ordered_ids.append(jid)
            rows[jid] = dict(job_id=jid, title='topic-' + str(i), status='done', phase='done',
                             started_epoch=1700000000 + i, finished_epoch=1700000500 + i,
                             branch_name='ai-bridge/test', model='example-model',
                             reasoning_effort='high', changed_files_count=0, recent_events=[])
        with tempfile.TemporaryDirectory(prefix='ai-bridge-watch-history-') as root:
            root_path = Path(root)
            for i, jid in enumerate(ordered_ids):
                path = root_path / (jid + '.json')
                path.write_text('{}')
                os.utime(path, (1700000000 + i, 1700000000 + i))
            (root_path / 'recent.json').write_text(json.dumps(list(reversed(ordered_ids))[:64]))
            with mock.patch.object(jobs, 'directory', return_value=root_path), \
                 mock.patch.object(jobs, 'load', side_effect=lambda jid: rows[jid]), \
                 mock.patch.object(jobs, 'reconcile', side_effect=lambda jid: rows[jid]):
                limited = watch.render(limit=20)
                everything = watch.render(limit=None, brief=True)
                beyond_index = watch.render(limit=80, brief=True)
        self.assertIn('Latest 20 jobs', limited)
        self.assertEqual(limited.count('  Start: '), 20)
        self.assertIn('topic-80', limited)
        self.assertNotIn('topic-79', limited)
        self.assertIn('All 100 jobs', everything)
        self.assertIn('topic-0', everything)
        self.assertNotIn('  Start: ', everything)
        self.assertEqual(sum(1 for line in everything.splitlines() if 'topic-' in line), 100)
        self.assertEqual(sum(1 for line in beyond_index.splitlines() if 'topic-' in line), 80)
        self.assertIn('topic-20', beyond_index)
        self.assertNotIn('topic-19', beyond_index)

    def test_windows_title_redaction(self):
        for drive, suffix in (('D:' + '\\', r'Users\demo\folder\file'), ('d:' + '/', 'users/demo/file')):
            self.assertEqual(jobs.sanitize_title('inspect ' + drive + suffix), 'inspect [path]')
        profile = 'D:' + '\\' + r'Users\Demo User'
        self.assertEqual(jobs.sanitize_title('inspect ' + profile + r'\folder\file now'), 'inspect [path] now')
        for quote in ('"', "'"):
            title = 'inspect ' + quote + profile + r'\folder name\private file' + quote + ' now'
            self.assertEqual(jobs.sanitize_title(title), 'inspect [path] now')

    def test_title_redaction_and_bounds(self):
        text = 'fix login /Users/alice/secret 10.0.0.1 \x1b[31mAPI_TOKEN="private secret" password=hunter2 Basic dXNlcjpwYXNz Bearer abcdef https://user:pass@example.com/foo sk-abcdef123456'
        title = jobs.sanitize_title(text)
        for secret in ('alice', '10.0.0.1', 'private secret', 'hunter2', 'dXNlcjpwYXNz', 'abcdef', 'user:pass', '\x1b'):
            self.assertNotIn(secret, title)
        self.assertIn('fix login', title)
        self.assertLessEqual(len(jobs.sanitize_title('x' * 2000)), 120)
        self.assertEqual(jobs.sanitize_title('-----BEGIN RSA PRIVATE KEY-----'), '[redacted-private-key]')
        self.assertEqual(jobs.task_title(None, 'codex', 'abcdef1234567890'), 'codex-task-abcdef12')

    def test_historical_subject_and_unknown_times(self):
        self.assertIn('historical', watch.task_subject({'branch_name': 'ai-bridge/old-task'}))
        self.assertIn('old-task', watch.task_subject({'branch_name': 'ai-bridge/old-task'}))
        self.assertEqual(watch.task_subject({'title': 'old', 'title_source': 'historical_branch', 'branch_name': 'ai-bridge/old-task'}),
                         'old (historical: from branch)')
        self.assertEqual(watch.timestamp(None), 'unknown')
        self.assertEqual(watch.timestamp(None, 'bad'), 'unknown')
        self.assertNotEqual(watch.timestamp(None, '2026-12-08T13:39:50+00:00'), 'unknown')

    def test_optional_title_schema_both_modes(self):
        for engine in runner.ENGINES:
            spec = next(t for t in server.tools_for(engine) if t['name'] == engine + '_write')
            server.validate(spec, {'prompt': 'dry run', 'repo_path': '/tmp', 'title': 'verify copy'})
            with self.assertRaises(runner.BridgeError):
                server.validate(spec, {'prompt': 'x', 'repo_path': '/tmp', 'title': 'x' * 201})


if __name__ == '__main__':
    unittest.main(verbosity=2)
