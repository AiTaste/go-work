"""Track B regression tests using synthetic CLI output and private temporary state."""
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import textwrap
import threading
import unittest
from unittest import mock

import platform_compat as pc
import runner
try:
    import server
    import worktree
except ModuleNotFoundError as exc:
    if not pc.IS_WINDOWS or exc.name != 'fcntl':
        raise
    # Exercise the real ask path and contracts before the detached supervisor is portable.
    from types import SimpleNamespace
    worktree = SimpleNamespace(STATE=runner.STATE, EXTRA_REWORK_REASON_LIMIT=500)
    supervisor = SimpleNamespace(LAND_ACTIONS=(), LAND_MAX_CANDIDATES=16, LAND_MAX_TIMEOUT=7200)
    with mock.patch.dict(sys.modules, jobs=supervisor, worktree=worktree):
        import server


class RunnerFailureTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix='ai-bridge-v160-')
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.codex = self.root / ('codex.cmd' if pc.IS_WINDOWS else 'codex')
        essential = {key: os.environ[key] for key in ('SYSTEMROOT', 'WINDIR', 'COMSPEC', 'TEMP', 'TMP')
                     if pc.IS_WINDOWS and key in os.environ}
        if pc.IS_WINDOWS:
            essential['USERPROFILE'] = str(self.root)
        env = {**essential, 'PATH': os.defpath, 'AI_BRIDGE_CODEX_BIN': str(self.codex),
               'AI_BRIDGE_ALLOW_OPENCODE_APP_POLICY': '1', 'AI_BRIDGE_DEEPSEEK_READONLY_PROFILE': 'fixture'}
        if pc.IS_WINDOWS and 'server' not in sys.modules:
            loaded = mock.patch.dict(sys.modules, server=server)
            loaded.start()
            self.addCleanup(loaded.stop)
        for patch in (mock.patch.dict(os.environ, env, clear=True),
                      mock.patch.object(runner, 'STATE', self.root / 'state'),
                      mock.patch.object(worktree, 'STATE', self.root / 'state')):
            patch.start()
            self.addCleanup(patch.stop)

    def assert_codex_failure(self, diagnostic, kind, echo=True, answer=''):
        prompt = 'PRIVATE_PROMPT'
        script = self.codex.with_suffix('.py') if pc.IS_WINDOWS else self.codex
        script.write_text(f"""#!{sys.executable}
import pathlib, sys
prompt = sys.stdin.buffer.read()
if {echo}:
    sys.stderr.buffer.write(prompt + b'\\n')
sys.stderr.buffer.write({diagnostic.encode()!r})
sys.stdout.buffer.write(b'PRIVATE_STDOUT')
pathlib.Path(sys.argv[sys.argv.index('-o') + 1]).write_bytes({answer.encode()!r})
sys.exit(1)
""", encoding='utf-8')
        if pc.IS_WINDOWS:
            self.codex.write_text(f'@echo off\n"{sys.executable}" "%~dp0codex.py" %*\n')
        else:
            self.codex.chmod(0o700)
        result = runner.run_engine('codex', server.CONTRACT + '\n' + prompt, str(self.root), 10)
        self.assertIs(result['ok'], False)
        self.assertEqual(result['exit_code'], 1)
        log = Path(result['log_path']).read_text()
        expected_echo = server.CONTRACT + '\n' + prompt + '\n' if echo else ''
        self.assertEqual(json.loads(log)['stderr_bytes'], len((expected_echo + diagnostic).encode()))
        self.assertEqual(result['answer'], '')
        for marker in (prompt, 'Local isolated bridge task', 'PRIVATE_STDOUT', *diagnostic.splitlines()):
            self.assertNotIn(marker, json.dumps(result, ensure_ascii=False))
            self.assertNotIn(marker, log)
        self.assertEqual(result['error_kind'], kind)

    def test_p4_live_01_echoed_contract_and_backend_fault(self):
        self.assert_codex_failure('Invalid request: temporary backend fault', 'cli-error')

    def test_codex_metadata_and_gateway_diagnostics_with_and_without_echo(self):
        diagnostic = ("warning: Model metadata for 'p4-unknown-model' not found.\n"
                      "Invalid request: 模型 p4-unknown-model 不在 Codex 支持列表中。")
        for echo in (True, False):
            with self.subTest(echo=echo):
                self.assert_codex_failure(diagnostic, 'model-unavailable', echo=echo)

    def test_codex_discards_partial_answer_on_failure(self):
        self.assert_codex_failure('401 unauthorized', 'auth', answer='PRIVATE_PARTIAL')

    def test_read_answers_keep_original_characters_and_private_progress(self):
        prompt = 'PRIVATE_PROMPT'
        answer = '  PRIVATE_ANSWER\n' + '中' * 65536 + '\nPRIVATE_TAIL  '
        events = []

        def execute(argv, *args, **kw):
            if engine == 'codex':
                Path(argv[argv.index('-o') + 1]).write_bytes(answer.encode())
                kw['progress'](b'{"type":"item.completed","item":{"type":"agent_message",'
                               b'"text":"PRIVATE_ANSWER PRIVATE_PROMPT"}}\n')
                stdout = ''
            elif engine == 'opencode':
                stdout = '\n'.join(json.dumps({'type': 'text', 'text': part}, ensure_ascii=False)
                                   for part in (answer[:32768], answer[32768:]))
            elif engine == 'deepseek':
                stdout = answer + '\r\n'
            else:
                stdout = json.dumps({'result': answer}, ensure_ascii=False)
            return {'ok': True, 'exit_code': 0}, {'stdout': stdout, 'stderr': prompt}

        for engine in runner.ENGINES:
            with self.subTest(engine=engine), mock.patch.object(runner, 'resolve_binary', return_value=sys.executable), \
                    mock.patch.object(runner, '_execute', side_effect=execute):
                result = runner.run_engine(engine, prompt, str(self.root), 10,
                                           progress=server.jobs.Progress(lambda *event: events.append(event)))
                self.assertTrue(result['ok'])
                self.assertEqual(len(result['answer']), len(answer))
                self.assertEqual(result['answer'], answer)
                self.assertNotIn('PRIVATE_', Path(result['log_path']).read_text(encoding='utf-8'))
        self.assertTrue(events)
        self.assertNotIn('PRIVATE_', repr(events))

    def test_read_rejects_whitespace_only_success(self):
        def run(engine, args, *rest, **kw):
            if engine == 'codex':
                Path(args[args.index('-o') + 1]).write_bytes(b' \n\t')
            stdout = json.dumps({'type': 'result', 'result': ' \n\t'})
            return {'ok': True}, {'stdout': stdout, 'stderr': ''}

        for engine in runner.ENGINES:
            with self.subTest(engine=engine), mock.patch.object(runner, 'run_cli', side_effect=run):
                result = runner.run_engine(engine, 'fixture', str(self.root), 5)
                self.assertFalse(result['ok'])
                self.assertEqual(result['answer'], '')

    def test_deepseek_padded_failure_cannot_become_plain_text(self):
        stdout = '\u3000{"status":"failed","answer":"PRIVATE_PARTIAL"}\u3000\n'
        with mock.patch.object(runner, 'run_cli', return_value=({'ok': True}, {'stdout': stdout, 'stderr': ''})):
            result = runner.run_engine('deepseek', 'fixture', str(self.root), 5)
        self.assertFalse(result['ok'])
        self.assertEqual(result['answer'], '')
        self.assertNotIn('PRIVATE_PARTIAL', repr(result))

    def test_read_cancellation_at_exit_suppresses_answer(self):
        cancel = threading.Event()

        def run(*args, **kw):
            kw['cancel'].set()
            return {'ok': True}, {'stdout': '{"result":"PRIVATE_PARTIAL"}', 'stderr': ''}

        with mock.patch.object(runner, 'run_cli', side_effect=run):
            result = runner.run_engine('claude', 'fixture', str(self.root), 5, cancel=cancel)
        self.assertFalse(result['ok'])
        self.assertEqual(result['answer'], '')
        self.assertNotIn('PRIVATE_PARTIAL', repr(result))

    def test_policy_preflight_before_launch(self):
        for engine, read_gate, write_gate in (
                ('opencode', 'AI_BRIDGE_ALLOW_OPENCODE_APP_POLICY', 'AI_BRIDGE_ALLOW_UNSANDBOXED_WRITE'),
                ('deepseek', 'AI_BRIDGE_DEEPSEEK_READONLY_PROFILE', 'AI_BRIDGE_DEEPSEEK_WRITE_PROFILE')):
            for write, required, other in ((False, read_gate, write_gate), (True, write_gate, read_gate)):
                with self.subTest(engine=engine, write=write), mock.patch.dict(os.environ, {other: '1'}, clear=True), \
                        mock.patch.object(runner, 'run_cli') as launch:
                    with self.assertRaisesRegex(runner.BridgeError, required):
                        runner.preflight_engine(engine, 'fixture', write=write)
                    with self.assertRaisesRegex(runner.BridgeError, required):
                        runner.run_engine(engine, 'fixture', str(self.root), 5, write=write)
                    launch.assert_not_called()
                    os.environ[required] = '1'
                    runner.preflight_engine(engine, 'fixture', write=write)
        with mock.patch.object(pc, 'IS_WINDOWS', True):
            for prompt in ('x' * 30001, '\U0001f310' * 15001, '"' * 15001):
                with self.assertRaisesRegex(runner.BridgeError, '30000 chars'):
                    runner.preflight_engine('deepseek', prompt)
            runner.preflight_engine('deepseek', 'x' * 30000)
            runner.preflight_engine('opencode', 'x' * 40000)

    def test_codex_transport_failure_does_not_return_answer_or_review(self):
        def failed_run(engine, args, *rest, **kwargs):
            if 'review' not in args:
                Path(args[args.index('-o') + 1]).write_text('PRIVATE_PARTIAL')
            return {'ok': False, 'error': 'request cancelled'}, {'stdout': 'PRIVATE_STDOUT', 'stderr': ''}

        with mock.patch.object(runner, 'run_cli', side_effect=failed_run):
            self.assertEqual(runner.codex_exec('question', str(self.root), 10)['answer'], '')
            self.assertEqual(runner.codex_review_exec(str(self.root), 10, 'uncommitted')['review'], '')

    def test_all_engines_ignore_user_prompt_keywords_on_failure(self):
        prompt = server.CONTRACT + '\nExplain "unknown model" and invalid credentials.\nCheck timeout.'
        for engine in runner.ENGINES:
            for stdout in ('', json.dumps({'is_error': True, 'result': prompt})):
                output = {'stdout': stdout, 'stderr': prompt + '\ntemporary backend fault'}
                with self.subTest(engine=engine, structured=bool(stdout)), \
                     mock.patch.object(runner, 'run_cli', return_value=({'ok': False}, output)):
                    result = runner.run_engine(engine, prompt, str(self.root), 10)
                    self.assertEqual(result['answer'], '')
                    self.assertEqual(result['error_kind'], 'cli-error')

    def test_claude_structured_gateway_diagnostic(self):
        output = {'stdout': json.dumps({'is_error': True, 'result': '模型不可用'}), 'stderr': ''}
        with mock.patch.object(runner, 'run_cli', return_value=({'ok': True}, output)):
            result = runner.claude_exec('question', str(self.root), 10)
        self.assertEqual(result['answer'], '')
        self.assertEqual(result['error_kind'], 'model-unavailable')

    def test_wrapped_truncated_and_json_prompt_echoes_never_self_poison(self):
        prompt = server.CONTRACT + '\nExplain invalid credentials. Then retry.\nSecond line.'
        variations = (
            ('wrapped', textwrap.fill(server.CONTRACT, width=80) + '\nExplain invalid credentials. Then retry.\nSecond line.\nbackend fault', ''),
            ('truncated', server.CONTRACT + '\nExplain invalid credentials\nbackend fault', ''),
            ('json-user', '', json.dumps({'prompt': 'Explain invalid credentials.', 'error': 'backend fault'})),
        )
        for engine in runner.ENGINES:
            for label, stderr, stdout in variations:
                with self.subTest(engine=engine, variation=label), \
                     mock.patch.object(runner, 'run_cli', return_value=({'ok': False}, {'stderr': stderr, 'stdout': stdout})):
                    result = runner.run_engine(engine, prompt, str(self.root), 10)
                    self.assertEqual(result['answer'], '')
                    self.assertEqual(result['error_kind'], 'cli-error')
        # Embedded JSON inside an echoed multiline prompt must not be parsed as an independent auth error.
        json_prompt = server.CONTRACT + '\nCheck fixture:\n{"error":"401 Unauthorized"}\nEnd.'
        for engine in runner.ENGINES:
            with self.subTest(engine=engine, variation='embedded-json-echo'), \
                 mock.patch.object(runner, 'run_cli', return_value=({'ok': False}, {'stderr': json_prompt + '\nbackend fault', 'stdout': ''})):
                result = runner.run_engine(engine, json_prompt, str(self.root), 10)
                self.assertEqual(result['error_kind'], 'cli-error')
        # Standalone matching line inside user prompt must NOT erase a genuine JSON error field.
        auth_prompt = 'Please inspect:\nNo valid credentials found\nDone.'
        auth_json = json.dumps({'is_error': True, 'error': 'No valid credentials found'})
        for engine in runner.ENGINES:
            with self.subTest(engine=engine, variation='preserve-json-error'), \
                 mock.patch.object(runner, 'run_cli', return_value=({'ok': False}, {'stderr': '', 'stdout': auth_json})):
                result = runner.run_engine(engine, auth_prompt, str(self.root), 10)
                self.assertEqual(result['error_kind'], 'auth')

    def test_json_truncated_contract_and_short_prompts_preserve_real_auth(self):
        payload = '{"input":"Local isolated bridge task. Never git push","error":"401 Unauthorized"}'
        for engine in runner.ENGINES:
            with self.subTest(engine=engine), \
                 mock.patch.object(runner, 'run_cli', return_value=({'ok': False}, {'stderr': '', 'stdout': payload})):
                result = runner.run_engine(engine, 'Local isolated bridge task. Never git push', str(self.root), 10)
                self.assertEqual(result['answer'], '')
                self.assertEqual(result['error_kind'], 'auth')
        for prompt, diag in (('credentials', 'invalid credentials'), ('login', 'login required'), ('401', 'HTTP 401')):
            with self.subTest(prompt=prompt):
                self.assertEqual(runner._failure_kind('codex', {}, {'stderr': diag}, prompt=prompt), 'auth')

    def test_codex_progress_mode_retains_stdout_error_classification(self):
        for msg, expected in (
            ('401 unauthorized', 'auth'),
            ("Model metadata for 'foo#high' not found", 'model-unavailable'),
            ('failed to connect', 'network'),
        ):
            with self.subTest(msg=msg):
                event = (json.dumps({'type': 'error', 'message': msg}) + '\n').encode()
                received = []
                def fake_exec(argv, *args, **kw):
                    kw['progress'](event)
                    return {'ok': False, 'exit_code': 1}, {'stdout': '', 'stderr': ''}
                with mock.patch.object(runner, 'resolve_binary', return_value=sys.executable), \
                     mock.patch.object(runner, '_execute', side_effect=fake_exec):
                    res = runner.codex_exec('question', str(self.root), 10, progress=received.append)
                self.assertEqual(received, [event])
                self.assertFalse(res['ok'])
                self.assertEqual(res['answer'], '')
                self.assertEqual(res['error_kind'], expected)
        # 16 KiB plaintext stdout must NOT starve a subsequent structured turn.failed numeric 401 event.
        noise = (b'x' * 16384) + b'\n'
        late_err = (json.dumps({'type': 'turn.failed', 'error': {'code': 401}}) + '\n').encode()
        def fake_exec_late(argv, *args, **kw):
            kw['progress'](noise)
            kw['progress'](late_err)
            return {'ok': False, 'exit_code': 1}, {'stdout': '', 'stderr': ''}
        with mock.patch.object(runner, 'resolve_binary', return_value=sys.executable), \
             mock.patch.object(runner, '_execute', side_effect=fake_exec_late):
            res = runner.codex_exec('question', str(self.root), 10, progress=lambda _: None)
        self.assertEqual(res['error_kind'], 'auth')

    def test_windows_agy_and_claude_stdin_and_settings_lifetime(self):
        prompt = '私有 "line" & %x%\n' + 'x' * 40960
        runtime = runner.private_dir(runner.STATE / 'runtime')
        for engine in ('agy', 'claude'):
            for fail in (False, True):
                paths = []

                def execute(argv, cwd, timeout, env, stdin, cancel):
                    pc.prepare_windows_command(argv, env)
                    self.assertNotIn(prompt, ' '.join(argv))
                    path = Path(argv[argv.index('--settings') + 1])
                    paths.append(path)
                    self.assertEqual(path.parent, runtime)
                    self.assertTrue(path.match(engine + '-settings-*.json'))
                    settings = json.loads(path.read_text(encoding='utf-8'))
                    if engine == 'agy':
                        self.assertTrue(settings['enableTerminalSandbox'])
                        self.assertIn('command(*)', settings['permissions']['deny'])
                        self.assertEqual(argv[argv.index('--input-format') + 1], 'stream-json')
                        self.assertEqual(argv[argv.index('--output-format') + 1], 'stream-json')
                        self.assertEqual(argv[-1], '-p=')
                        event = {'event': 'user', 'message': {'content': prompt}}
                        self.assertEqual(stdin, json.dumps(event, ensure_ascii=False) + '\n')
                        stdout = ('{"event":"result","result":{"response":"earlier"}}\r\n'
                                  '{"event":"message"}\r\n'
                                  '{"event":"result","result":{"status":"SUCCESS","response":"ok"}}\r\n'
                                  '{"event":"end"}\r\n')
                    else:
                        self.assertEqual(settings, {'disableAllHooks': True})
                        self.assertEqual(stdin, prompt)
                        stdout = '{"result":"ok"}'
                    if fail:
                        raise OSError('fixture spawn failure')
                    return {'ok': True}, {'stdout': stdout, 'stderr': ''}

                with self.subTest(engine=engine, fail=fail), mock.patch.object(pc, 'IS_WINDOWS', True), \
                        mock.patch.object(runner, 'private_dir', return_value=runtime) as private, \
                        mock.patch.object(runner, 'resolve_binary', return_value=r'C:\Work\tool.cmd'), \
                        mock.patch.object(runner, 'cwd_path', return_value=str(self.root)), \
                        mock.patch.object(runner, 'metadata', return_value='log'), \
                        mock.patch.object(runner, '_execute', side_effect=execute):
                    if fail:
                        with self.assertRaisesRegex(OSError, 'fixture spawn failure'):
                            runner.run_engine(engine, prompt, str(self.root), 5)
                    else:
                        result = runner.run_engine(engine, prompt, str(self.root), 5)
                        self.assertTrue(result['ok'], result)
                        self.assertEqual(result['answer'], 'ok')
                    private.assert_called_once_with(runtime)
                    self.assertEqual(len(paths), 1)
                    self.assertFalse(paths[0].exists())

    def test_windows_agy_result_validation_and_plain_json(self):
        runtime = runner.private_dir(runner.STATE / 'runtime')
        for stdout, ok in [
                ('{"response":"ok"}', True),
                ('{"event":"message","response":"partial"}', False),
                ('{"event":"result","result":"partial"}', False),
                ('{"event":"result","result":{"status":"FAILED","response":"partial"}}', False),
                ('{"event":"result","result":{"is_error":true,"response":"partial"}}', False)]:
            with self.subTest(stdout=stdout), mock.patch.object(pc, 'IS_WINDOWS', True), \
                    mock.patch.object(runner, 'private_dir', return_value=runtime), \
                    mock.patch.object(runner, 'run_cli', return_value=({'ok': True}, {'stdout': stdout, 'stderr': ''})):
                result = runner.agy_exec('question', str(self.root), 5)
                self.assertIs(result['ok'], ok)
                self.assertEqual(result['answer'], 'ok' if ok else '')

    def test_windows_opencode_prompt_only_on_stdin(self):
        prompt = 'multiline & %x%\n' + 'x' * 40960
        stdout = '{"type":"text","text":"o"}\n{"type":"text","text":"k"}\n'
        for write in (False, True):
            with self.subTest(write=write), mock.patch.object(pc, 'IS_WINDOWS', True), \
                    mock.patch.dict(os.environ, AI_BRIDGE_ALLOW_UNSANDBOXED_WRITE='1'), \
                    mock.patch.object(runner, 'run_cli', return_value=({'ok': True}, {'stdout': stdout})) as run:
                result = runner.opencode_exec(prompt, str(self.root), 5, write=write)
                self.assertTrue(result['ok'], result)
                self.assertEqual(result['answer'], 'ok')
                args = run.call_args.args[1]
                self.assertNotIn(prompt, ' '.join(args))
                pc.prepare_windows_command([r'C:\Work\o.cmd', *args], {})
                self.assertEqual(run.call_args.args[4], prompt)
                self.assertIn('OPENCODE_CONFIG_CONTENT', run.call_args.kwargs['extra_env'])

    def test_extra_env_is_validated_before_cli_dispatch(self):
        with mock.patch.dict(os.environ, AI_BRIDGE_ALLOW_FULL_ACCESS='1', PYTHONDONTWRITEBYTECODE='1'), \
                mock.patch.object(runner, 'run_cli') as run:
            for engine in ('codex', 'claude'):
                self.assertNotIn('PYTHONDONTWRITEBYTECODE', runner.minimal_env(1, engine=engine))
                for invoke, args in ((runner.run_engine, (engine,)), (getattr(runner, engine + '_exec'), ())):
                    for extra in ([], 'bad', {1: 'x'}, {'OK': 1}, {'bad-name': 'x'}, {'LOWERcase': 'x'},
                                  {'A' * 65: 'x'}, {'OK': 'x\0y'}, {'AI_BRIDGE_DEPTH': '0'},
                                  {'AI_BRIDGE_PROGRESS_FILE': 'PRIVATE_VALUE'}, {'AI_BRIDGE_ALLOW_FULL_ACCESS': '1'}):
                        with self.subTest(fn=invoke.__name__, engine=engine, extra=extra):
                            with self.assertRaises(runner.BridgeError) as error:
                                invoke(*args, 'fixture', str(self.root), 5, write=True, full_access=True, extra_env=extra)
                            self.assertNotIn('PRIVATE_VALUE', str(error.exception))
                    for extra in ({}, {'OK': 'value'}):
                        with self.subTest(fn=invoke.__name__, engine=engine, extra=extra), \
                                self.assertRaises(runner.BridgeError):
                            invoke(*args, 'fixture', str(self.root), 5, write=True, extra_env=extra)
            run.assert_not_called()

    def test_windows_command_errors_are_categorized_and_private(self):
        binary = r'C:\Work\cli.cmd'
        prefix = 'codex Windows batch wrapper (.cmd/.bat) rejected an argument'
        cases = (
            (binary, 'PRIVATE_ARG\nline', '',
             prefix + ' (control characters/newlines); use a native .exe for multiline prompts or special characters'),
            (binary, 'PRIVATE_ARG&x', '', prefix + ' (shell metacharacters); use a native .exe'),
            (binary, 'model="PRIVATE_ARG x"', '', prefix + ' (unsupported quoted or JSON argument); use a native .exe'),
            (r'C:\Work\PRIVATE_PATH:cli.cmd', 'PRIVATE_ARG', '', 'codex configured Windows executable path is invalid'),
            (binary, 'PRIVATE_ARG', 'PRIVATE_COMSPEC', 'invalid Windows COMSPEC configuration for batch wrapper'),
        )
        with mock.patch.object(pc, 'IS_WINDOWS', True), \
                mock.patch.object(runner, 'cwd_path', return_value=r'C:\Work'), \
                mock.patch.object(subprocess, 'Popen') as launch:
            for path, arg, comspec, expected in cases:
                with self.subTest(expected=expected), mock.patch.dict(os.environ, COMSPEC=comspec), \
                        mock.patch.object(runner, 'resolve_binary', return_value=path):
                    with self.assertRaises(runner.BridgeError) as error:
                        runner.run_cli('codex', [arg], r'C:\Work', 5, stdin='PRIVATE_PROMPT')
                    self.assertEqual(str(error.exception), expected)
                    self.assertTrue(error.exception.__suppress_context__)
            launch.assert_not_called()

    def test_windows_batch_fallback_preserves_unrelated_errors(self):
        with mock.patch.object(pc, 'IS_WINDOWS', True), \
                mock.patch.object(runner, 'cwd_path', return_value=r'C:\Work'), \
                mock.patch.object(runner, 'resolve_binary', return_value=r'C:\Work\cli.bat'), \
                mock.patch.object(runner, '_execute', side_effect=[
                    ValueError('Windows batch PRIVATE_ARG'), ValueError('unrelated')]):
            with self.assertRaises(runner.BridgeError) as error:
                runner.run_cli('codex', [], r'C:\Work', 5)
            self.assertNotIn('PRIVATE_ARG', str(error.exception))
            self.assertIn('native .exe', str(error.exception))
            with self.assertRaisesRegex(ValueError, 'unrelated'):
                runner.run_cli('codex', [], r'C:\Work', 5)

    def test_windows_deepseek_prompt_limit_and_batch_rejection(self):
        with mock.patch.object(pc, 'IS_WINDOWS', True), \
                mock.patch.object(runner, 'resolve_binary', return_value=r'C:\Work\dsh.cmd') as resolve, \
                mock.patch.object(runner, 'cwd_path', return_value=str(self.root)), \
                mock.patch.object(subprocess, 'Popen', side_effect=AssertionError):
            with self.assertRaisesRegex(runner.BridgeError, '30000 chars'):
                runner.deepseek_exec('x' * 30001, str(self.root), 5)
            resolve.assert_not_called()
            with mock.patch.object(runner, 'run_cli', return_value=({'ok': True}, {'stdout': 'ok'})) as run:
                runner.deepseek_exec('x' * 30000, str(self.root), 5)
                self.assertEqual(run.call_args.args[1][-1], 'x' * 30000)
            for prompt in ('private\nline', 'private&line'):
                with self.assertRaisesRegex(runner.BridgeError, r'batch wrapper.*native \.exe') as error:
                    runner.deepseek_exec(prompt, str(self.root), 5)
                self.assertNotIn('private', str(error.exception))

    def test_structured_exit_zero_escaped_unicode_deepseek_case_and_recursion_error(self):
        # JSON-escaped Chinese model-unavailable across structured engines.
        escaped = json.dumps({'is_error': True, 'error': '模型不可用'}, ensure_ascii=True)
        for engine in ('agy', 'claude', 'opencode', 'deepseek'):
            with self.subTest(engine=engine, kind='escaped'), \
                 mock.patch.object(runner, 'run_cli', return_value=({'ok': True}, {'stdout': escaped, 'stderr': ''})):
                res = runner.run_engine(engine, 'q', str(self.root), 10)
                self.assertFalse(res['ok'])
                self.assertEqual(res['answer'], '')
                self.assertEqual(res['error_kind'], 'model-unavailable')
        # DeepSeek case-insensitive status FAILED on exit 0.
        with mock.patch.object(runner, 'run_cli', return_value=(
                {'ok': True}, {'stdout': json.dumps({'status': 'FAILED', 'result': 'PRIVATE_PARTIAL'}), 'stderr': ''})):
            res = runner.deepseek_exec('q', str(self.root), 10)
            self.assertFalse(res['ok'])
            self.assertEqual(res['answer'], '')
        # Deeply nested JSON arrays must never crash with uncaught RecursionError.
        deep = ('[' * 1100) + (']' * 1100)
        for engine in ('agy', 'claude', 'opencode', 'deepseek'):
            with self.subTest(engine=engine, kind='recursion'), \
                 mock.patch.object(runner, 'run_cli', return_value=({'ok': True}, {'stdout': deep, 'stderr': ''})):
                res = runner.run_engine(engine, 'q', str(self.root), 10)
                self.assertFalse(res['ok'])
                self.assertEqual(res['answer'], '')


