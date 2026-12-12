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
        diagnostics = ("Model metadata for 'p4-unknown-model' not found.",
                       'model metadata for "vendor/a-1.0:beta" not found',
                       'not in the list of supported models', 'model foo is currently not supported',
                       '模型 p4-unknown-model 不在 Codex 支持列表中。', '模型不支持', '模型不存在',
                       '模型暂时不可用', '模型 foo 未找到', '不支持的模型')
        for diagnostic in diagnostics:
            with self.subTest(diagnostic=diagnostic):
                output = {'stderr': '403 unauthorized', 'stdout': diagnostic}
                self.assertEqual(runner._failure_kind('codex', {}, output), 'model-unavailable')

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


if __name__ == '__main__':
    unittest.main()
