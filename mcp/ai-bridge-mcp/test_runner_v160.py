"""Track B regression tests using synthetic CLI output and private temporary state."""
import contextlib
import json
import os
from pathlib import Path
import sys
import tempfile
import textwrap
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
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
    supervisor = SimpleNamespace(LAND_ACTIONS=(), LAND_MAX_CANDIDATES=32, LAND_MAX_TIMEOUT=7200)
    with mock.patch.dict(sys.modules, jobs=supervisor, worktree=worktree):
        import server


class StdinTransportTests(unittest.TestCase):
    SCRIPT = textwrap.dedent("""
        import json, os, sys
        from pathlib import Path
        event, diagnostic, close, code, answer = json.loads(sys.argv[1])
        if close:
            os.close(0)
        else:
            Path('capture').write_bytes(sys.stdin.buffer.read())
        if '-o' in sys.argv:
            Path(sys.argv[sys.argv.index('-o') + 1]).write_text(answer, encoding='utf-8')
        print(json.dumps(event))
        print(diagnostic, file=sys.stderr)
        sys.exit(code)
    """)

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.state = self.root / 'state'
        env = {k: os.environ[k] for k in ('SYSTEMROOT', 'WINDIR', 'TEMP', 'TMP') if k in os.environ}
        env.update(AI_BRIDGE_ALLOW_OPENCODE_APP_POLICY='1', AI_BRIDGE_ALLOW_UNSANDBOXED_WRITE='1',
                   AI_BRIDGE_DEEPSEEK_READONLY_PROFILE='fixture', HOME=str(self.root), USERPROFILE=str(self.root))
        execute = runner._execute

        def fixture(argv, *args, **kwargs):
            self.args = argv[1:]
            if '--settings' in argv:
                value = argv[argv.index('--settings') + 1]
                self.settings = json.loads(Path(value).read_text('utf-8') if pc.IS_WINDOWS else value)
            self.config = json.loads(args[2].get('OPENCODE_CONFIG_CONTENT', '{}'))
            cmd = [sys.executable, '-I', '-c', self.SCRIPT, self.options] + self.args
            result, self.output = execute(cmd, *args, **kwargs)
            return result, self.output

        stack = contextlib.ExitStack()
        self.addCleanup(stack.close)
        stack.enter_context(mock.patch.dict(os.environ, env, clear=True))
        stack.enter_context(mock.patch.object(runner, 'STATE', self.state))
        stack.enter_context(mock.patch.object(runner, 'resolve_binary', return_value='fixture'))
        self.spawn = stack.enter_context(mock.patch.object(runner, '_execute', side_effect=fixture))

    def invoke(self, engine, prompt='question', *, metadata=None, diagnostic='', close=False,
               code=0, answer='GATE: GO', **kwargs):
        event = {'type': 'result', 'result': answer}
        if engine == 'agy':
            event = {'event': 'result', 'result': {'response': answer}}
        event.update(metadata or {})
        self.options = json.dumps([event, diagnostic, close, code, answer])
        return runner.run_engine(engine, prompt, str(self.root), 15, **kwargs)

    def test_wire_bytes_and_sandbox_policies(self):
        prompt = '"\\\n中文🙂' + 'x' * 150000
        pdir = self.state / 'progress' / ('a' * 32)
        for folder in (self.state, pdir.parent, pdir):
            runner.private_dir(folder)
        os.environ['AI_BRIDGE_PROGRESS_FILE'] = str(pdir / 'progress.json')
        for engine, write in (('agy', False), ('agy', True), ('opencode', False), ('opencode', True),
                              ('claude', False), ('codex', False), ('deepseek', False)):
            with self.subTest(engine=engine, write=write):
                text = prompt[:8] if engine == 'deepseek' else prompt
                result = self.invoke(engine, text, write=write)
                self.assertTrue(result['ok'], result)
                data = (self.root / 'capture').read_bytes()
                self.assertEqual(len(data), runner.serialized_stdin_bytes(engine, text, write=write))
                if engine == 'deepseek':
                    self.assertEqual(data, b'')
                    self.assertIn(text, self.args)
                    continue
                self.assertGreater(len(data), 140 * 1024)
                self.assertNotIn(text, self.args)
                if engine != 'agy':
                    self.assertEqual(data.decode(), text)
                if engine == 'agy':
                    self.assertEqual(json.loads(data), {'event': 'user', 'message': {'content': text}})
                    self.assertTrue(data.endswith(b'\n'))
                    mode = 'accept-edits' if write else 'plan'
                    for flag in ('--sandbox', '--no-server', '-p='):
                        self.assertIn(flag, self.args)
                    for flag, value in (('--mode', mode), ('--input-format', 'stream-json'),
                                        ('--output-format', 'stream-json')):
                        self.assertEqual(self.args[self.args.index(flag) + 1], value)
                    deny = ['mcp(*)', 'execute_url(*)', 'read_url(*)']
                    if not write:
                        deny += ['write_file(*)', 'command(*)']
                    self.assertEqual(self.settings, dict(agentMode=mode, permissions={'deny': deny},
                                     allowNonWorkspaceAccess=False, enableTerminalSandbox=True,
                                     toolPermission='proceed-in-sandbox'))
                    dirs = [self.args[i + 1] for i, arg in enumerate(self.args) if arg == '--add-dir']
                    self.assertEqual(dirs, [str(pdir)] if write else [])
                if engine == 'opencode':
                    self.assertIn('--standalone', self.args)
                    self.assertNotIn('--add-dir', self.args)
                    if not write:
                        perms = dict.fromkeys(('*', 'external_directory', 'edit', 'bash', 'webfetch', 'task'), 'deny')
                        perms.update(dict.fromkeys(('read', 'glob', 'grep', 'list'), 'allow'))
                        self.assertEqual(self.config['permission'], perms)
                        for agent in ('plan', 'build'):
                            self.assertEqual(self.config['agent'][agent]['permission'], perms)
        with self.assertRaisesRegex(runner.BridgeError, 'unknown engine'):
            runner.serialized_stdin_bytes('other', '')
        with self.assertRaisesRegex(runner.BridgeError, 'prompt must be a string'):
            runner.serialized_stdin_bytes('deepseek', None)

    def test_agy_rejects_no_server_once_and_omits_invalid_progress(self):
        os.environ['AI_BRIDGE_PROGRESS_FILE'] = str(self.state / 'jobs' / ('a' * 32) / 'progress.json')
        result = self.invoke('agy', 'x' * 1048576, write=True, close=True, code=2,
                             diagnostic='unknown flag --no-server')
        self.assertIn('--no-server', self.args)
        self.assertNotIn('--add-dir', self.args)
        self.assertEqual(self.spawn.call_count, 1)
        self.assertFalse(result['ok'])
        self.assertTrue(result['stdin_error'])
        self.assertEqual(result['error_kind'], 'flag-conflict')

    def test_partial_stdin_rejects_successful_gate(self):
        for engine in ('codex', 'agy', 'claude', 'opencode'):
            with self.subTest(engine=engine):
                result = self.invoke(engine, 'x' * 1048576, close=True)
                self.assertEqual(result['exit_code'], 0)
                self.assertFalse(result['ok'])
                self.assertTrue(result['stdin_error'])
                self.assertEqual(result['answer'], '')
                self.assertIn('stdin', result['error'])

    def test_nonzero_stdin_failure_preserves_diagnostic_kind(self):
        for diagnostic, kind in (('invalid credentials', 'auth'), ('unknown model', 'model-unavailable'),
                                 ('context_length_exceeded', 'context-overflow'), ('', 'cli-error')):
            with self.subTest(kind=kind):
                result = self.invoke('codex', 'x' * 1048576, close=True, code=2, diagnostic=diagnostic)
                self.assertTrue(result['stdin_error'])
                self.assertEqual(result['error_kind'], kind)
                if not diagnostic:
                    self.assertIn('stdin', result['error'])

    def test_context_protocol_channels(self):
        for fields in (dict(progress=lambda data: None, metadata={'usage': {'input_truncated': True}}),
                       dict(diagnostic='{"metadata":{"prompt_truncated":true}}'),
                       dict(metadata={'error': {'code': 'prompt_too_long'}})):
            with self.subTest(fields=fields):
                result = self.invoke('codex', **fields)
                self.assertFalse(result['ok'])
                self.assertEqual(result['error_kind'], 'context-overflow')
                self.assertEqual(result['answer'], '')

    def test_context_warning_channels(self):
        warning = {'type': 'warning', 'message': 'input truncated'}
        for fields in (dict(metadata=warning), dict(diagnostic=json.dumps(warning)),
                       dict(diagnostic='Warning: input has been truncated to fit the context window'),
                       dict(diagnostic='[WARN] input truncated to fit the context window'),
                       dict(metadata={'stop_reason': 'max_tokens'}),
                       dict(metadata={'stopReason': 'max_output_tokens'}),
                       dict(metadata={'finish_reason': 'length'}),
                       dict(metadata={'finishReason': 'MAX_TOKENS'}),
                       dict(diagnostic='unlabelled prompt is too long', code=1)):
            with self.subTest(fields=fields):
                result = self.invoke('codex', **fields)
                self.assertFalse(result['ok'])
                self.assertEqual(result['answer'], '')
                self.assertEqual(result['error_kind'], 'context-overflow')

    def test_stderr_warning_survives_eviction(self):
        os.environ['AI_BRIDGE_MAX_DIAG_BYTES'] = '262144'
        for warning, padding in [('Warning: context_length_exceeded', 0),
                                 ('Warning: input has been truncated to fit the context window', 2200000)]:
            with self.subTest(padding=padding):
                self.SCRIPT = StdinTransportTests.SCRIPT.replace(
                    'print(diagnostic, file=sys.stderr)',
                    f"print('x'*170000, diagnostic + ' ' + 'y'*{padding}, 'x'*170000, sep=chr(10), file=sys.stderr)")
                result = self.invoke('codex', diagnostic=warning)
                self.assertTrue(result['stderr_truncated'])
                self.assertNotIn(warning, self.output['stderr'])
                self.assertFalse(result['ok'])
                self.assertEqual(result['answer'], '')
                self.assertEqual(result['error_kind'], 'context-overflow')

    def test_codex_stderr_prose_and_answer_echo(self):
        answer = 'Prompt is too long is a documented example.'
        commentary = ('The "prompt is too long" example is covered by tests.\n'
                      'Warning about input truncated prose without colon.\n'
                      'Warning: verified "input truncated" handling.\n'
                      '```\nWarning: context_length_exceeded\n```\n' + answer)
        result = self.invoke('codex', diagnostic=commentary, answer=answer)
        self.assertNotIn('--json', self.args)
        self.assertTrue(result['ok'], result)
        self.assertEqual(result['answer'], answer)
        review = runner.codex_review_exec(str(self.root), 15, 'uncommitted')
        self.assertTrue(review['ok'], review)
        self.assertEqual(review['review'], answer)

    def test_context_diagnostics_and_metadata_reject_success(self):
        for engine, metadata in (('codex', {'input_truncated': True}),
                                 ('agy', {'result': {'response': 'GATE: GO', 'prompt_truncated': True}}),
                                 ('claude', {'stop_reason': 'model_context_window_exceeded'}),
                                 ('opencode', {'part': {'finish_reason': 'context_length_exceeded'}})):
            for fields in (dict(metadata=metadata),
                           dict(diagnostic='Warning: PRIVATE prompt is too long'),
                           dict(diagnostic='[WARN] Truncated input to fit the context window'),
                           dict(diagnostic='WARN Truncated input to fit the context window'),
                           dict(diagnostic='2027-01-01T12:00:00Z WARN cli: Truncated input to fit the context window'),
                           dict(diagnostic='WARN input_truncated: dropped 1024 tokens'),
                           dict(diagnostic='WARN context_length_exceeded: 135000 > 128000 tokens')):
                with self.subTest(engine=engine, fields=fields):
                    result = self.invoke(engine, **fields)
                    self.assertFalse(result['ok'])
                    self.assertEqual(result['answer'], '')
                    self.assertEqual(result['error_kind'], 'context-overflow')
                    self.assertNotIn('PRIVATE', json.dumps(result))
            prompt = 'Review how the CLI reports "prompt is too long"'
            prose = 'The "prompt is too long" example is covered by tests.'
            result = self.invoke(engine, prompt, diagnostic=prompt, answer=prose)
            self.assertTrue(result['ok'], result)
            self.assertEqual(result['answer'], prose)

        # OpenCode multi-event stream: text followed by step_finish(reason="length") fails closed,
        # while step_finish(reason="stop") preserves the accumulated answer.
        for reason, expect_ok in (('length', False), ('max_tokens', False), ('stop', True)):
            with self.subTest(opencode_step_finish_reason=reason):
                step_ev = json.dumps({'type': 'step_finish', 'part': {'type': 'step-finish', 'reason': reason}})
                self.SCRIPT = StdinTransportTests.SCRIPT.replace(
                    'print(json.dumps(event))',
                    f'print(json.dumps({{"type": "text", "part": {{"type": "text", "text": answer}}}})); print({step_ev!r})',
                )
                result = self.invoke('opencode')
                if expect_ok:
                    self.assertTrue(result['ok'], result)
                    self.assertEqual(result['answer'], 'GATE: GO')
                else:
                    self.assertFalse(result['ok'], result)
                    self.assertEqual(result['answer'], '')
                    self.assertEqual(result['error_kind'], 'context-overflow')