class EngineLaunchTests(unittest.TestCase):
    build_keys = ('GOMAXPROCS', 'CARGO_BUILD_JOBS', 'CMAKE_BUILD_PARALLEL_LEVEL', 'RAYON_NUM_THREADS')

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.cwd = str(Path(tmp.name).resolve())
        env = {key: os.environ[key] for key in ('SYSTEMROOT', 'WINDIR', 'TEMP', 'TMP')
               if pc.IS_WINDOWS and key in os.environ}
        env.update(PATH=self.cwd, AI_BRIDGE_CODEX_BIN=sys.executable, MAKEFLAGS='private', UNRELATED='private')
        for patch in (mock.patch.dict(os.environ, env, clear=True),
                      mock.patch.object(runner, 'metadata', return_value='log')):
            patch.start()
            self.addCleanup(patch.stop)

    @unittest.skipIf(pc.IS_WINDOWS, 'POSIX priority')
    def test_child_priority_environment_and_session(self):
        probe = subprocess.run([sys.executable, '-I', '-S', '-c',
                                'import os\ntry: os.nice(3)\nexcept PermissionError: raise SystemExit(77)'],
                               timeout=5)
        if probe.returncode == 77:
            os.environ['AI_BRIDGE_NICE'] = '3'
            notified = []
            with self.assertRaisesRegex(PermissionError, 'scheduling priority'):
                runner.run_cli('codex', ['-I', '-c', 'pass'], self.cwd, 5, on_spawn=notified.append)
            self.assertEqual(notified, [])
            return
        self.assertEqual(probe.returncode, 0)
        self.check_child(3)

    @unittest.skipIf(pc.IS_WINDOWS, 'POSIX session')
    def test_build_only_child_environment_and_session(self):
        self.check_child(0)

    def check_child(self, adjustment):
        before = os.getpriority(os.PRIO_PROCESS, 0)
        os.environ.update(AI_BRIDGE_NICE=f'0{adjustment}', AI_BRIDGE_BUILD_JOBS='0008')
        script = """import json, os, sys
print(json.dumps([os.getpriority(os.PRIO_PROCESS, 0), os.getpid(), os.getpgrp(),
                  sys.argv[1:], dict(os.environ)]))"""
        pids = []
        with mock.patch.object(subprocess, 'Popen', wraps=subprocess.Popen) as spawn:
            result, output = runner.run_cli('codex', ['-I', '-c', script, 'a b', '$literal'],
                                            self.cwd, 10, on_spawn=pids.append)
        self.assertEqual(os.getpriority(os.PRIO_PROCESS, 0), before)
        self.assertFalse(spawn.call_args.kwargs.get('shell'))
        self.assertIsNone(spawn.call_args.kwargs.get('preexec_fn'))
        self.assertTrue(result['ok'], result)
        nice, pid, group, args, env = json.loads(output['stdout'])
        self.assertEqual(nice, min(before + adjustment, 19))
        self.assertEqual(pids, [pid])
        self.assertEqual(group, pid)
        self.assertEqual(args, ['a b', '$literal'])
        self.assertEqual([env[k] for k in self.build_keys], ['8'] * 4)
        self.assertEqual(env['GIT_TERMINAL_PROMPT'], '0')
        self.assertEqual(env['SSH_ASKPASS_REQUIRE'], 'never')
        self.assertEqual(env['HOME'], str(runner.HOME))
        self.assertEqual(env['AI_BRIDGE_DEPTH'], '1')
        self.assertFalse({'AI_BRIDGE_NICE', 'AI_BRIDGE_BUILD_JOBS', 'MAKEFLAGS', 'UNRELATED'} & env.keys())
        self.assertNotIn('GOMAXPROCS', os.environ)
        self.assertNotIn('GIT_TERMINAL_PROMPT', os.environ)

    @unittest.skipIf(pc.IS_WINDOWS, 'POSIX priority helper')
    def test_only_exec_success_publishes_pid_even_if_engine_prints_helper_error(self):
        os.environ['AI_BRIDGE_NICE'] = '3'
        notified = []
        with mock.patch.object(pc, '_NICE_EXEC', 'import os\nos.nice = lambda n: 0\n' + pc._NICE_EXEC):
            result, _ = runner.run_cli('codex', ['-I', '-c',
                                               'raise SystemExit("unable to lower engine scheduling priority")'],
                                       self.cwd, 5, on_spawn=notified.append)
        self.assertEqual(result['exit_code'], 1)
        self.assertEqual(len(notified), 1)

    def test_default_and_zero_keep_direct_launch(self):
        for setting in ({}, {'AI_BRIDGE_NICE': '0'}):
            with self.subTest(setting=setting), mock.patch.dict(os.environ, setting), \
                    mock.patch.object(runner, '_execute', return_value=({}, {'stdout': '', 'stderr': ''})) as run:
                runner.run_cli('codex', ['exec'], self.cwd, 5)
                self.assertEqual(run.call_args.args[0], [runner.resolve_binary('codex'), 'exec'])
                self.assertFalse(run.call_args.kwargs.get('nice'))
                env = run.call_args.args[3]
                self.assertFalse(set(self.build_keys) & env.keys())
                self.assertFalse({'AI_BRIDGE_NICE', 'MAKEFLAGS', 'GIT_TERMINAL_PROMPT', 'SSH_ASKPASS_REQUIRE'} & env.keys())

    def test_priority_only_uses_operator_value_and_keeps_raw_settings_private(self):
        os.environ['AI_BRIDGE_NICE'] = '19'
        extra = {'AI_BRIDGE_NICE': '0', 'AI_BRIDGE_BUILD_JOBS': '1'}
        with mock.patch.object(runner, '_execute', return_value=({}, {'stdout': '', 'stderr': ''})) as run:
            runner.run_cli('codex', [], self.cwd, 5, extra_env=extra)
        self.assertEqual(run.call_args.kwargs['nice'], 19)
        env = run.call_args.args[3]
        self.assertFalse((set(self.build_keys) | extra.keys()) & env.keys())
        self.assertEqual(env['GIT_TERMINAL_PROMPT'], '0')
        self.assertEqual(env['SSH_ASKPASS_REQUIRE'], 'never')

    def test_full_access_build_limits_override_extras_only_for_engine(self):
        os.environ.update(AI_BRIDGE_ALLOW_FULL_ACCESS='1', AI_BRIDGE_FULL_ACCESS_PASS_ENV='GOMAXPROCS,MAKEFLAGS',
                          GOMAXPROCS='88', AI_BRIDGE_BUILD_JOBS='01024', SSH_AUTH_SOCK='fixture')
        self.assertFalse(set(self.build_keys) & runner.minimal_env(0, 'claude').keys())
        with mock.patch.object(runner, 'STATE', Path(self.cwd) / 'state'), \
                mock.patch.object(runner, 'resolve_binary', return_value=sys.executable), \
                mock.patch.object(runner, '_execute', return_value=(
                    {'ok': True}, {'stdout': '{"result":"ok"}', 'stderr': ''})) as run:
            runner.claude_exec('fixture', self.cwd, 5, write=True, full_access=True,
                               extra_env={'CARGO_BUILD_JOBS': '77'})
        env = run.call_args.args[3]
        self.assertEqual([env[k] for k in self.build_keys], ['1024'] * 4)
        self.assertEqual(env['SSH_AUTH_SOCK'], 'fixture')
        self.assertEqual(env['SSH_ASKPASS_REQUIRE'], 'never')
        self.assertNotIn('AI_BRIDGE_BUILD_JOBS', env)
        self.assertNotIn('MAKEFLAGS', env)
        self.assertEqual(os.environ['GOMAXPROCS'], '88')

    def test_invalid_settings_are_private_and_prevent_launch(self):
        for key, bad, bounds in (('AI_BRIDGE_NICE', '20', '0..19'), ('AI_BRIDGE_BUILD_JOBS', '1025', '1..1024')):
            values = [bad, '', ' 1', '2\n', '-1', '+3', '1_0', '1.0', '４', '١', 'PRIVATE', '9' * 5000]
            if key == 'AI_BRIDGE_BUILD_JOBS':
                values.append('000')
            for index, value in enumerate(values):
                with self.subTest(key=key, index=index), mock.patch.dict(os.environ, {key: value}), \
                        mock.patch.object(runner, '_execute', return_value=({}, {'stdout': '', 'stderr': ''})) as run:
                    with self.assertRaises(runner.BridgeError) as error:
                        runner.run_cli('codex', [], self.cwd, 5)
                    self.assertEqual(str(error.exception), f'{key} must be an ASCII decimal integer in {bounds}')
                    run.assert_not_called()


