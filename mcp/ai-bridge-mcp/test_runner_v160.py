"""Track B regression tests using synthetic CLI output and private temporary state."""
import json
import os
from pathlib import Path
import sys
import tempfile
import textwrap
import unittest
from unittest import mock

import runner
import server


class RunnerFailureTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix='ai-bridge-v160-')
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.codex = self.root / 'codex'
        env = {'PATH': '/usr/bin:/bin', 'AI_BRIDGE_CODEX_BIN': str(self.codex),
               'AI_BRIDGE_ALLOW_OPENCODE_APP_POLICY': '1', 'AI_BRIDGE_DEEPSEEK_READONLY_PROFILE': 'fixture'}
        for patch in (mock.patch.dict(os.environ, env, clear=True),
                      mock.patch.object(runner, 'STATE', self.root / 'state')):
            patch.start()
            self.addCleanup(patch.stop)

    def assert_codex_failure(self, diagnostic, kind, echo=True, answer=''):
        prompt = 'PRIVATE_PROMPT'
        self.codex.write_text(f"""#!{sys.executable}
import pathlib, sys
prompt = sys.stdin.buffer.read()
if {echo}:
    sys.stderr.buffer.write(prompt + b'\\n')
sys.stderr.buffer.write({diagnostic.encode()!r})
sys.stdout.buffer.write(b'PRIVATE_STDOUT')
pathlib.Path(sys.argv[sys.argv.index('-o') + 1]).write_bytes({answer.encode()!r})
sys.exit(1)
""")
        self.codex.chmod(0o700)
        result = server.execute('codex_ask', dict(cwd=str(self.root), prompt=prompt, timeout_sec=10))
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
                with mock.patch.object(runner, 'resolve_binary', return_value='/fixture/codex'), \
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
        with mock.patch.object(runner, 'resolve_binary', return_value='/fixture/codex'), \
             mock.patch.object(runner, '_execute', side_effect=fake_exec_late):
            res = runner.codex_exec('question', str(self.root), 10, progress=lambda _: None)
        self.assertEqual(res['error_kind'], 'auth')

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


class DiagnosticTests(unittest.TestCase):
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
            with mock.patch.object(runner, 'resolve_binary', return_value='/bin/true'), \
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
                with mock.patch.object(runner, 'resolve_binary', return_value='/bin/true'), \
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
                with mock.patch.object(runner, 'resolve_binary', return_value='/bin/true'), \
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


if __name__ == '__main__':
    unittest.main()