class RunnerPlatformTests(unittest.TestCase):

    def test_child_umask_requires_full_access_and_valid_bits(self):
        with mock.patch.dict(os.environ, {'AI_BRIDGE_ALLOW_FULL_ACCESS': '1'}, clear=True), \
                mock.patch.object(runner, 'resolve_binary') as resolve:
            entries = [(runner.run_engine, (e,)) for e in runner.FULL_ACCESS_ENGINES] + [
                (getattr(runner, e + '_exec'), ()) for e in runner.FULL_ACCESS_ENGINES]
            for fn, prefix in entries:
                args = (*prefix, 'question', os.getcwd(), 5)
                with self.subTest(entry=fn.__name__, prefix=prefix), self.assertRaisesRegex(
                        runner.BridgeError, '^child_umask is only valid for full-access runs$'):
                    fn(*args, write=True, child_umask=0)
                for mask in (True, -1, 0o1000):
                    with self.subTest(entry=fn.__name__, prefix=prefix, mask=mask), \
                            self.assertRaisesRegex(runner.BridgeError, '^invalid child_umask$'):
                        fn(*args, write=True, full_access=True, child_umask=mask)
            resolve.assert_not_called()

    def test_cli_and_execute_validate_child_umask_before_spawn(self):
        entries = ((runner.run_cli, ('claude', [], os.getcwd(), 5)),
                   (runner._execute, (['fixture'], os.getcwd(), 5, {})))
        with mock.patch.dict(os.environ, {}, clear=True), \
                mock.patch.object(runner, 'resolve_binary') as resolve, \
                mock.patch.object(pc, 'spawn_isolated_popen') as spawn:
            for fn, args in entries:
                with self.subTest(entry=fn.__name__, enabled=False), self.assertRaisesRegex(
                        runner.BridgeError, '^child_umask is only valid for full-access runs$'):
                    fn(*args, full_access=True, child_umask=0o027)
            os.environ['AI_BRIDGE_ALLOW_FULL_ACCESS'] = '1'
            for fn, args in entries:
                with self.subTest(entry=fn.__name__, full_access=False), self.assertRaisesRegex(
                        runner.BridgeError, '^child_umask is only valid for full-access runs$'):
                    fn(*args, child_umask=0)
                for mask in (False, 0o1000, '022', 1.0):
                    with self.subTest(entry=fn.__name__, mask=mask), \
                            self.assertRaisesRegex(runner.BridgeError, '^invalid child_umask$'):
                        fn(*args, full_access=True, child_umask=mask)
            resolve.assert_not_called()
            spawn.assert_not_called()

    def test_run_engine_omits_unset_child_umask(self):
        for engine in runner.FULL_ACCESS_ENGINES:
            with self.subTest(engine=engine), mock.patch.object(runner, engine + '_exec') as execute:
                runner.run_engine(engine, 'question', os.getcwd(), 5, write=True, child_umask=None)
                self.assertNotIn('child_umask', execute.call_args.kwargs)

    def test_empty_stdin_immediate_eof(self):
        command = [sys.executable, '-I', '-c', 'import sys; print(sys.stdin.buffer.read(1) == b"")']
        env = {key: os.environ[key] for key in ('SYSTEMROOT', 'WINDIR') if key in os.environ}
        with tempfile.TemporaryDirectory() as tmp:
            result, output = runner._execute(command, tmp, 10, env)
        self.assertTrue(result['ok'], result)
        self.assertEqual(output['stdout'].strip(), 'True')


    def test_streaming_diagnostics_and_independent_final_files(self):
        cap = 256 * 1024
        env = {k: os.environ[k] for k in ('SYSTEMROOT', 'WINDIR', 'TEMP', 'TMP') if k in os.environ}
        env.update(AI_BRIDGE_MAX_DIAG_BYTES=str(cap), AI_BRIDGE_MAX_ANSWER_BYTES=str(cap))
        script = textwrap.dedent(r"""
            import sys
            from pathlib import Path
            sys.stdin.buffer.read()
            data = b'HEAD PRIVATE\n' + '\u4e2d'.encode() * 200000 + b'\nTAIL'
            sys.stdout.buffer.write(data)
            sys.stderr.buffer.write(data)
            Path(sys.argv[1]).write_bytes(data if sys.argv[2] == 'review' else b'final answer')
        """)
        execute = runner._execute
        streams = {}

        def fixture(argv, *args, **kwargs):
            self.assertNotIn('--json', argv)
            path = argv[argv.index('-o') + 1]
            mode = 'review' if 'review' in argv else 'answer'
            result, output = execute([sys.executable, '-I', '-c', script, path, mode], *args, **kwargs)
            streams.update(output)
            return result, output

        with tempfile.TemporaryDirectory() as tmp, mock.patch.dict(os.environ, env, clear=True), \
                mock.patch.object(runner, 'STATE', Path(tmp).resolve() / 'state'), \
                mock.patch.object(runner, 'resolve_binary', return_value='fixture'), \
                mock.patch.object(runner, '_execute', side_effect=fixture):
            result = runner.codex_exec('question', tmp, 15)
            self.assertTrue(result['ok'], result)
            self.assertEqual(result['answer'], 'final answer')
            log = Path(result['log_path']).read_text(encoding='utf-8')
            self.assertNotIn('PRIVATE', log)
            stats = json.loads(log)
            for name, text in streams.items():
                self.assertTrue(stats[name + '_truncated'])
                self.assertEqual(stats[name + '_bytes'], 600018)
                self.assertTrue(text.startswith('HEAD') and text.endswith('TAIL'))
                self.assertIn('[truncated]', text)
                self.assertNotIn('\ufffd', text)
                self.assertLessEqual(len(text.encode()), cap)
            review = runner.codex_review_exec(tmp, 15, 'uncommitted')
            self.assertTrue(review['ok'] and review['review_truncated'])
            self.assertEqual(review['review_full_chars'], 200018)
            self.assertTrue(review['review'].endswith('TAIL'))
            self.assertLessEqual(len(review['review'].encode()), cap)
            original = script
            script = original.replace('sys.stdout.buffer.write(data)',
                                      r"""sys.stdout.buffer.write(data + b'\n{"type":"turn.failed"}\n' + data)""")
            for failed in (runner.codex_exec('question', tmp, 15, progress=None),
                           runner.codex_review_exec(tmp, 15, 'uncommitted')):
                with self.subTest(field='review' if 'review' in failed else 'answer'):
                    self.assertEqual((failed['exit_code'], failed['stdout_truncated'], failed['ok']), (0, True, False))
                    self.assertFalse(failed.get('review') or failed.get('answer'))
            self.assertNotIn('turn.failed', streams['stdout'])
            script = original.replace('sys.stderr.buffer.write(data)',
                                      r"sys.stderr.buffer.write(data + b'\nsandbox: danger-full-access\n' + data)")
            refused = runner.codex_exec('question', tmp, 15)
            self.assertEqual((refused['error_kind'], refused['answer']), ('sandbox-mismatch', ''))

    def test_streaming_json_answers_and_middle_failures(self):
        with mock.patch.dict(os.environ, AI_BRIDGE_MAX_DIAG_BYTES='262144', AI_BRIDGE_MAX_ANSWER_BYTES='524288'):
            for engine, final in (
                    ('opencode', {'type': 'text', 'part': {'text': 'end'}}),
                    ('agy', {'event': 'result', 'result': {'response': 'end'}}),
                    ('claude', {'result': 'end'}), ('deepseek', {'answer': 'end'})):
                with self.subTest(engine=engine):
                    stream = runner._EngineStream(engine)
                    if engine == 'opencode':
                        stream(b'{"type":"text","text":"start"}\r\n')
                    noise = json.dumps({'type': 'reasoning', 'text': 'x' * 300000 + '\n'}).encode() + b'\r\n'
                    data = json.dumps(dict(final, trace='y' * 300000),
                                      indent=2 if engine == 'claude' else None).encode()
                    if engine != 'deepseek':
                        data = noise + data
                    for i in range(0, len(data), 4093):
                        stream(data[i:i + 4093])
                    answer = stream.finish({'stdout_truncated': True}, {'stdout': ''})
                    self.assertEqual(answer, 'startend' if engine == 'opencode' else 'end')
            stream = runner._EngineStream('opencode')
            stream(noise + b'{"type":"error"}\n' + noise + b'{"type":"result","result":"lost"}')
            self.assertEqual(stream.finish({}, {'stdout': ''}), '')
            self.assertTrue(stream.error)
            stream = runner._EngineStream('agy')
            stream(b'{"event":"text","text":"partial"}\n')
            with self.assertRaises(ValueError):
                stream.finish({}, {'stdout': ''})
            stream = runner._EngineStream('deepseek')
            prose = 'Example output\n{"error":"invalid credentials"}\n' + 'x' * 300000
            stream(prose.encode())
            self.assertEqual(stream.finish({'stdout_truncated': True}, {'stdout': ''}), prose)
            stream = runner._EngineStream('deepseek')
            stream(('\u00a0' + json.dumps({'error': 'x' * 300000}) + '\u00a0').encode())
            with self.assertRaises(ValueError):
                stream.finish({'stdout_truncated': True}, {'stdout': ''})

    def test_deepseek_whole_document_or_prose(self):
        example = '{"error":"invalid credentials"}'
        with mock.patch.dict(os.environ, clear=True), \
                mock.patch.object(runner, 'preflight_engine', return_value='fixture'), \
                mock.patch.object(runner, 'run_cli') as cli:
            for prose in ('Example\n~~~json\n' + example + '\n~~~', 'Example\n' + example, example):
                with self.subTest(length=len(prose)):
                    cli.return_value = ({'ok': True}, {'stdout': prose + '\n', 'stderr': ''})
                    result = runner.deepseek_exec('question', '.', 15)
                    self.assertEqual(result['ok'], prose != example)
                    self.assertEqual(result['answer'], prose if prose != example else '')

    def test_extended_contract_echo_preserves_real_diagnostics(self):
        contract = server.CONTRACT + 'wrapped non-loopback ' * 440 + 'timeout start listeners.'
        prompt = contract + '\nInspect the fixture'
        wrapped = contract.replace('non-loopback', 'non-\nloopback')
        cleaned = runner._strip_contract_spans(wrapped + ' invalid credentials', contracts=(contract,),
                                               preserve_newlines=True)
        self.assertEqual(cleaned, '\n' * wrapped.count('\n') + ' invalid credentials')
        payload = json.dumps({'message': contract, 'error': 'invalid credentials start listeners.'})
        self.assertEqual(json.loads(runner._strip_contract_spans(payload, contracts=(contract,))),
                         {'message': '', 'error': 'invalid credentials start listeners.'})
        observer = runner._SandboxObserver(lambda data: None, prompt_seqs=runner._prompt_token_sequences(prompt))
        observer((payload + '\n').encode())
        for output, obs in (({'stderr': payload}, None), ({}, observer)):
            self.assertEqual(runner._failure_kind('codex', {}, output, prompt, observer=obs), 'auth')

    def test_posix_environment_login_names(self):
        with mock.patch.object(pc, 'IS_WINDOWS', False), mock.patch.object(runner, 'default_path', return_value=''), \
                mock.patch.dict(os.environ, USER='spoof', LOGNAME='spoof', clear=True), \
                mock.patch.object(pc, 'current_posix_username', return_value='owner') as lookup:
            for depth, engine in ((0, None), (1, 'codex')):
                child = runner.minimal_env(depth, engine)
                self.assertEqual((child['USER'], child['LOGNAME'], child['TERM']), ('owner', 'owner', 'dumb'))
            child = runner.minimal_env(1, extra=dict(USER='worker', LOGNAME='override'))
            self.assertEqual((child['USER'], child['LOGNAME']), ('worker', 'override'))
            lookup.return_value = None
            self.assertTrue({'USER', 'LOGNAME'}.isdisjoint(runner.minimal_env(1)))

    def test_review_contract_echoes(self):
        for contract in (server.REVIEW_PRIMARY_CONTRACT, server.REVIEW_DELTA_CONTRACT):
            prompt = server.CONTRACT + '\n' + contract
            self.assertIn(contract, runner._bridge_contracts(prompt))
            for echo in (contract, textwrap.fill(contract, width=43), textwrap.fill(contract, width=9),
                         contract[:-7],
                         contract.replace('GATE: GO or', '\nGATE: GO\nor'), contract.partition(' GO or')[0] + ' GO'):
                with self.subTest(echo=echo):
                    self.assertEqual(runner._strip_contract_spans(echo), '')
                    self.assertEqual(server.jobs._review_verdict(dict(ok=True, review=echo)), 'unknown')
                    for engine in ('codex', 'claude'):
                        self.assertEqual(runner._failure_kind(engine, {}, dict(stderr=echo), prompt), 'cli-error')
                    for error, kind in (('invalid credentials', 'auth'), ('model not found', 'model-unavailable')):
                        output = dict(stderr=echo + '\n' + error)
                        self.assertEqual(runner._failure_kind('codex', {}, output, prompt), kind)

    def test_assembled_host_contract_echo(self):
        self.assertIn('Do not probe, discover or connect to external LAN hosts or devices, including through '
                      'multicast, mDNS or link-local discovery.', server.HOST_LOCAL_CONTRACT)
        self.assertIn('Do not use remote-read to authorize external LAN device discovery.', server.HOST_LOCAL_CONTRACT)
        self.assertIn('Permit canonical repository local unit/integration tests', server.HOST_LOCAL_CONTRACT)
        self.assertIn('QueryOnly mDNS', server.HOST_LOCAL_CONTRACT)
        self.assertIn('Mark only tests requiring real external LAN peers/devices skipped_env', server.HOST_LOCAL_CONTRACT)
        self.assertEqual(server.jobs.LAND_ACTIONS,
                         ('push', 'remote-deploy', 'load-test', 'physical-device', 'credentialed', 'remote-read'))
        forbidden = ('$' + '{', '}', '"', '\\', '\n')
        for contract in (server.HOST_LOCAL_CONTRACT, server.LAND_CONTRACT, server.VERIFY_CONTRACT,
                         server.RECEIPT_CONTRACT):
            self.assertFalse(any(token in contract for token in forbidden))
        for contract in (server.LAND_CONTRACT, server.VERIFY_CONTRACT):
            for reason in (None, 'detached_head'):
                with self.subTest(contract=contract[:29], reason=reason):
                    prompt = server.jobs._land_prompt(contract, 'Check fixture', [], [], '/repo', 'main',
                                                      lock_reason=reason)
                    line = prompt.partition('\n')[0]
                    self.assertIn(reason or 'lock is active', line)
                    self.assertFalse(any(token in line for token in forbidden))
                    contracts = runner._bridge_contracts(prompt)
                    wrapped = textwrap.fill(line, width=81, break_long_words=False, break_on_hyphens=False)
                    for echo in (line, wrapped, line.rsplit(' ', 4)[0]):
                        self.assertEqual(runner._strip_contract_spans(echo, contracts=contracts), '')
                        for error, kind in (('invalid credentials', 'auth'), ('request timed out', 'timeout')):
                            payload = json.dumps(dict(message=echo, error=error))
                            cleaned = runner._strip_contract_spans(payload, contracts=contracts)
                            self.assertEqual(json.loads(cleaned), dict(message='', error=error))
                            self.assertEqual(runner._failure_kind('codex', {}, dict(stderr=payload), prompt), kind)
                            self.assertEqual(runner._strip_contract_spans(echo + '\n' + error, contracts=contracts),
                                             '\n' + error)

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

    def test_agy_and_opencode_full_access_adapters_preflight_and_env(self):
        import test_bridge
        essentials = {k: os.environ[k] for k in ('SYSTEMROOT', 'WINDIR', 'COMSPEC', 'PATHEXT', 'TEMP', 'TMP')
                      if pc.IS_WINDOWS and k in os.environ}
        with tempfile.TemporaryDirectory(prefix='ai-bridge-host-adapt-') as tmp:
            root = Path(tmp).resolve()
            state = root / 'state'
            cwd = root / 'work'
            cwd.mkdir()
            env = dict(essentials, HOME=str(root), USERPROFILE=str(root), AI_BRIDGE_DEPTH='0',
                       AI_BRIDGE_ALLOW_FULL_ACCESS='1', AI_BRIDGE_STATE_DIR=str(state),
                       CUSTOM_HOST='from-operator', PYTHONDONTWRITEBYTECODE='0')
            with mock.patch.dict(os.environ, env, clear=True), mock.patch.object(runner, 'STATE', state):
                # OpenCode permission matrix: Host needs only AI_BRIDGE_ALLOW_FULL_ACCESS=1; ordinary read/write stay gated.
                with self.assertRaisesRegex(runner.BridgeError, 'AI_BRIDGE_ALLOW_OPENCODE_APP_POLICY'):
                    runner.preflight_engine('opencode', 'p', write=False)
                with self.assertRaisesRegex(runner.BridgeError, 'AI_BRIDGE_ALLOW_UNSANDBOXED_WRITE'):
                    runner.preflight_engine('opencode', 'p', write=True)
                with self.assertRaisesRegex(runner.BridgeError, 'only valid for write'):
                    runner.preflight_engine('opencode', 'p', write=False, full_access=True)
                runner.preflight_engine('opencode', 'p', write=True, full_access=True)
                with mock.patch.dict(os.environ, AI_BRIDGE_FULL_ACCESS_PASS_ENV='OPENCODE_CONFIG_CONTENT'):
                    with self.assertRaisesRegex(runner.BridgeError, 'OPENCODE_CONFIG_CONTENT'):
                        runner.preflight_engine('opencode', 'p', write=True, full_access=True)
                with self.assertRaisesRegex(runner.BridgeError, 'OPENCODE_CONFIG_CONTENT'):
                    runner.opencode_exec('p', str(cwd), 10, write=True, full_access=True,
                                         extra_env={'OPENCODE_CONFIG_CONTENT': '{}'})
                with self.assertRaisesRegex(runner.BridgeError, 'AI_BRIDGE_ALLOW_UNSANDBOXED_WRITE'):
                    runner.opencode_exec('p', str(cwd), 10, write=True, full_access=False)
                with self.assertRaisesRegex(runner.BridgeError, 'supports only'):
                    runner.preflight_engine('deepseek', 'p', write=True, full_access=True)

                # Real Python fixture for AGY full_access: stream-json stdin (>140 KiB), --no-server, Host settings, umask.
                agy_capture = root / 'agy_capture.json'
                agy_script = root / 'fake_agy'
                agy_script.write_text(
                    '#!' + sys.executable + '\n'
                    'import json, os, sys\nfrom pathlib import Path\n'
                    'args = sys.argv[1:]\n'
                    'raw_settings = args[args.index("--settings") + 1]\n'
                    'settings = json.loads(Path(raw_settings).read_text("utf-8") if os.name == "nt" else raw_settings)\n'
                    'stdin_data = sys.stdin.read()\n'
                    'mode_bits = None\n'
                    'if os.name != "nt":\n'
                    '    p = Path(os.getcwd()) / "umask_probe"\n'
                    '    p.write_text("x", encoding="utf-8")\n'
                    '    mode_bits = p.stat().st_mode & 0o777\n'
                    f'Path({str(agy_capture)!r}).write_text(json.dumps({{\n'
                    '    "args": args, "settings": settings, "stdin_len": len(stdin_data),\n'
                    '    "stdin_event": json.loads(stdin_data)["event"],\n'
                    '    "custom": os.environ.get("CUSTOM_HOST"),\n'
                    '    "pybc": os.environ.get("PYTHONDONTWRITEBYTECODE"),\n'
                    '    "depth": os.environ.get("AI_BRIDGE_DEPTH"),\n'
                    '    "mode_bits": mode_bits,\n'
                    '}), encoding="utf-8")\n'
                    'print(json.dumps({"event": "result", "result": {"status": "SUCCESS", "response": "AGY-HOST-OK"}}))\n',
                    encoding='utf-8')
                agy_script.chmod(0o755)
                agy_bin = test_bridge.fixture_cli(agy_script)
                long_prompt = '中文Host提示-' + ('a' * 144000) + '-END'
                with mock.patch.dict(os.environ, AI_BRIDGE_AGY_BIN=str(agy_bin),
                                     AI_BRIDGE_FULL_ACCESS_PASS_ENV='CUSTOM_HOST,PYTHONDONTWRITEBYTECODE'):
                    res = runner.run_engine('agy', long_prompt, str(cwd), 30, model='gemini-4-neon-high',
                                            effort='high', write=True, full_access=True,
                                            extra_env={'PYTHONDONTWRITEBYTECODE': '1'},
                                            child_umask=None if pc.IS_WINDOWS else 0o027)
                self.assertTrue(res['ok'], res)
                self.assertEqual(res['answer'], 'AGY-HOST-OK')
                cap = json.loads(agy_capture.read_text(encoding='utf-8'))
                for flag in ('--no-server', '--mode', 'auto', '--dangerously-skip-permissions',
                             '--input-format', 'stream-json', '--output-format', '--disable-slash-commands', '-p='):
                    self.assertIn(flag, cap['args'])
                self.assertNotIn('--sandbox', cap['args'])
                self.assertEqual(cap['settings'], {'agentMode': 'auto', 'permissions': {'deny': ['mcp(*)']},
                                                   'allowNonWorkspaceAccess': True, 'enableTerminalSandbox': False})
                self.assertEqual(cap['stdin_event'], 'user')
                self.assertGreater(cap['stdin_len'], 140000)
                self.assertEqual(cap['custom'], 'from-operator')
                self.assertEqual(cap['pybc'], '0')
                self.assertEqual(cap['depth'], '1')
                if not pc.IS_WINDOWS:
                    self.assertEqual(cap['mode_bits'], 0o640)

                # Real Python fixture for OpenCode full_access: stdin (>140 KiB), external_directory allow,
                # webfetch/task deny, omit-standalone, variantless model, and env precedence.
                oc_capture = root / 'oc_capture.json'
                oc_script = root / 'fake_opencode'
                oc_script.write_text(
                    '#!' + sys.executable + '\n'
                    'import json, os, sys\nfrom pathlib import Path\n'
                    'stdin_data = sys.stdin.read()\n'
                    f'Path({str(oc_capture)!r}).write_text(json.dumps({{\n'
                    '    "args": sys.argv[1:], "stdin_len": len(stdin_data),\n'
                    '    "stdin_tail": stdin_data[-16:],\n'
                    '    "config": json.loads(os.environ["OPENCODE_CONFIG_CONTENT"]),\n'
                    '    "custom": os.environ.get("CUSTOM_HOST"),\n'
                    '    "pybc": os.environ.get("PYTHONDONTWRITEBYTECODE"),\n'
                    '    "depth": os.environ.get("AI_BRIDGE_DEPTH"),\n'
                    '}), encoding="utf-8")\n'
                    'print(json.dumps({"type": "text", "part": {"type": "text", "text": "OC-HOST-OK"}}))\n',
                    encoding='utf-8')
                oc_script.chmod(0o755)
                oc_bin = test_bridge.fixture_cli(oc_script)
                with mock.patch.dict(os.environ, AI_BRIDGE_OPENCODE_BIN=str(oc_bin),
                                     AI_BRIDGE_FULL_ACCESS_PASS_ENV='CUSTOM_HOST'):
                    res = runner.run_engine('opencode', long_prompt, str(cwd), 30,
                                            model='google-ai-plan/gemini-4-neon', effort='high',
                                            write=True, full_access=True,
                                            extra_env={'PYTHONDONTWRITEBYTECODE': '1'})
                self.assertTrue(res['ok'], res)
                self.assertEqual(res['answer'], 'OC-HOST-OK')
                cap = json.loads(oc_capture.read_text(encoding='utf-8'))
                self.assertEqual(cap['args'], ['run', '--standalone', '--format', 'json', '--auto',
                                               '--model', 'google-ai-plan/gemini-4-neon#high'])
                self.assertGreater(cap['stdin_len'], 140000)
                self.assertTrue(cap['stdin_tail'].endswith('-END'))
                self.assertEqual(cap['config'], {'permission': {'external_directory': 'allow',
                                                                'webfetch': 'deny', 'task': 'deny'}, 'mcp': {}})
                self.assertEqual(cap['custom'], 'from-operator')
                self.assertEqual(cap['pybc'], '1')
                self.assertEqual(cap['depth'], '1')

                # Variantless model + AI_BRIDGE_OPENCODE_OMIT_STANDALONE + operator PYTHONDONTWRITEBYTECODE override.
                with mock.patch.dict(os.environ, AI_BRIDGE_OPENCODE_BIN=str(oc_bin),
                                     AI_BRIDGE_OPENCODE_OMIT_STANDALONE='1',
                                     AI_BRIDGE_FULL_ACCESS_PASS_ENV='PYTHONDONTWRITEBYTECODE'):
                    res2 = runner.run_engine('opencode', 'short', str(cwd), 30,
                                             model='custom/model#', effort='none',
                                             write=True, full_access=True,
                                             extra_env={'PYTHONDONTWRITEBYTECODE': '1'})
                self.assertTrue(res2['ok'], res2)
                cap2 = json.loads(oc_capture.read_text(encoding='utf-8'))
                self.assertEqual(cap2['args'], ['run', '--format', 'json', '--auto', '--model', 'custom/model'])
                self.assertEqual(cap2['pybc'], '0')

                # Multi-step OpenCode text across tool_use / step boundaries / part IDs / result preserves line boundaries.
                stream = runner._EngineStream('opencode')
                for ev in (
                    {'type': 'step_start'},
                    {'type': 'text', 'part': {'id': 'p1', 'type': 'text', 'text': 'Checking tests.'}},
                    {'type': 'tool_use', 'part': {'type': 'tool', 'tool': 'bash'}},
                    {'type': 'text', 'part': {'id': 'p1', 'type': 'text', 'text': ''}},
                    {'type': 'step_finish'},
                    {'type': 'step_start'},
                    {'type': 'text', 'part': {'id': 'p2', 'type': 'text', 'text': 'landing_status: landed\nrun_kind: verify'}},
                    {'type': 'step_finish'},
                ):
                    stream((json.dumps(ev) + '\n').encode('utf-8'))
                self.assertEqual(stream.finish({}, {'stdout': ''}),
                                 'Checking tests.\nlanding_status: landed\nrun_kind: verify')

                # Existing newline at boundary is not doubled; distinct part IDs and result events also separate lines.
                stream2 = runner._EngineStream('opencode')
                for ev in (
                    {'type': 'text', 'part': {'id': 'a', 'type': 'text', 'text': 'line1\n'}},
                    {'type': 'tool_use'},
                    {'type': 'text', 'part': {'id': 'b', 'type': 'text', 'text': 'line2'}},
                    {'type': 'text', 'part': {'id': 'c', 'type': 'text', 'text': 'line3'}},
                    {'type': 'result', 'result': 'line4'},
                ):
                    stream2((json.dumps(ev) + '\n').encode('utf-8'))
                self.assertEqual(stream2.finish({}, {'stdout': ''}), 'line1\nline2\nline3\nline4')


if __name__ == '__main__':
    unittest.main()