class RunnerPlatformTests(unittest.TestCase):
    def test_native_runner_stdin_and_progress(self):
        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch.object(runner, 'STATE', Path(tmp).resolve() / 'state'):
            jid = 'c' * 32
            directory = runner.private_dir(runner.STATE / 'progress' / jid)
            path = directory / 'progress.json'
            with mock.patch.dict(os.environ, AI_BRIDGE_PROGRESS_FILE=str(path)):
                self.assertEqual(runner._validated_progress_dir(), directory)
                path.write_bytes(b'{"stage":"testing","progress":75}')
                self.assertEqual(runner.read_progress_file(jid), {'stage': 'testing', 'stage_progress': 75})
            env = {key: os.environ[key] for key in ('SYSTEMROOT', 'WINDIR') if key in os.environ}
            pids = []
            command = [sys.executable, '-I', '-c', 'import sys; sys.stdout.buffer.write(sys.stdin.buffer.read())']
            result, output = runner._execute(command, tmp, 10, env, stdin='fixture\n', on_spawn=pids.append)
            self.assertTrue(result['ok'], result)
            self.assertEqual(output, {'stdout': 'fixture\n', 'stderr': ''})
            self.assertEqual(len(pids), 1)

    def test_empty_stdin_immediate_eof(self):
        command = [sys.executable, '-I', '-c', 'import sys; print(sys.stdin.buffer.read(1) == b"")']
        env = {key: os.environ[key] for key in ('SYSTEMROOT', 'WINDIR') if key in os.environ}
        with tempfile.TemporaryDirectory() as tmp:
            result, output = runner._execute(command, tmp, 10, env)
        self.assertTrue(result['ok'], result)
        self.assertEqual(output['stdout'].strip(), 'True')

    def test_stdin_routing_and_feed(self):
        for text in ('', '你好 🌍\n'):
            stream = mock.MagicMock() if text else None
            proc = mock.Mock(stdin=stream, stdout=io.BytesIO(b'ok'), stderr=io.BytesIO(), returncode=0)
            proc.poll.return_value = 0
            with self.subTest(text=text), mock.patch.object(pc, 'IS_WINDOWS', False), \
                    mock.patch.object(pc, 'spawn_isolated_popen', return_value=(proc, None)) as spawn, \
                    mock.patch.object(runner, 'stop_group'), \
                    mock.patch.object(threading, 'Thread', wraps=threading.Thread) as thread:
                result, output = runner._execute(['tool'], '.', 5, {}, stdin=text)
                self.assertTrue(result['ok'], result)
                self.assertEqual(output['stdout'], 'ok')
                self.assertEqual(spawn.call_args.kwargs['stdin'], subprocess.PIPE if text else subprocess.DEVNULL)
                self.assertEqual(thread.call_count, 3 if text else 2)
                self.assertTrue(proc.stdout.closed and proc.stderr.closed)
                if text:
                    self.assertEqual(stream.method_calls, [mock.call.write(text.encode('utf-8')), mock.call.flush()])
                    stream.__exit__.assert_called_once()

    def test_partial_thread_start_failure_closes_remaining_streams(self):
        for text in ('', 'input'):
            stream = io.BytesIO() if text else None
            proc = mock.Mock(stdin=stream, stdout=io.BytesIO(), stderr=io.BytesIO())
            first = threading.Thread(target=proc.stdout.close)
            first.join = mock.Mock(wraps=first.join)
            second = mock.Mock(ident=None)
            second.start.side_effect = RuntimeError('cannot start thread')
            with self.subTest(text=text), mock.patch.object(pc, 'IS_WINDOWS', False), \
                    mock.patch.object(pc, 'spawn_isolated_popen', return_value=(proc, None)), \
                    mock.patch.object(runner, 'stop_group') as stop, \
                    mock.patch.object(threading, 'Thread', side_effect=[first, second, mock.Mock(ident=None)]):
                with self.assertRaisesRegex(RuntimeError, 'cannot start thread'):
                    runner._execute(['tool'], '.', 5, {}, stdin=text)
                first.join.assert_called_once_with(4)
                second.join.assert_not_called()
                stop.assert_called_once_with(proc)
                self.assertTrue(proc.stdout.closed and proc.stderr.closed)
                if stream is not None:
                    self.assertTrue(stream.closed)

    def test_windows_python_encoding_defaults_and_overrides(self):
        with mock.patch.object(pc, 'IS_WINDOWS', True), mock.patch.object(runner, 'default_path', return_value=''), \
                mock.patch.dict(os.environ, clear=True):
            for value, expected in ((None, '1'), ('0', '0'), ('1', '1'), ('invalid', '1')):
                with self.subTest(value=value):
                    if value is not None:
                        os.environ['PYTHONUTF8'] = value
                    os.environ['PYTHONIOENCODING'] = 'ascii'
                    child = runner.minimal_env(1)
                    self.assertEqual(child['PYTHONIOENCODING'], 'utf-8')
                    self.assertEqual(child['PYTHONUTF8'], expected)
            os.environ.update(PYTHONUTF8='0', AI_BRIDGE_FULL_ACCESS_PASS_ENV='PYTHONIOENCODING,PYTHONUTF8')
            extra = runner.full_access_env_extra()
            self.assertEqual(extra, {'PYTHONIOENCODING': 'ascii', 'PYTHONUTF8': '0'})
            child = runner.minimal_env(1, extra=extra)
            self.assertEqual(child['PYTHONIOENCODING'], 'ascii')
            self.assertEqual(child['PYTHONUTF8'], '0')
            with mock.patch.object(pc, 'IS_WINDOWS', False):
                child = runner.minimal_env(1)
                self.assertNotIn('PYTHONIOENCODING', child)
                self.assertNotIn('PYTHONUTF8', child)

    def test_windows_environment_paths_and_guards(self):
        essential = {name: 'fixture' for name in (
            'SYSTEMROOT', 'WINDIR', 'SYSTEMDRIVE', 'COMSPEC', 'PATHEXT', 'USERPROFILE', 'LOCALAPPDATA',
            'APPDATA', 'TEMP', 'TMP', 'HTTP_PROXY', 'HTTPS_PROXY', 'ALL_PROXY', 'NO_PROXY')}
        env = dict(essential, UNRELATED='no', PATH=r'.;C:bin;\tools;C:\Work\bin;;\\share\tools\bin')
        with mock.patch.object(pc, 'IS_WINDOWS', True), mock.patch.object(os, 'pathsep', ';'), \
                mock.patch.dict(os.environ, env, clear=True):
            child = runner.minimal_env(1, engine='codex')
            self.assertEqual({k: child[k] for k in essential}, essential)
            self.assertNotIn('UNRELATED', child)
            self.assertEqual(child['PATH'], r'C:\Work\bin;\\share\tools\bin')
            self.assertEqual(child['AI_BRIDGE_DEPTH'], '1')
            for bad in ('C:bin', r'\tools', 'relative'):
                with self.assertRaises(runner.BridgeError):
                    runner.cwd_path(bad)
                with mock.patch.dict(os.environ, AI_BRIDGE_CODEX_BIN=bad):
                    with self.assertRaises(runner.BridgeError):
                        runner.resolve_binary('codex')
            with mock.patch.dict(os.environ, PATH='.'), \
                    mock.patch.object(pc, 'default_system_path', return_value=r'C:\Work\bin') as default:
                self.assertEqual(runner.default_path(), r'C:\Work\bin')
                default.assert_called_once_with(runner.HOME)

    def test_required_process_is_literal_and_fail_closed(self):
        with mock.patch.dict(os.environ, AI_BRIDGE_REQUIRED_PROCESS='proxy.agent-1'), \
                mock.patch.object(pc, 'process_name_running', side_effect=[True, False]) as probe:
            runner.check_required_process()
            with self.assertRaisesRegex(runner.BridgeError, 'required background process not running'):
                runner.check_required_process()
            self.assertEqual(probe.call_args_list, [mock.call('proxy.agent-1')] * 2)
            with mock.patch.dict(os.environ, AI_BRIDGE_REQUIRED_PROCESS='-bad'):
                with self.assertRaises(runner.BridgeError):
                    runner.check_required_process()
            self.assertEqual(probe.call_count, 2)

    def test_compact_settings_and_job_name_all_engines(self):
        env = {'AI_BRIDGE_ALLOW_OPENCODE_APP_POLICY': '1', 'AI_BRIDGE_DEEPSEEK_READONLY_PROFILE': 'fixture',
               'AI_BRIDGE_ALLOW_FULL_ACCESS': '1'}
        with tempfile.TemporaryDirectory() as tmp, mock.patch.dict(os.environ, env, clear=True), \
                mock.patch.object(runner, 'STATE', Path(tmp).resolve() / 'state'):
            for engine, write, full in [(e, False, False) for e in runner.ENGINES] + [
                    ('agy', True, False), ('claude', True, False), ('claude', True, True)]:
                with self.subTest(engine=engine, write=write, full=full), \
                        mock.patch.object(runner, 'run_cli', return_value=(
                            {'ok': True}, {'stdout': '{"result":"ok"}', 'stderr': ''})) as run:
                    runner.run_engine(engine, 'prompt', tmp, 5, write=write, full_access=full, job_name='fixture')
                    self.assertEqual(run.call_args.kwargs['job_name'], 'fixture')
                    args = run.call_args.args[1]
                    if engine == 'agy':
                        self.assertEqual(args[args.index('--log-file') + 1], os.devnull)
                        if not pc.IS_WINDOWS:
                            self.assertEqual(args[args.index('--output-format') + 1], 'json')
                            self.assertNotIn('--input-format', args)
                            self.assertEqual(args[-1], '-p=prompt')
                    if engine == 'opencode' and not pc.IS_WINDOWS:
                        self.assertEqual(args[-1], 'prompt')
                    if engine == 'claude':
                        self.assertEqual(run.call_args.kwargs['stdin'], 'prompt')
                    if engine in ('agy', 'claude'):
                        settings = args[args.index('--settings') + 1]
                        if pc.IS_WINDOWS:
                            self.assertEqual(Path(settings).parent, runner.STATE / 'runtime')
                            self.assertFalse(Path(settings).exists())
                        else:
                            self.assertEqual(settings, json.dumps(json.loads(settings), separators=(',', ':')))
                        with mock.patch.object(pc, 'IS_WINDOWS', True):
                            for ext in ('.cmd', '.bat'):
                                command, exe = pc.prepare_windows_command([r'C:\Work\tool' + ext, *args], {})
                                self.assertTrue(exe.endswith('cmd.exe'))
                                self.assertIn(' /d /e:on /v:off /c ', command)

    def test_windows_wrapper_resolution_and_isolation(self):
        for ext in ('.cmd', '.bat'):
            binary = r'C:\Work\bin\codex' + ext
            env = {'PATH': r'C:\Work\bin'}
            with self.subTest(ext=ext), mock.patch.object(pc, 'IS_WINDOWS', True), \
                    mock.patch.object(os, 'pathsep', ';'), mock.patch.dict(os.environ, env, clear=True), \
                    mock.patch.object(os.path, 'isfile', side_effect=lambda path: path == binary), \
                    mock.patch.object(os, 'access', return_value=True):
                self.assertEqual(runner.resolve_binary('codex'), binary)
                with mock.patch.dict(os.environ, AI_BRIDGE_CODEX_BIN=binary[:-4]):
                    self.assertEqual(runner.resolve_binary('codex'), binary)
                proc = mock.Mock(pid=42, returncode=0, stdin=io.BytesIO(), stdout=io.BytesIO(b'ok'), stderr=io.BytesIO())
                proc.poll.return_value = 0
                identity = dict(pid=42, started='win:123')
                callback = mock.Mock()
                with mock.patch.object(subprocess, 'CREATE_NEW_PROCESS_GROUP', 512, create=True), \
                        mock.patch.object(subprocess, 'CREATE_NO_WINDOW', 0x8000000, create=True), \
                        mock.patch.object(subprocess, 'Popen', return_value=proc) as launch, \
                        mock.patch.object(pc, 'create_job_object', return_value=17) as create, \
                        mock.patch.object(pc, 'assign_process_to_job') as assign, \
                        mock.patch.object(pc, '_resume_primary_thread'), \
                        mock.patch.object(pc, 'process_identity', return_value=('alive', identity)), \
                        mock.patch.object(pc, 'settle_process_tree', return_value='dead') as settle, \
                        mock.patch.object(pc, 'close_handle') as close, \
                        mock.patch.object(runner, 'cwd_path', return_value=r'C:\Work'), \
                        mock.patch.object(runner, 'metadata', return_value='log'):
                    result, output = runner.run_cli('codex', ['exec'], r'C:\Work', 5,
                                                    job_name='fixture', on_spawn=callback)
                    self.assertTrue(result['ok'])
                    self.assertEqual(output['stdout'], 'ok')
                    self.assertIn(' /d /e:on /v:off /c ', launch.call_args.args[0])
                    self.assertIn(binary, launch.call_args.args[0])
                    self.assertFalse(launch.call_args.kwargs.get('shell'))
                    self.assertEqual(launch.call_args.kwargs['creationflags'], 0x8000204)
                    create.assert_called_once_with('fixture', kill_on_close=True)
                    assign.assert_called_once_with(17, proc)
                    callback.assert_called_once_with(42, identity)
                    settle.assert_called_once_with(42, job_handle=17, expected_identity=identity, grace_sec=3)
                    close.assert_called_once_with(17)
                    with self.assertRaisesRegex(runner.BridgeError, 'batch wrapper'):
                        runner.run_cli('codex', ['bad&argument'], r'C:\Work', 5)
                    launch.assert_called_once()

    def test_windows_cleanup_on_cancel_timeout_and_interruption(self):
        for reason in ('cancel', 'timeout', 'interrupt', 'unknown', 'before_pipes'):
            proc = mock.Mock(pid=42, returncode=1, stdin=None, stdout=io.BytesIO(), stderr=io.BytesIO())
            proc.poll.return_value = None
            cancel = mock.Mock()
            if reason == 'timeout':
                cancel.is_set.return_value = False
            else:
                cancel.is_set.side_effect = [False, True]
            pids = []
            with self.subTest(reason=reason), mock.patch.object(pc, 'IS_WINDOWS', True), \
                    mock.patch.object(pc, 'spawn_isolated_popen', return_value=(proc, 17)), \
                    mock.patch.object(pc, 'process_identity', return_value=('alive', {'pid': 42})), \
                    mock.patch.object(pc, 'settle_process_tree', return_value='unknown' if reason == 'unknown' else 'dead') as settle, \
                    mock.patch.object(pc, 'terminate_job_object') as terminate, \
                    mock.patch.object(pc, 'close_handle') as close:
                if reason == 'before_pipes':
                    with self.assertRaises(KeyboardInterrupt):
                        runner._execute(['tool'], '.', 5, {}, on_spawn=mock.Mock(side_effect=KeyboardInterrupt))
                    terminate.assert_called_once_with(17)
                    close.assert_called_once_with(17)
                    self.assertTrue(proc.stdout.closed and proc.stderr.closed)
                    continue
                if reason == 'interrupt':
                    proc.poll.side_effect = KeyboardInterrupt
                    with self.assertRaises(KeyboardInterrupt):
                        runner._execute(['tool'], '.', 5, {}, on_spawn=pids.append)
                else:
                    timeout = 1e-9 if reason == 'timeout' else 5
                    result, _ = runner._execute(['tool'], '.', timeout, {}, cancel=cancel, on_spawn=pids.append)
                    self.assertFalse(result['ok'])
                    if reason == 'unknown':
                        self.assertTrue(result['unsettled'])
                        terminate.assert_called_once_with(17)
                    elif reason == 'cancel':
                        self.assertEqual(result['error'], 'request cancelled')
                    else:
                        self.assertTrue(result['timed_out'])
                self.assertEqual(pids, [42])
                self.assertTrue(proc.stdout.closed and proc.stderr.closed)
                settle.assert_called_once()
                close.assert_called_once_with(17)


class DiagnosticTests(unittest.TestCase):
    def setUp(self):
        # R5-1B-P2-02: Isolate module state paths so diagnostic tests never touch real user state.
        temp = tempfile.TemporaryDirectory(prefix='ai-bridge-diag-')
        self.addCleanup(temp.cleanup)
        state = Path(temp.name).resolve() / 'state'
        if pc.IS_WINDOWS and 'server' not in sys.modules:
            loaded = mock.patch.dict(sys.modules, server=server)
            loaded.start()
            self.addCleanup(loaded.stop)
        for patch in (mock.patch.dict(os.environ, {'AI_BRIDGE_DEPTH': '0'}),
                      mock.patch.object(runner, 'STATE', state),
                      mock.patch.object(worktree, 'STATE', state)):
            patch.start()
            self.addCleanup(patch.stop)

    def test_depth_isolated_and_recursive_execution_refused(self):
        self.assertEqual(runner.depth(), 0)
        with mock.patch.dict(os.environ, {'AI_BRIDGE_DEPTH': '1'}), self.assertRaises(runner.BridgeError):
            runner.depth()

    def test_contract_only_echoes_without_prompt_preserve_following_diagnostics(self):
        for contract in (server.CONTRACT, server.LAND_CONTRACT, server.VERIFY_CONTRACT):
            for engine in ('codex', 'claude'):
                for diagnostic, kind in (('backend failed', 'cli-error'), ('401 unauthorized', 'auth')):
                    with self.subTest(contract=contract[:28], engine=engine, diagnostic=diagnostic):
                        output = {'stderr': 'user: ' + contract + ' ' + diagnostic}
                        self.assertEqual(runner._failure_kind(engine, {}, output), kind)

    def test_truncated_contract_does_not_consume_next_line(self):
        prefix = server.CONTRACT.split('close test sockets')[0]
        for diagnostic, kind in (('backend fault', 'cli-error'), ('failed to connect', 'network')):
            with self.subTest(diagnostic=diagnostic):
                output = {'stdout': prefix + '\n' + diagnostic}
                self.assertEqual(runner._failure_kind('codex', {}, output), kind)

    def test_wrapped_contract_echo_does_not_imply_network_failure(self):
        output = {'stderr': textwrap.fill(server.CONTRACT, width=80) + '\nbackend failed'}
        self.assertEqual(runner._failure_kind('codex', {}, output), 'cli-error')

    def test_stripped_and_line_normalized_prompt_echoes(self):
        prompt = '  Discuss timeout  \r\nand invalid credentials.  '
        output = {'stderr': prompt, 'stdout': 'Discuss timeout\nand invalid credentials.\nfailed to connect'}
        self.assertEqual(runner._failure_kind('codex', {}, output, prompt=prompt), 'network')

    def test_short_prompt_preserves_words_in_real_diagnostic(self):
        output = {'stderr': 'q\nerror sending request'}
        self.assertEqual(runner._failure_kind('codex', {}, output, prompt='q'), 'network')

    def test_individual_model_diagnostics_precede_auth(self):
        hard_diagnostics = (
            'not in the list of supported models', 'model foo is currently not supported',
            "model 'foo' is not currently supported",
            '模型 p4-unknown-model 不在 Codex 支持列表中。', '模型不支持', '模型不存在',
            '模型暂时不可用', '模型 foo 未找到', '不支持的模型',
            '当前渠道不支持模型 foo', '该模型不受支持',
        )
        for diagnostic in hard_diagnostics:
            with self.subTest(diagnostic=diagnostic):
                output = {'stderr': '403 unauthorized', 'stdout': diagnostic}
                self.assertEqual(runner._failure_kind('codex', {}, output), 'model-unavailable')
        # Soft metadata warnings classify as model-unavailable on their own, but yield to explicit auth/network errors.
        for warn in ("Model metadata for 'p4-unknown-model' not found.",
                     'model metadata for "vendor/a-1.0:beta#high" not found'):
            with self.subTest(warn=warn):
                self.assertEqual(runner._failure_kind('codex', {}, {'stderr': warn}), 'model-unavailable')
                self.assertEqual(runner._failure_kind('codex', {}, {'stderr': warn + '\nHTTP 401 Unauthorized'}), 'auth')

    def test_unrelated_not_supported_and_negated_credential_phrases(self):
        for diag, expected in (
            ('model foo: authentication scheme not supported (HTTP 403)', 'auth'),
            ('model foo: TLS version not supported', 'network'),
            ('model foo: 429 rate limit exceeded; retries not supported', 'cli-error'),
            ('该模型不支持该认证方式 (HTTP 403)', 'auth'),
            ('模型 foo 不支持 TLS 1.3', 'network'),
            ("Model metadata for 'tls-model' not found.", 'model-unavailable'),
            ('credentials are missing', 'auth'),
            ('credentials have expired', 'auth'),
            ('No valid credentials found', 'auth'),
            ('No credential errors. Connection failed', 'network'),
            ('No credentials required. Connection failed', 'network'),
            ('backend fault id=14017', 'cli-error'),
            ('backend fault after 401ms', 'cli-error'),
        ):
            with self.subTest(diag=diag):
                self.assertEqual(runner._failure_kind('codex', {}, {'stderr': diag}), expected)
        # Structured numeric status, error.type, and failed status envelope diagnostics.
        for payload, expected in (
            ({'error': {'code': 401}}, 'auth'),
            ({'error': {'status': 403}}, 'auth'),
            ({'error': {'type': 'model_not_found'}}, 'model-unavailable'),
            ({'status': 'FAILED', 'result': '模型不可用'}, 'model-unavailable'),
        ):
            with self.subTest(payload=payload):
                self.assertEqual(runner._failure_kind('codex', {}, {'stdout': json.dumps(payload)}), expected)
        # Linear-time classification on large 800-word prompt must finish well under 0.1s.
        import time
        big_prompt = ' '.join(f'word{i}' for i in range(800))
        t0 = time.monotonic()
        kind = runner._failure_kind('codex', {}, {'stderr': 'HTTP 401 Unauthorized'}, prompt=big_prompt)
        elapsed = time.monotonic() - t0
        self.assertEqual(kind, 'auth')
        self.assertLess(elapsed, 0.2, f'Classification too slow on 800-word prompt: {elapsed:.3f}s')

    def test_mentions_of_credentials_are_not_errors(self):
        for text in ('Never read credentials', 'Keep secrets or credentials private', 'credentials'):
            with self.subTest(text=text):
                self.assertEqual(runner._failure_kind('codex', {}, {'stderr': text}), 'cli-error')

    def test_auth_failures_including_logged_model(self):
        diagnostics = ('401 unauthorized', 'not logged in', 'model=foo: 401 unauthorized',
                       '401 unauthorized: API key not found (model=gpt-6.1-sol)',
                       'model=gpt-6.1-sol: 401 unauthorized: API key not found',
                       'invalid credentials', 'missing credentials', 'no credentials', 'expired credentials',
                       'credentials expired', 'credentials invalid', 'bad credentials',
                       'failed to load credentials', 'unable to locate credentials',
                       'could not load credentials', 'credentials not found', 'credential error',
                       'credential invalid')
        for diagnostic in diagnostics:
            with self.subTest(diagnostic=diagnostic):
                self.assertEqual(runner._failure_kind('codex', {}, {'stderr': diagnostic}), 'auth')

    def test_engine_specific_failures_survive_contract_echo(self):
        for engine, diagnostic, expected in (
                ('codex', 'error sending request', 'network'), ('codex', 'failed to connect', 'network'),
                ('claude', 'bwrap not found', 'sandbox-unavailable'),
                ('opencode', 'unknown flag --custom', 'flag-conflict'),
                ('opencode', 'variant high unavailable', 'variant-unavailable'),
                ('codex', 'operation timed out', 'timeout')):
            with self.subTest(engine=engine, diagnostic=diagnostic):
                output = {'stderr': server.CONTRACT + '\n' + diagnostic}
                self.assertEqual(runner._failure_kind(engine, {}, output), expected)
        self.assertEqual(runner._failure_kind('codex', {'timed_out': True}, {}), 'timeout')

    def test_r3_kmp_linear_scaling_typed_codes_unicode_ndjson_oversized_and_envelopes(self):
        import time
        # P1-1: Repeated-prefix structured error must stay strictly linear O(N).
        for n in (800, 3200):
            prompt = server.CONTRACT + '\n' + 'x ' * n + 'z'
            stdout = json.dumps({'error': 'x ' * n + 'y'})
            t0 = time.monotonic()
            self.assertEqual(runner._failure_kind('codex', {}, {'stdout': stdout}, prompt=prompt), 'cli-error')
            self.assertLess(time.monotonic() - t0, 0.2)
        # P1-2: Prompt tokenization executes once across 300 NDJSON records.
        calls = [0]
        orig_tok = runner._prompt_token_sequences
        def count_tok(*a, **kw):
            calls[0] += 1
            return orig_tok(*a, **kw)
        with mock.patch.object(runner, '_prompt_token_sequences', side_effect=count_tok):
            nd = '\n'.join(json.dumps({'message': 'ok'}) for _ in range(300))
            runner._failure_kind('codex', {}, {'stdout': nd, 'stderr': nd}, prompt='x ' * 800)
        self.assertEqual(calls[0], 1)
        # P1-3: Progress mode discards embedded JSON inside echoed multiline prompt.
        json_prompt = server.CONTRACT + '\nCheck fixture:\n{"error":"401 Unauthorized"}\nEnd.'
        for tail_err, expected in (('backend fault', 'cli-error'), ('failed to connect', 'network')):
            obs = runner._SandboxObserver(lambda _: None)
            obs((json_prompt + '\n' + tail_err + '\n').encode())
            obs.finish_line()
            self.assertEqual(runner._failure_kind('codex', {}, {'stdout': '', 'stderr': ''},
                                                  prompt=json_prompt, observer=obs), expected)
        # P1-4: Genuine structured auth preserved in progress, NDJSON, and prompt='http 401' cases.
        p2 = 'No valid credentials found\nSecond instruction line.'
        obs = runner._SandboxObserver(lambda _: None)
        obs((json.dumps({'type': 'turn.failed', 'message': 'No valid credentials found'}) + '\n').encode())
        obs.finish_line()
        self.assertEqual(runner._failure_kind('codex', {}, {'stdout': '', 'stderr': ''}, prompt=p2, observer=obs), 'auth')
        self.assertEqual(runner._failure_kind('codex', {}, {
            'stdout': json.dumps({'type': 'error', 'message': 'backend: No valid credentials found today'}) + '\n'},
            prompt=p2), 'auth')
        self.assertEqual(runner._failure_kind('codex', {}, {
            'stdout': json.dumps({'error': {'status_code': 401}})}, prompt='http 401'), 'auth')
        # P1-5: Exit-zero failed envelopes discard partial output across all engines + Codex progress mode.
        with tempfile.TemporaryDirectory() as td:
            payload = json.dumps({'type': 'result', 'status': 'FAILED', 'result': 'PRIVATE_PARTIAL 401'})
            for eng in ('claude', 'opencode', 'agy', 'deepseek'):
                env = {'AI_BRIDGE_ALLOW_OPENCODE_APP_POLICY': '1', 'AI_BRIDGE_DEEPSEEK_READONLY_PROFILE': 'fx'}
                with mock.patch.dict(os.environ, env), \
                     mock.patch.object(runner, 'run_cli', return_value=({'ok': True, 'exit_code': 0},
                                                                        {'stdout': payload, 'stderr': ''})):
                    res = runner.run_engine(eng, 'q', td, 10)
                    self.assertFalse(res['ok'], eng)
                    self.assertEqual(res['answer'], '', eng)
            def fake_exec(argv, *a, **kw):
                Path(argv[argv.index('-o') + 1]).write_text('PRIVATE_PARTIAL')
                kw['progress']((json.dumps({'type': 'turn.failed', 'error': {'code': 401}}) + '\n').encode())
                return {'ok': True, 'exit_code': 0}, {'stdout': '', 'stderr': ''}
            with mock.patch.object(runner, 'resolve_binary', return_value=sys.executable), \
                 mock.patch.object(runner, '_execute', side_effect=fake_exec):
                res = runner.codex_exec('q', td, 10, progress=lambda _: None)
                self.assertFalse(res['ok'])
                self.assertEqual(res['answer'], '')
                self.assertEqual(res['error_kind'], 'auth')
        # P1-6: Bare numeric HTTP keys + field-order independence under 8 KiB messages.
        for key in ('code', 'status', 'status_code', 'http_status'):
            obs = runner._SandboxObserver(lambda _: None)
            obs((json.dumps({key: 403}) + '\n').encode())
            obs.finish_line()
            self.assertEqual(runner._failure_kind('codex', {}, {'stdout': '', 'stderr': ''}, observer=obs), 'auth')
        for ev in ({'type': 'turn.failed', 'code': 401, 'message': 'm' * 8192},
                   {'type': 'turn.failed', 'message': 'm' * 8192, 'code': 401}):
            obs = runner._SandboxObserver(lambda _: None)
            obs((json.dumps(ev) + '\n').encode())
            obs.finish_line()
            self.assertEqual(runner._failure_kind('codex', {}, {'stdout': '', 'stderr': ''}, observer=obs), 'auth')
        # P1-7: Chinese model-unavailable across newlines and JSON key order.
        for inp, exp in (
            ({'stderr': '模型不可用\nHTTP 403'}, 'model-unavailable'),
            ({'stderr': '模型不可用\ntrace'}, 'model-unavailable'),
            ({'stdout': '{"status":"FAILED","result":"模型不可用"}'}, 'model-unavailable'),
            ({'stdout': '{"result":"模型不可用","status":"FAILED"}'}, 'model-unavailable'),
        ):
            self.assertEqual(runner._failure_kind('codex', {}, inp), exp)
        # P1-8: Unicode U+2028/U+2029/U+0085 preserved inside JSON strings.
        for sep in ('\u2028', '\u2029', '\u0085'):
            raw = json.dumps({'type': 'text', 'text': f'a{sep}b'}, ensure_ascii=False)
            txt, err = runner._parse_opencode_output(raw)
            self.assertIsNone(err)
            self.assertEqual(txt, f'a{sep}b')
            nd = (json.dumps({'prompt': f'x{sep}401 Unauthorized', 'error': 'backend fault'}, ensure_ascii=False)
                  + '\n' + json.dumps({'type': 'ping'}))
            self.assertEqual(runner._failure_kind('codex', {}, {'stdout': nd}), 'cli-error')
        # P1-9: Oversized (>64 KiB) nested / reordered / untyped sandbox_policy downgrade caught; item text safe.
        pad = 'x' * 70000
        for ev in (
            {'padding': pad, 'sandbox_policy': {'type': 'danger-full-access'}, 'type': 'session.configured'},
            {'sandbox_policy': {'type': 'danger-full-access'}, 'padding': pad},
            {'type': 'session.configured', 'config': {'sandbox_policy': {'mode': 'danger-full-access'}}, 'padding': pad},
        ):
            obs = runner._SandboxObserver(lambda _: None)
            raw = (json.dumps(ev) + '\n').encode()
            for off in range(0, len(raw), 1009):
                obs(raw[off:off + 1009])
            obs.finish_line()
            self.assertTrue(obs.detected)
        safe_ev = {'type': 'item.completed', 'item': {'type': 'agent_message',
                                                      'text': pad + ' "sandbox_policy": "danger-full-access"'}}
        obs = runner._SandboxObserver(lambda _: None)
        obs((json.dumps(safe_ev) + '\n').encode())
        obs.finish_line()
        self.assertFalse(obs.detected)
        # P1-10: Benign negations, decimal duration, quoted echo, wrapped truncated contract.
        self.assertEqual(runner._failure_kind('codex', {}, {'stderr': 'No credentials are required. Connection failed'}), 'network')
        self.assertEqual(runner._failure_kind('codex', {}, {'stderr': 'backend fault after 401.2ms'}), 'cli-error')
        self.assertEqual(runner._failure_kind('codex', {}, {'stderr': 'prompt: "Explain invalid credentials."\nbackend failure'},
                                              prompt='Explain invalid credentials.'), 'cli-error')
        self.assertEqual(runner._failure_kind('codex', {}, {'stderr': textwrap.fill(server.CONTRACT[:180], width=60) + '\nbackend failure'}),
                         'cli-error')
        # P2-1: UTF-8 encoded-byte budgets strictly respected on CJK inputs.
        obs = runner._SandboxObserver(lambda _: None)
        obs((json.dumps({'type': 'turn.failed', 'message': '中' * 8192}) + '\n').encode())
        obs(('中' * 8192 + '\n').encode())
        obs.finish_line()
        self.assertLessEqual(len(obs.diagnostic_text().encode('utf-8')),
                             obs.STRUCT_DIAG_LIMIT + obs.PLAIN_DIAG_LIMIT + 1)

    def test_r4_oversized_terminal_envelopes_turn_scoping_echoes_and_normalization(self):
        # R4-1B-P1-01: Oversized terminal failures (65536+LF, 65537) suppress partial answers and classify auth.
        with tempfile.TemporaryDirectory() as td:
            for pad_size, add_lf in ((65535, True), (65536, False), (65536, True), (65537, False)):
                prefix = '{"type":"turn.failed","message":"HTTP 401 Unauthorized","pad":"'
                suffix = '"}'
                line = (prefix + 'x' * max(1, pad_size - len(prefix) - len(suffix)) + suffix + ('\n' if add_lf else '')).encode()
                def fake_exec(argv, *a, **kw):
                    Path(argv[argv.index('-o') + 1]).write_text('PARTIAL_SECRET')
                    kw['progress'](line)
                    return {'ok': True, 'exit_code': 0}, {'stdout': '', 'stderr': ''}
                with mock.patch.object(runner, 'resolve_binary', return_value=sys.executable), \
                     mock.patch.object(runner, '_execute', side_effect=fake_exec):
                    res = runner.codex_exec('q', td, 10, progress=lambda _: None)
                    self.assertFalse(res['ok'], (pad_size, add_lf))
                    self.assertEqual(res['answer'], '')
                    self.assertEqual(res['error_kind'], 'auth')
        # R4-1B-P1-02 & P2-01: Explicit HTTP failure results & untyped FAILED rejected with explicit error_kind across all 5 engines.
        with tempfile.TemporaryDirectory() as td:
            env = {'AI_BRIDGE_ALLOW_OPENCODE_APP_POLICY': '1', 'AI_BRIDGE_DEEPSEEK_READONLY_PROFILE': 'fx'}
            for payload_dict in (
                {'type': 'result', 'status_code': 401, 'result': 'PARTIAL'},
                {'type': 'result', 'http_status': 403, 'result': 'PARTIAL'},
                {'status': 'FAILED', 'result': 'PARTIAL', 'status_code': 401},
            ):
                payload = json.dumps(payload_dict)
                for eng in ('claude', 'opencode', 'agy', 'deepseek'):
                    with mock.patch.dict(os.environ, env), \
                         mock.patch.object(runner, 'run_cli', return_value=({'ok': True, 'exit_code': 0}, {'stdout': payload, 'stderr': ''})):
                        res = runner.run_engine(eng, 'q', td, 10)
                        self.assertFalse(res['ok'], (eng, payload_dict))
                        self.assertEqual(res['answer'], '', eng)
                        self.assertEqual(res['error_kind'], 'auth', eng)
                def fake_codex(argv, *a, **kw):
                    Path(argv[argv.index('-o') + 1]).write_text('PARTIAL')
                    kw['progress']((payload + '\n').encode())
                    return {'ok': True, 'exit_code': 0}, {'stdout': '', 'stderr': ''}
                with mock.patch.object(runner, 'resolve_binary', return_value=sys.executable), \
                     mock.patch.object(runner, '_execute', side_effect=fake_codex):
                    res = runner.codex_exec('q', td, 10, progress=lambda _: None)
                    self.assertFalse(res['ok'])
                    self.assertEqual(res['answer'], '')
                    self.assertEqual(res['error_kind'], 'auth')
        # R4-1B-P1-03: Echoed JSON never flips terminal state in either direction.
        p_fail = server.CONTRACT + '\nExample failure:\n{"type":"turn.failed","message":"HTTP 401"}\nEnd.'
        obs = runner._SandboxObserver(lambda _: None)
        obs((p_fail + '\n').encode())
        obs.finish_line()
        self.assertFalse(obs.is_terminal_failed(prompt=p_fail))
        p_done = server.CONTRACT + '\nExample completion:\n{"type":"turn.completed"}\nEnd.'
        obs2 = runner._SandboxObserver(lambda _: None)
        obs2((json.dumps({'type': 'turn.failed', 'status_code': 401}) + '\n' + p_done + '\n').encode())
        obs2.finish_line()
        self.assertTrue(obs2.is_terminal_failed(prompt=p_done))
        # R4-1B-P1-04: Diagnostics from earlier completed turns are retired.
        obs3 = runner._SandboxObserver(lambda _: None)
        obs3((json.dumps({'type': 'error', 'message': 'operation timed out'}) + '\n'
              + json.dumps({'type': 'turn.completed'}) + '\n'
              + json.dumps({'type': 'turn.failed', 'status_code': 401}) + '\n').encode())
        obs3.finish_line()
        self.assertEqual(runner._failure_kind('codex', {}, {'stdout': '', 'stderr': ''}, observer=obs3), 'auth')
        obs4 = runner._SandboxObserver(lambda _: None)
        obs4((json.dumps({'type': 'error', 'status_code': 401}) + '\n'
              + json.dumps({'type': 'turn.completed'}) + '\n'
              + json.dumps({'type': 'turn.failed', 'message': 'failed to connect'}) + '\n').encode())
        obs4.finish_line()
        self.assertEqual(runner._failure_kind('codex', {}, {'stdout': '', 'stderr': ''}, observer=obs4), 'network')
        # R4-1B-P1-05: Progress echo suppression survives >16 KiB preceding agent_message.
        json_prompt = server.CONTRACT + '\nCheck fixture:\n{"error":"401 Unauthorized"}\nEnd.'
        obs5 = runner._SandboxObserver(lambda _: None)
        obs5((json.dumps({'type': 'item.completed', 'item': {'type': 'agent_message', 'text': 'A' * 20000}}) + '\n'
              + json_prompt + '\n' + json.dumps({'type': 'turn.failed', 'message': 'failed to connect'}) + '\n').encode())
        obs5.finish_line()
        self.assertEqual(runner._failure_kind('codex', {}, {'stdout': '', 'stderr': ''},
                                              prompt=json_prompt, observer=obs5), 'network')
        # R4-1B-P1-06: Structural event type strings do not evict 8192-byte diagnostic prose.
        msg_8192 = '401 Unauthorized ' + ('z' * (8192 - len('401 Unauthorized ')))
        for ev in ({'type': 'turn.failed', 'message': msg_8192}, {'message': msg_8192, 'type': 'turn.failed'}):
            obs6 = runner._SandboxObserver(lambda _: None)
            obs6((json.dumps(ev) + '\n').encode())
            obs6.finish_line()
            self.assertEqual(runner._failure_kind('codex', {}, {'stdout': '', 'stderr': ''}, observer=obs6), 'auth')
        # R4-1B-P1-07: Escaped lone surrogate does not crash observer and preserves classification.
        obs7 = runner._SandboxObserver(lambda _: None)
        obs7(b'{"type":"turn.failed","message":"HTTP 401 \\ud800"}\n')
        obs7.finish_line()
        self.assertTrue(obs7.is_terminal_failed())
        self.assertEqual(runner._failure_kind('codex', {}, {'stdout': '', 'stderr': ''}, observer=obs7), 'auth')
        # R4-1B-P1-08 & 09: Oversized chunk-boundary invariance & nested type isolation.
        safe_cfg = (json.dumps({'type': 'config', 'padding': 'x' * 70000, 'sandbox': 'read-only'}) + '\n').encode()
        idx_colon = safe_cfg.index(b'"sandbox":') + len(b'"sandbox":')
        obs8 = runner._SandboxObserver(lambda _: None)
        obs8(safe_cfg[:idx_colon])
        obs8(safe_cfg[idx_colon:])
        obs8.finish_line()
        self.assertFalse(obs8.detected)
        item_nested = (json.dumps({'type': 'item.completed', 'item': {
            'type': 'agent_message', 'config': {'sandbox_policy': {'mode': 'read-only'}}, 'text': 'x' * 70000}}) + '\n').encode()
        obs9 = runner._SandboxObserver(lambda _: None)
        obs9(item_nested)
        obs9.finish_line()
        self.assertFalse(obs9.detected)
        untyped_nested = (json.dumps({'sandbox_policy': {'type': 'danger-full-access'},
                                      'nested': {'type': 'agent_message'}, 'padding': 'x' * 70000}) + '\n').encode()
        obs10 = runner._SandboxObserver(lambda _: None)
        obs10(untyped_nested)
        obs10.finish_line()
        self.assertTrue(obs10.detected)
        # R4-1B-P1-10 & P2-01: Precomputed normalized prompt tokens (linear ops, single tokenization).
        prompt_punct = 'a b ' + 'c' + ('.' * 2000)
        seqs = runner._prompt_token_sequences(prompt_punct)
        self.assertEqual(seqs[0][1][-1], 'c')
        stdout_nd = json.dumps({'type': 'ping'}) + '\n' + json.dumps({'type': 'error', 'message': 'a b c ' * 1000})
        self.assertEqual(runner._failure_kind('codex', {}, {'stdout': stdout_nd}, prompt=prompt_punct), 'cli-error')
        # R4-1B-P1-11 & P2-01: Genuine multi-record NDJSON + short prompt matching inside error prose preserved.
        for p_short, msg, exp in (
            ('invalid credentials', 'backend rejected request: invalid credentials today', 'auth'),
            ('HTTP 401', 'upstream returned HTTP 401 for token', 'auth'),
            ('model not found', 'gateway error: model not found in region', 'model-unavailable'),
        ):
            nd_multi = json.dumps({'type': 'thread.started'}) + '\n' + json.dumps({'type': 'turn.failed', 'message': msg})
            self.assertEqual(runner._failure_kind('codex', {}, {'stdout': nd_multi}, prompt=p_short), exp)
            obs11 = runner._SandboxObserver(lambda _: None)
            obs11((nd_multi + '\n').encode())
            obs11.finish_line()
            self.assertEqual(runner._failure_kind('codex', {}, {'stdout': '', 'stderr': ''},
                                                  prompt=p_short, observer=obs11), exp)
        # R4-1B-P1-12: Width-82 hyphen-wrapped contract, width-90 with full prompt, short quoted echoes.
        for w in (60, 82, 90):
            wrapped = textwrap.fill(server.CONTRACT[:180], width=w) + '\nbackend failure'
            self.assertEqual(runner._failure_kind('codex', {}, {'stderr': wrapped}), 'cli-error')
            self.assertEqual(runner._failure_kind('codex', {}, {'stderr': wrapped},
                                                  prompt=server.CONTRACT + '\nFix bug.'), 'cli-error')
        self.assertEqual(runner._failure_kind('codex', {}, {'stderr': 'prompt: "401"\nbackend fault'}, prompt='401'), 'cli-error')
        self.assertEqual(runner._failure_kind('codex', {}, {'stderr': 'prompt: "timeout"\nbackend fault'}, prompt='timeout'), 'cli-error')
        # R4-1B-P1-13: Trailing period on HTTP 401/403 stays auth; decimal 401.2ms stays cli-error; negated auth excluded.
        self.assertEqual(runner._failure_kind('codex', {}, {'stderr': 'HTTP 401.'}), 'auth')
        self.assertEqual(runner._failure_kind('codex', {}, {'stderr': 'server replied HTTP 403.'}), 'auth')
        self.assertEqual(runner._failure_kind('codex', {}, {'stderr': 'backend fault after 401.2ms'}), 'cli-error')
        self.assertEqual(runner._failure_kind('codex', {}, {'stderr': 'authentication is not required. Connection failed'}), 'network')
        # R4-1B-P1-14: Chinese model-unavailable with trailing horizontal whitespace.
        for inp in ('模型不可用 \nHTTP 403', '模型不可用 \r\ntrace', '模型不可用 '):
            self.assertEqual(runner._failure_kind('codex', {}, {'stderr': inp}), 'model-unavailable')

    def test_r5_streaming_completeness_echo_ring_cr_utf8_turn_cutoff_and_bounds(self):
        # R5-1B-P1-01: Truncated or trailing-garbage oversized turn.completed never retires failure state.
        for line in ('{"type":"turn.completed","pad":"' + 'x' * 70000,
                     '{"type":"turn.completed","pad":"' + 'x' * 70000 + '"} trailing'):
            obs = runner._SandboxObserver(lambda _b: None)
            obs((line + '\n').encode('utf-8'))
            self.assertEqual(obs._terminal_transitions, [])
        # R5-1B-P1-02: >16 KiB prompts and item.* echoes never flip terminal failure state.
        big_prompt = 'line0\n' + ('x' * 17000) + '\n{"type":"turn.failed","error":{"message":"401 unauthorized"}}\ntail\n'
        pseqs = runner._prompt_token_sequences(big_prompt)
        obs = runner._SandboxObserver(lambda _b: None, prompt_seqs=pseqs)
        obs(b'{"type":"turn.completed"}\n')
        obs((big_prompt + '\n').encode('utf-8'))
        obs(b'{"type":"item.completed","text":"done"}\n')
        self.assertFalse(obs.is_terminal_failed(big_prompt, prompt_seqs=pseqs))
        # R5-1B-P1-03: CR-separated downgrade banner detected in normal, oversized, and buffered paths.
        obs_cr = runner._SandboxObserver(lambda _b: None)
        obs_cr(b'spinner...\rsandbox: danger-full-access\n')
        self.assertTrue(obs_cr.detected)
        obs_cr_big = runner._SandboxObserver(lambda _b: None)
        obs_cr_big((b'a' * 70000) + b'\rsandbox: danger-full-access\n')
        self.assertTrue(obs_cr_big.detected)
        res_cr = {'ok': True}
        runner._check_codex_sandbox(res_cr, {'stdout': 'wait\rsandbox: danger-full-access\n', 'stderr': ''}, 'answer')
        self.assertFalse(res_cr['ok'])
        # R5-1B-P1-04: Non-contiguous danger- ... full-access never triggers false downgrade.
        obs_nc = runner._SandboxObserver(lambda _b: None)
        obs_nc(('{"type":"config","sandbox":"danger-' + ('a' * 70000) + 'full-access"}\n').encode('utf-8'))
        self.assertFalse(obs_nc.detected)
        obs_c = runner._SandboxObserver(lambda _b: None)
        obs_c(('{"type":"config","sandbox":"' + ('a' * 70000) + 'danger-full-access"}\n').encode('utf-8'))
        self.assertTrue(obs_c.detected)
        # R5-1B-P1-05 & P1-06: Large (70 KiB) error:{} / is_error:1 / item.* / prompt skip / late error message.
        obs_ok = runner._SandboxObserver(lambda _b: None)
        obs_ok(('{"type":"result","error":{},"is_error":{},"padding":"' + ('x' * 70000) + '"}\n').encode('utf-8'))
        self.assertFalse(obs_ok.detected)
        self.assertFalse(obs_ok.is_terminal_failed())
        obs_item = runner._SandboxObserver(lambda _b: None)
        obs_item(('{"type":"item.completed","error":{"status":401,"message":"unauthorized"},"padding":"' + ('x' * 70000) + '"}\n').encode('utf-8'))
        self.assertFalse(obs_item.detected)
        self.assertFalse(obs_item.is_terminal_failed())
        self.assertEqual(obs_item.extract_diagnostics(), ([], []))
        obs_err = runner._SandboxObserver(lambda _b: None)
        obs_err(('{"type":"result","is_error":1,"prompt":{"message":"401 unauthorized","status":401},'
                 '"error":{"message":"timed out"},"padding":"' + ('x' * 70000) + '"}\n').encode('utf-8'))
        self.assertTrue(obs_err.is_terminal_failed())
        self.assertEqual(runner._failure_kind('codex', {'ok': False}, {'stdout': '', 'stderr': ''}, observer=obs_err), 'timeout')
        obs_late = runner._SandboxObserver(lambda _b: None)
        late_json = json.dumps({
            'type': 'result', 'is_error': True, 'padding': 'model ' * 12000,
            'error': {'type': 'authentication_error', 'message': ('z' * 500) + ' HTTP 401 unauthorized'},
        }) + '\n'
        obs_late(late_json.encode('utf-8'))
        self.assertEqual(runner._failure_kind('codex', {'ok': False}, {'stdout': '', 'stderr': ''}, observer=obs_late), 'auth')
        # R5-1B-P1-07: Incremental UTF-8 decoder preserves multibyte Chinese across 64 KiB boundary.
        obs_u8 = runner._SandboxObserver(lambda _b: None)
        prefix = '{"type":"error","message":"' + ('a' * (65536 - 27 - 1))
        obs_u8(prefix.encode('utf-8') + '不支持的模型'.encode('utf-8') + b'"}\n')
        self.assertEqual(runner._failure_kind('codex', {'ok': False}, {'stdout': '', 'stderr': ''}, observer=obs_u8), 'model-unavailable')
        # R5-1B-P1-08: Retired completed-turn diagnostics never resurrect in observer or buffered stream.
        obs_ret = runner._SandboxObserver(lambda _b: None)
        obs_ret(b'{"type":"error","message":"HTTP 401 unauthorized"}\n{"type":"turn.completed"}\n')
        self.assertEqual(obs_ret.extract_diagnostics(), ([], []))
        self.assertEqual(runner._failure_kind('codex', {'ok': False}, {
            'stdout': '{"type":"error","message":"HTTP 401 unauthorized"}\n{"type":"turn.completed"}\n',
            'stderr': '',
        }), 'cli-error')
        # R5-1B-P1-09: Structural status="FAILED" does not enter diagnostic budget.
        t_out, h_out = [], []
        runner._collect_json_diagnostics_typed({'type': 'result', 'status': 'FAILED', 'message': 'real detail'}, t_out, h_out)
        self.assertEqual(t_out, ['real detail'])
        # R5-1B-P1-10: Labelled quoted echo in explicit error field never erases genuine short error.
        cleaned = runner._strip_prompt_echo_spans(
            'prompt: "invalid credentials"; upstream says invalid credentials',
            'invalid credentials', explicit_error_field=True)
        self.assertIn('invalid credentials', cleaned)
        # R5-1B-P1-11: Width-90 wrapped truncated contract and complete contract + single-token prompt echoes.
        p1 = server.CONTRACT + '\n\nFix bug.'
        out1 = textwrap.fill(server.CONTRACT[:180], width=90) + '\nbackend failure\n'
        obs_w90 = runner._SandboxObserver(lambda _b: None, prompt_seqs=runner._prompt_token_sequences(p1))
        obs_w90(out1.encode('utf-8'))
        self.assertEqual(runner._failure_kind('codex', {'ok': False}, {'stdout': '', 'stderr': ''}, prompt=p1, observer=obs_w90), 'cli-error')
        self.assertEqual(runner._failure_kind('codex', {'ok': False}, {'stdout': '', 'stderr': out1}, prompt=p1), 'cli-error')
        for tok in ('401', 'timeout'):
            p2 = server.CONTRACT + '\n\n' + tok
            out2 = server.CONTRACT + '\n\n' + tok + '\nbackend failure\n'
            obs_t = runner._SandboxObserver(lambda _b: None, prompt_seqs=runner._prompt_token_sequences(p2))
            obs_t(out2.encode('utf-8'))
            self.assertEqual(runner._failure_kind('codex', {'ok': False}, {'stdout': '', 'stderr': ''}, prompt=p2, observer=obs_t), 'cli-error')
            self.assertEqual(runner._failure_kind('codex', {'ok': False}, {'stdout': '', 'stderr': out2}, prompt=p2), 'cli-error')
        # R5-1B-P1-12: O(1) exact_tok_set lookup (zero prompt re-hashing) + single tokenization in codex_exec.
        class _CountingToken(str):
            hashes = 0
            def __hash__(self):
                _CountingToken.hashes += 1
                return super().__hash__()
        for n in (128, 256, 512):
            toks = tuple(_CountingToken(f'tok{i}') for i in range(n))
            meta = runner._PromptMeta([(toks, toks, [0] * n)], exact_tok_set=frozenset([toks]), adj_line_pairs=frozenset())
            _CountingToken.hashes = 0
            for i in range(n):
                runner._strip_labelled_quoted_echoes(f'prompt: "other{i}" failed', meta)
            self.assertEqual(_CountingToken.hashes, 0)
        tok_calls = [0]
        orig_pts = runner._prompt_token_sequences
        def count_pts(*a, **kw):
            tok_calls[0] += 1
            return orig_pts(*a, **kw)
        seen_args = []
        def fake_prog_cli(engine, args, cwd, timeout, *rest, **kw):
            seen_args.append((cwd, list(args), timeout))
            if kw.get('progress'):
                kw['progress'](b'{"type":"turn.failed","error":{"message":"timed out"}}\n')
            return ({'ok': False, 'exit_code': 1, 'timed_out': False}, {'stdout': '', 'stderr': ''})
        with tempfile.TemporaryDirectory(prefix='ai-bridge-r5-') as td, \
             mock.patch.object(runner, 'STATE', Path(td) / 'state'), \
             mock.patch.object(runner, '_prompt_token_sequences', side_effect=count_pts), \
             mock.patch.object(runner, 'run_cli', side_effect=fake_prog_cli):
            res_p = runner.codex_exec('hello world', td, 30, 'gpt-6.1-sol', 'high', write=False, progress=lambda _b: None)
            self.assertEqual(res_p['error_kind'], 'timeout')
            self.assertEqual(seen_args[0][0], td)
        self.assertEqual(tok_calls[0], 1)
        self.assertIn('read-only', seen_args[0][1])
        self.assertEqual(seen_args[0][2], 30)
        # R5-1B-P1-13: Bounded http_codes & terminal_transitions under high event volume.
        obs_h = runner._SandboxObserver(lambda _b: None)
        obs_h(('{"type":"error","errors":[' + ','.join('{"status":401}' for _ in range(200)) + ']}\n').encode('utf-8'))
        self.assertEqual(len(obs_h._http_entries), runner._SandboxObserver.HTTP_CODE_LIMIT)
        obs_cap = runner._SandboxObserver(lambda _b: None)
        for _ in range(400):
            obs_cap(b'{"type":"turn.failed"}\n{"type":"turn.completed"}\n')
        self.assertLessEqual(len(obs_cap._terminal_transitions), runner._SandboxObserver.TRANSITION_LIMIT)
        self.assertFalse(obs_cap.is_terminal_failed())
        # R5-1B-P2-01 & R6-1B-P2-09: Buffered exit-zero Codex stdout with structured failure envelope fails closed (read-only branch).
        buf_args = []
        def fake_buf_cli(engine, args, cwd, timeout, *rest, **kw):
            buf_args.append((cwd, list(args), timeout))
            return ({'ok': True, 'exit_code': 0, 'timed_out': False},
                    {'stdout': '{"type":"turn.failed","error":{"message":"HTTP 401 unauthorized"}}\n', 'stderr': ''})
        with tempfile.TemporaryDirectory(prefix='ai-bridge-r5b-') as td2, \
             mock.patch.object(runner, 'STATE', Path(td2) / 'state'), \
             mock.patch.object(runner, 'run_cli', side_effect=fake_buf_cli):
            res_buf = runner.codex_exec('hi', td2, 30, 'gpt-6.1-sol', 'high', write=False)
            self.assertIs(res_buf['ok'], False)
            self.assertEqual(res_buf['error_kind'], 'auth')
            self.assertEqual(buf_args[0][0], td2)
        self.assertIn('read-only', buf_args[0][1])

    def test_r6_streaming_json_echo_cr_banner_and_diagnostics(self):
        X = 'x' * 70000
        F = '{"type":"turn.failed","status_code":401}'
        D = '{"type":"turn.completed"}'
        C = server.CONTRACT

        def _obs(prompt='do task'):
            seqs = runner._prompt_token_sequences(prompt)
            return runner._SandboxObserver(lambda _b: None, check_sandbox=True, prompt_seqs=seqs), seqs

        def _obs_kind(obs, prompt='do task', seqs=None):
            return runner._failure_kind('codex', {'ok': False, 'error': 'failed'},
                                        {'stdout': '', 'stderr': ''}, prompt=prompt, observer=obs, prompt_seqs=seqs)

        def _buf_kind(stdout, prompt='do task'):
            return runner._failure_kind('codex', {'ok': False, 'error': 'failed'},
                                        {'stdout': stdout, 'stderr': ''}, prompt=prompt)

        # R6-1B-P1-01: Malformed oversized completion must never clear a genuine prior failure.
        for bad_d in (
            '{"type":"turn.completed","pad":"' + X + '"]',
            '{"type":"turn.completed","pad":"' + X + '",}',
            '{"type":"turn.completed","pad":"' + X + '","a":}',
            '{"type":"turn.completed","pad":"' + X + '","a":tru}',
            '{"type":"turn.completed","pad":"' + X + '","a":[1,]}',
            '{"type":"turn.completed","pad":"' + X + '","a":01}',
        ):
            obs, seqs = _obs()
            obs((F + '\n' + bad_d + '\n').encode())
            obs.finish_line()
            self.assertTrue(obs.is_terminal_failed(prompt='do task', prompt_seqs=seqs), bad_d[:60])
        obs_ok, seqs_ok = _obs()
        obs_ok((F + '\n{"type":"turn.completed","pad":"' + X + '"}\n').encode())
        obs_ok.finish_line()
        self.assertFalse(obs_ok.is_terminal_failed(prompt='do task', prompt_seqs=seqs_ok))

        # R6-1B-P1-02: Oversized lines neither bridge non-adjacent echoes nor break adjacent oversized echoes.
        p_fwd = C + '\nPlease check this example\nExample:\n' + F + '\nEnd.'
        obs_fwd, seqs_fwd = _obs(p_fwd)
        obs_fwd(('Example:\n' + X + '\n' + F + '\n').encode())
        obs_fwd.finish_line()
        self.assertTrue(obs_fwd.is_terminal_failed(prompt=p_fwd, prompt_seqs=seqs_fwd))

        big_item = '{"type":"item.completed","text":"' + X + '"}'
        p_inv = C + '\n' + big_item + '\n' + D + '\nEnd.'
        obs_inv, seqs_inv = _obs(p_inv)
        obs_inv((F + '\n' + big_item + '\n' + D + '\n' + ('pad\n' * 5000)).encode())
        obs_inv.finish_line()
        self.assertTrue(obs_inv.is_terminal_failed(prompt=p_inv, prompt_seqs=seqs_inv))

        # R6-1B-P1-03 & P1-04: CR-separated banners after JSON (normal/oversized/split) detected; mid-line prose unflagged.
        for payload in (b'{}\rsandbox: danger-full-access\n',
                        ('{"pad":"' + X + '"}\rsandbox: danger-full-access\n').encode()):
            obs_cr, _ = _obs()
            obs_cr(payload)
            obs_cr.finish_line()
            self.assertTrue(obs_cr.detected)
        obs_split, _ = _obs()
        obs_split(('{}\rsandbox:' + (' ' * 255)).encode())
        obs_split(b'danger-full-access\n')
        obs_split.finish_line()
        self.assertTrue(obs_split.detected)
        obs_fp, _ = _obs()
        obs_fp(('x' * 65280 + 'sandbox: danger-full-access' + '.' * 230 + '\n').encode())
        obs_fp.finish_line()
        self.assertFalse(obs_fp.detected)

        # R6-1B-P1-05 & P1-06: Buffered prompt-echo / multiline JSON terminal detection & codex_review_exec guard.
        p5 = C + '\nPlease inspect this snippet:\n' + D + '\nEnd.'
        self.assertTrue(runner._stdout_has_terminal_failure(F + '\n' + p5, prompt=p5))
        self.assertTrue(runner._stdout_has_terminal_failure(json.dumps(json.loads(F), indent=2), prompt='do task'))
        p5c = C + '\nPlease inspect:\n' + F + '\nEnd.'
        self.assertFalse(runner._stdout_has_terminal_failure(p5c + '\nAll good', prompt=p5c))
        with tempfile.TemporaryDirectory(prefix='ai-bridge-r6rev-') as td_rev, \
             mock.patch.object(runner, 'STATE', Path(td_rev) / 'state'), \
             mock.patch.object(runner, 'run_cli', return_value=(
                 {'ok': True, 'engine': 'codex', 'duration_sec': 0.1},
                 {'stdout': F + '\n', 'stderr': '', 'returncode': 0},
             )):
            rev = runner.codex_review_exec(td_rev, 30, 'uncommitted', None, 'gpt-6.1-sol', 'high')
            self.assertIs(rev['ok'], False)
            self.assertEqual(rev.get('error_kind'), 'auth')

        # R6-1B-P1-07: Oversized diagnostic phrase parity across all _failure_kind categories.
        for phrase, expected in (
            ('error sending request', 'network'),
            ('not logged in', 'auth'),
            ('unexpected argument --bad', 'flag-conflict'),
            ('unrecognized option --bad', 'flag-conflict'),
        ):
            obs_k, seqs_k = _obs()
            obs_k((json.dumps({'type': 'turn.failed', 'message': X + ' ' + phrase}) + '\n').encode())
            obs_k.finish_line()
            self.assertEqual(_obs_kind(obs_k, 'do task', seqs_k), expected, phrase)

        # R6-1B-P1-08: Unrelated nested metadata inside error dict never contaminates diagnostics.
        obs_pad, seqs_pad = _obs()
        obs_pad((json.dumps({'type': 'turn.failed', 'error': {'message': 'HTTP 401', 'padding': 'timeout ' + X}}) + '\n').encode())
        obs_pad.finish_line()
        self.assertEqual(_obs_kind(obs_pad, 'do task', seqs_pad), 'auth')

        # R6-1B-P1-09: Chunk splits inside 401.2ms / 401ms / 4030 never manufacture auth errors.
        for tok in ('401.2ms', '401ms', '4030'):
            line = json.dumps({'type': 'turn.failed', 'message': X + ' backend fault after ' + tok}) + '\n'
            cut = line.index(tok) + 3
            obs_sp, seqs_sp = _obs()
            obs_sp(line[:cut].encode())
            obs_sp(line[cut:].encode())
            obs_sp.finish_line()
            self.assertEqual(_obs_kind(obs_sp, 'do task', seqs_sp), 'cli-error', tok)

        # R6-1B-P2-01..P2-08 regressions.
        self.assertEqual(
            _buf_kind(json.dumps({'type': 'turn.failed', 'message': 'prompt: "invalid credentials"\ninvalid credentials'}),
                      prompt='invalid credentials'),
            'auth')
        wrapped_c = '\n'.join(textwrap.wrap(C, width=82))
        for tok in ('401', 'timeout'):
            p2 = C + '\n' + tok
            out2 = wrapped_c + '\n' + tok + '\nbackend failure\n'
            self.assertEqual(_buf_kind(out2, prompt=p2), 'cli-error', tok)
            obs_w, seqs_w = _obs(p2)
            obs_w(out2.encode())
            obs_w.finish_line()
            self.assertEqual(_obs_kind(obs_w, p2, seqs_w), 'cli-error', tok)
        # R6-1B-P2-03 & R7-1B-16: Trigger real _online_echoed pruning (>4096 echoed seqs) and confirm inline flags survive.
        p3 = C + '\nExample:\n' + F + '\nEnd.\npairA\npairB'
        obs_p3, seqs_p3 = _obs(p3)
        obs_p3((p3 + '\n' + ('pairA\npairB\n' * 2100) + '{"type":"turn.failed","message":"failed to connect"}\n').encode())
        obs_p3.finish_line()
        self.assertLessEqual(len(obs_p3._online_echoed), runner._SandboxObserver.ECHO_RING_LIMIT)
        self.assertNotIn(0, obs_p3._online_echoed)
        self.assertEqual(_obs_kind(obs_p3, p3, seqs_p3), 'network')
        obs_p4, seqs_p4 = _obs()
        obs_p4((('a' * 127 + '\n') * 70 + D + '\nfailed to connect\n{"type":"turn.failed"}\n').encode())
        obs_p4.finish_line()
        self.assertEqual(_obs_kind(obs_p4, 'do task', seqs_p4), 'network')
        self.assertEqual(_buf_kind('{"type":"turn.completed","message":"timeout"}\n'), 'cli-error')
        obs_ic, seqs_ic = _obs()
        obs_ic(b'{"type":"item.completed","item":{"text":"HTTP 401"}}\n{"type":"turn.failed"}\n')
        obs_ic.finish_line()
        self.assertEqual(_obs_kind(obs_ic, 'do task', seqs_ic), 'cli-error')
        obs_z, seqs_z = _obs()
        obs_z(('{"type":"result","is_error":0.0,"padding":"' + X + '"}\n').encode())
        obs_z.finish_line()
        self.assertFalse(obs_z.is_terminal_failed(prompt='do task', prompt_seqs=seqs_z))
        self.assertEqual(_buf_kind('{"type":"result","status":"TIMEOUT"}\n'), 'timeout')
        obs_to, seqs_to = _obs()
        obs_to(b'{"type":"result","status":"TIMEOUT"}\n')
        obs_to.finish_line()
        self.assertEqual(_obs_kind(obs_to, 'do task', seqs_to), 'timeout')
        self.assertEqual(_buf_kind('{HTTP 401}\n{"type":"turn.failed"}\n'), 'auth')

    def test_r7_rfc8259_strict_rle_cr_json_multiline_and_scoped_diagnostics(self):
        X = 'x' * 70000
        F = '{"type":"turn.failed","status_code":401}'
        D = '{"type":"turn.completed"}'
        C = server.CONTRACT

        def _obs(prompt='do task'):
            seqs = runner._prompt_token_sequences(prompt)
            return runner._SandboxObserver(lambda _b: None, check_sandbox=True, prompt_seqs=seqs), seqs

        def _obs_kind(obs, prompt='do task', seqs=None):
            return runner._failure_kind('codex', {'ok': False, 'error': 'failed'},
                                        {'stdout': '', 'stderr': ''}, prompt=prompt, observer=obs, prompt_seqs=seqs)

        def _buf_kind(stdout, stderr='', prompt='do task'):
            return runner._failure_kind('codex', {'ok': False, 'error': 'failed'},
                                        {'stdout': stdout, 'stderr': stderr}, prompt=prompt)

        # R7-1B-1 & 2: Malformed oversized strings (raw tab, \u+001, \u0_41) & 64-deep malformed arrays never clear F.
        for bad_d in (
            '{"type":"turn.completed","pad":"a\tb' + X + '"}',
            '{"type":"turn.completed","pad":"\\u+001' + X + '"}',
            '{"type":"turn.completed","pad":"\\u0_41' + X + '"}',
            '{"type":"turn.completed","pad":"' + X + '","a":' + ('[' * 64) + '1,' + (']' * 64) + '}',
            '{"type":"turn.completed","pad":"' + X + '","a":' + ('[' * 64) + '1 2' + (']' * 64) + '}',
        ):
            obs, seqs = _obs()
            obs((F + '\n' + bad_d + '\n').encode())
            obs.finish_line()
            self.assertTrue(obs.is_terminal_failed(prompt='do task', prompt_seqs=seqs))

        # R7-1B-3: Ordinary-sized NaN / Infinity / -Infinity completions rejected in both modes.
        for bad_c in ('NaN', 'Infinity', '-Infinity'):
            s = F + '\n{"type":"turn.completed","n":' + bad_c + '}\n'
            obs, seqs = _obs()
            obs(s.encode())
            obs.finish_line()
            self.assertTrue(obs.is_terminal_failed(prompt='do task', prompt_seqs=seqs))
            self.assertTrue(runner._stdout_has_terminal_failure(s, prompt='do task'))

        # R7-1B-4: Valid 65-digit integer before turn.failed preserves failure in both modes.
        big_num = '{"n":' + ('9' * 65) + ',"pad":"' + X + '","type":"turn.failed","status_code":401}\n'
        obs, seqs = _obs()
        obs(big_num.encode())
        obs.finish_line()
        self.assertTrue(obs.is_terminal_failed(prompt='do task', prompt_seqs=seqs))
        self.assertTrue(runner._stdout_has_terminal_failure(big_num, prompt='do task'))

        # R7-1B-5: 4,096 trailing spaces on oversized echoed item still matches adjacent D.
        big_item = '{"type":"item.completed","text":"' + X + '"}'
        p_ws = C + '\n' + big_item + '\n' + D + '\nEnd.'
        obs_ws, seqs_ws = _obs(p_ws)
        obs_ws((F + '\n' + big_item + (' ' * 4096) + '\n' + D + '\n' + ('pad\n' * 5000)).encode())
        obs_ws.finish_line()
        self.assertTrue(obs_ws.is_terminal_failed(prompt=p_ws, prompt_seqs=seqs_ws))

        # R7-1B-6: Ordinary item.* events insert stream barrier so non-adjacent prompt echoes never bridge.
        p_item = C + '\nExample:\n' + F + '\nEnd.'
        out_item = 'Example:\n{"type":"item.completed","text":"hello"}\n' + F + '\n'
        obs_it, seqs_it = _obs(p_item)
        obs_it(out_item.encode())
        obs_it.finish_line()
        self.assertTrue(obs_it.is_terminal_failed(prompt=p_item, prompt_seqs=seqs_it))
        self.assertTrue(runner._stdout_has_terminal_failure(out_item, prompt=p_item))

        # R7-1B-7 & 8: U+00A0 banner whitespace and CR-separated structured sandbox configs (normal & oversized).
        for payload in (
            'sandbox:\u00a0danger-full-access\n',
            '{}\rsandbox:\u00a0danger-full-access\n',
            'spinner\r{"type":"config","sandbox":"danger-full-access"}\n',
            'spinner\r{"type":"config","sandbox":"danger-full-access","pad":"' + X + '"}\n',
        ):
            obs_sb, _ = _obs()
            obs_sb(payload.encode('utf-8'))
            obs_sb.finish_line()
            self.assertTrue(obs_sb.detected, payload[:40])

        # R7-1B-9: Buffered multiline failure JSON mixed with echoes, warnings, or prior completions.
        pretty_f = json.dumps(json.loads(F), indent=2)
        p9 = C + '\nPlease check this.'
        self.assertTrue(runner._stdout_has_terminal_failure(p9 + '\n' + pretty_f + '\n', prompt=p9))
        self.assertTrue(runner._stdout_has_terminal_failure('Warning: hi\n' + D + '\n' + pretty_f + '\n', prompt='do task'))
        p9_echo = C + '\nExample:\n' + pretty_f + '\nEnd.'
        self.assertFalse(runner._stdout_has_terminal_failure(p9_echo + '\nAll good\n', prompt=p9_echo))

        # R7-1B-10: Oversized interior model-unavailable phrases match canonical classifier.
        for phrase in ('model foo is currently not supported', 'model foo is not available', '模型不受支持。'):
            msg = X + ' ' + phrase + ' ' + ('z' * 400)
            obs_m, seqs_m = _obs()
            obs_m((json.dumps({'type': 'turn.failed', 'message': msg}, ensure_ascii=False) + '\n').encode('utf-8'))
            obs_m.finish_line()
            self.assertEqual(_obs_kind(obs_m, 'do task', seqs_m), 'model-unavailable', phrase)

        # R7-1B-11: Nested unrelated containers under error/errors never contaminate diagnostics.
        for obj in (
            {'type': 'turn.failed', 'error': {'message': 'HTTP 401', 'padding': {'text': 'timeout ' + X}}},
            {'type': 'turn.failed', 'errors': [{'message': 'HTTP 401'}, {'padding': 'timeout ' + X}]},
        ):
            ln = json.dumps(obj) + '\n'
            obs_u, seqs_u = _obs()
            obs_u(ln.encode())
            obs_u.finish_line()
            self.assertEqual(_obs_kind(obs_u, 'do task', seqs_u), 'auth')
            self.assertEqual(_buf_kind(ln), 'auth')

        # R7-1B-12: Preceding match snippet clamps at safe_end/token boundary so split 401ms never becomes auth.
        for tok in ('401ms', '401.2ms', '4030'):
            ln = json.dumps({'type': 'turn.failed', 'message': X + ' connection ' + ('a' * 125) + ' ' + tok + ' done'}) + '\n'
            cut = ln.index(tok) + 3
            obs_cl, seqs_cl = _obs()
            obs_cl(ln[:cut].encode())
            obs_cl(ln[cut:].encode())
            obs_cl.finish_line()
            self.assertEqual(_obs_kind(obs_cl, 'do task', seqs_cl), 'network', tok)

        # R7-1B-13, 14, 15: Untyped JSON stderr preserved, standalone turn.completed retired, TIMED_OUT -> timeout.
        self.assertEqual(_buf_kind('', stderr='{"message":"HTTP 401 Unauthorized"}\n'), 'auth')
        self.assertEqual(_buf_kind('', stderr='{"message":"error sending request"}\n'), 'network')
        self.assertEqual(_buf_kind('', stderr='{"detail":"unknown model"}\n'), 'model-unavailable')
        self.assertEqual(_buf_kind('{"type":"turn.completed","status_code":401}'), 'cli-error')
        self.assertEqual(_buf_kind('{"type":"result","status":"TIMED_OUT"}'), 'timeout')
        obs_to2, seqs_to2 = _obs()
        obs_to2(b'{"type":"result","status":"TIMED_OUT"}\n')
        obs_to2.finish_line()
        self.assertEqual(_obs_kind(obs_to2, 'do task', seqs_to2), 'timeout')

    def test_r8_oversized_above_limit_fail_closed_fallback(self):
        """Lines exceeding _SandboxObserver.LIMIT (2 MiB prod; patched to 64 KiB here) stay strictly fail-closed."""
        X = 'x' * 70000
        F = '{"type":"turn.failed","status_code":401}'
        D = '{"type":"turn.completed"}'
        C = server.CONTRACT
        with mock.patch.object(runner._SandboxObserver, 'LIMIT', 65536):
            # 1. Unparsed >LIMIT turn.completed NEVER clears an earlier genuine failure.
            obs = runner._SandboxObserver(lambda _b: None)
            obs((F + '\n{"type":"turn.completed","pad":"' + X + '"}\n').encode('utf-8'))
            obs.finish_line()
            self.assertTrue(obs.oversized_line)
            self.assertTrue(obs.is_terminal_failed())

            # 2. >LIMIT turn.failed preserves terminal failure & auth classification from header or tail.
            for line in (
                '{"type":"turn.failed","message":"HTTP 401 Unauthorized","pad":"' + X + '"}\n',
                '{"type":"turn.failed","pad":"' + X + '","message":"HTTP 401 Unauthorized"}\n',
            ):
                obs_f = runner._SandboxObserver(lambda _b: None)
                obs_f(line.encode('utf-8'))
                obs_f.finish_line()
                self.assertTrue(obs_f.oversized_line)
                self.assertTrue(obs_f.is_terminal_failed())
                self.assertEqual(runner._failure_kind('codex', {'ok': False}, {'stdout': '', 'stderr': ''}, observer=obs_f), 'auth')

            # 3. >LIMIT sandbox downgrade detected (JSON, CR-JSON, CR-banner), while item.* prose / non-contiguous / mid-line stay clean.
            for bad in (
                '{"type":"config","pad":"' + X + '","sandbox":"danger-full-access"}\n',
                '{"type":"session.configured","pad":"' + X + '","sandbox_policy":{"mode":"danger-full-access"}}\n',
                'spinner\r{"type":"config","sandbox":"danger-full-access","pad":"' + X + '"}\n',
                '{"pad":"' + X + '"}\rsandbox: danger-full-access\n',
            ):
                obs_b = runner._SandboxObserver(lambda _b: None)
                obs_b(bad.encode('utf-8'))
                obs_b.finish_line()
                self.assertTrue(obs_b.oversized_line)
                self.assertTrue(obs_b.detected, bad[:40])
            for safe in (
                '{"type":"item.completed","item":{"text":"' + X + ' \\"sandbox_policy\\": \\"danger-full-access\\""}}\n',
                '{"type":"config","sandbox":"danger-' + X + 'full-access"}\n',
                ('x' * 70000) + 'sandbox: danger-full-access...\n',
            ):
                obs_s = runner._SandboxObserver(lambda _b: None)
                obs_s(safe.encode('utf-8'))
                obs_s.finish_line()
                self.assertTrue(obs_s.oversized_line)
                self.assertFalse(obs_s.detected, safe[:40])

            # 4. >LIMIT _StrippedLineHasher echo digest + trailing spaces preserves adjacent echo & does not bridge.
            big_item = '{"type":"item.completed","text":"' + X + '"}'
            p_ws = C + '\n' + big_item + '\n' + D + '\nEnd.'
            seqs_ws = runner._prompt_token_sequences(p_ws)
            obs_ws = runner._SandboxObserver(lambda _b: None, prompt_seqs=seqs_ws)
            obs_ws((F + '\n' + big_item + (' ' * 4096) + '\n' + D + '\n' + ('pad\n' * 5000)).encode('utf-8'))
            obs_ws.finish_line()
            self.assertTrue(obs_ws.oversized_line)
            self.assertTrue(obs_ws.is_terminal_failed(prompt=p_ws, prompt_seqs=seqs_ws))

            # 5. >LIMIT tail drops partial leading ASCII token so `123401` / `401ms` never fabricates auth.
            obs_tok = runner._SandboxObserver(lambda _b: None)
            obs_tok(('{"type":"turn.failed","pad":"' + X + '","message":"fault after 401ms"}\n').encode('utf-8'))
            obs_tok.finish_line()
            self.assertEqual(runner._failure_kind('codex', {'ok': False}, {'stdout': '', 'stderr': ''}, observer=obs_tok), 'cli-error')

            # 6. R9-1B-01: >LIMIT status:FAILED & reordered trailing type:turn.failed both register terminal failure.
            for line in (
                '{"type":"result","status":"FAILED","result":"' + X + '"}\n',
                '{"error":{"message":"HTTP 401"},"pad":"' + X + '","type":"turn.failed"}\n',
            ):
                obs_o = runner._SandboxObserver(lambda _b: None)
                obs_o(line.encode('utf-8'))
                obs_o.finish_line()
                self.assertTrue(obs_o.oversized_line)
                self.assertTrue(obs_o.is_terminal_failed(), line[:40])

    def test_r9_fenced_answers_opencode_data_short_prompt_budget_and_long_token_trim(self):
        # R9-1B-02: Synchronous Markdown answer/review containing fenced or prose JSON API example is NOT discarded.
        md_ans = 'API error format:\n\n```json\n{"error":"Not found"}\n```\n\nOr bare:\n\n{"error":"Not found"}\n'
        with tempfile.TemporaryDirectory(prefix='ai-bridge-r9-') as td, \
             mock.patch.object(runner, 'STATE', Path(td) / 'state'):
            def fake_cli(engine, args, cwd, timeout, *rest, **kw):
                Path(args[args.index('-o') + 1]).write_text(md_ans, encoding='utf-8')
                return ({'ok': True, 'exit_code': 0}, {'stdout': md_ans, 'stderr': ''})
            with mock.patch.object(runner, 'run_cli', side_effect=fake_cli):
                res_a = runner.codex_exec('explain API', td, 30, 'gpt-6.1-sol', 'high', write=False)
                self.assertTrue(res_a['ok'])
                self.assertIn('{"error":"Not found"}', res_a['answer'])
                res_r = runner.codex_review_exec(td, 30, 'uncommitted', None, 'gpt-6.1-sol', 'high')
                self.assertTrue(res_r['ok'])
                self.assertIn('{"error":"Not found"}', res_r['review'])
        self.assertFalse(runner._stdout_has_terminal_failure('Summary:\n```json\n{"type":"turn.failed"}\n```\n'))

        # R9-1B-03: OpenCode error.data.message and error.data.statusCode classify as auth.
        oc_err = json.dumps({'type': 'error', 'error': {'name': 'APIError', 'data': {'message': 'Unauthorized', 'statusCode': 401}}})
        self.assertEqual(runner._failure_kind('opencode', {'ok': False}, {'stdout': oc_err + '\n', 'stderr': ''}), 'auth')
        oc_code_only = json.dumps({'type': 'error', 'error': {'name': 'APIError', 'data': {'statusCode': 401}}})
        self.assertEqual(runner._failure_kind('opencode', {'ok': False}, {'stdout': oc_code_only + '\n', 'stderr': ''}), 'auth')

        # R9-1B-04 & R10: Short 2-token and 4-token prompts never erase genuine embedded stderr error.
        for short_p in ('401 Unauthorized', 'unexpected status 401 Unauthorized'):
            self.assertEqual(
                runner._failure_kind('codex', {'ok': False},
                                     {'stdout': '', 'stderr': 'ERROR: unexpected status 401 Unauthorized: request rejected'},
                                     prompt=short_p),
                'auth', short_p)

        # R9-1B-05: 10 KiB space-separated error message (fills full 8 KiB) followed by `code` is NOT evicted in either order.
        big_msg = 'HTTP 401 Unauthorized ' + ('z ' * 5000)
        for ev in (
            {'type': 'turn.failed', 'message': big_msg, 'code': 'access_denied'},
            {'type': 'turn.failed', 'code': 'access_denied', 'message': big_msg},
        ):
            obs_b = runner._SandboxObserver(lambda _b: None)
            obs_b((json.dumps(ev) + '\n').encode('utf-8'))
            obs_b.finish_line()
            self.assertEqual(len(obs_b._struct_entries), 2)
            self.assertEqual(runner._failure_kind('codex', {'ok': False}, {'stdout': '', 'stderr': ''}, observer=obs_b), 'auth')

        # R9-1B-06: Long ASCII identifier (>64 chars) spanning tail cut never manufactures standalone 401.
        # At max_bytes=200 (tail=100 bytes), tail_raw starts with `a`*64 + `401 status=` + `b`*25 (100 bytes):
        # a 64-char trim cap would stop right before `401` and yield `http\n401` (`auth`), while unbounded trim drops it.
        sliced_tok = ('http ' + ('x' * 120) + ' ' + ('a' * 84) + '401 status=' + ('b' * 25))
        ht = runner._head_tail_utf8(sliced_tok, 200)
        self.assertNotIn('401', ht)
        self.assertEqual(runner._failure_kind('codex', {'ok': False}, {'stdout': '', 'stderr': ht}), 'cli-error')

    def test_windows_codex_sandbox_sets_unelevated_for_readonly_and_write(self):
        captured = []
        with tempfile.TemporaryDirectory(prefix='ai-bridge-win-sbx-') as td:
            def fake_cli(engine, args, cwd, timeout, *rest, **kw):
                captured.append(list(args))
                Path(args[args.index('-o') + 1]).write_text('ok', encoding='utf-8')
                return ({'ok': True, 'exit_code': 0}, {'stdout': '', 'stderr': ''})
            with mock.patch.object(runner, 'private_dir', return_value=Path(td)), \
                 mock.patch.object(runner, 'run_cli', side_effect=fake_cli):
                for is_win, write, full_access, expect_flag in (
                    (True, True, False, True),
                    (True, False, False, True),
                    (True, True, True, False),
                    (False, True, False, False),
                    (False, False, False, False),
                ):
                    captured.clear()
                    env = {'AI_BRIDGE_ALLOW_FULL_ACCESS': '1'} if full_access else {}
                    with mock.patch.object(runner.pc, 'IS_WINDOWS', is_win), \
                         mock.patch.dict(os.environ, env, clear=False):
                        res = runner.codex_exec('hi', td, 30, 'gpt-6.1-sol', 'low',
                                                write=write, full_access=full_access)
                    self.assertTrue(res['ok'])
                    has_flag = 'windows.sandbox="unelevated"' in captured[0]
                    self.assertEqual(has_flag, expect_flag, (is_win, write, full_access, captured[0]))
                for is_win, expect_flag in ((True, True), (False, False)):
                    captured.clear()
                    with mock.patch.object(runner.pc, 'IS_WINDOWS', is_win):
                        res = runner.codex_review_exec(td, 30, 'uncommitted', None, 'gpt-6.1-sol', 'low')
                    self.assertTrue(res['ok'])
                    has_flag = 'windows.sandbox="unelevated"' in captured[0]
                    self.assertEqual(has_flag, expect_flag, ('review', is_win, captured[0]))


if __name__ == '__main__':
    unittest.main()
