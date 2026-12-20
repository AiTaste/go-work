"""v1.11 detached MCP surface. All model entry points are test doubles."""
import io
import itertools
import json
import os
import threading
import unittest
from unittest import mock

import jobs
import platform_compat as pc
import runner
import server
import test_bridge
import worktree


class ApiTests(unittest.TestCase):
    tearDown = test_bridge.BridgeTests.tearDown

    def setUp(self):
        test_bridge.BridgeTests.setUp(self)
        self.cwd = str(self.root)
        os.environ.update(AI_BRIDGE_ALLOW_OPENCODE_APP_POLICY='1', AI_BRIDGE_ALLOW_UNSANDBOXED_WRITE='1',
                          AI_BRIDGE_DEEPSEEK_READONLY_PROFILE='fixture-ro', AI_BRIDGE_DEEPSEEK_WRITE_PROFILE='fixture-rw')
        self.entry = {}
        for name in ('start_ask', 'start_review', 'start', 'status', 'cancel', 'start_land'):
            patch = mock.patch.object(jobs, name)
            self.entry[name] = patch.start()
            self.addCleanup(patch.stop)

    def test_exact_surface_and_flat_schemas(self):
        shared = {'workspace_status', 'candidate_inspect', 'worktree_cleanup'}
        for enabled in ('0', '1'):
            for mode in (*runner.ENGINES, 'both', 'all', 'claude,agy,claude'):
                with self.subTest(mode=mode, enabled=enabled), mock.patch.dict(os.environ, AI_BRIDGE_ALLOW_FULL_ACCESS=enabled):
                    engines = server.parse_mode(mode)
                    expected = shared | {e + '_' + suffix for e in engines
                                         for suffix in ('read', 'write', 'status', 'cancel')}
                    host = set(engines) & {'codex', 'claude'}
                    if enabled == '1' and host:
                        expected |= {'candidate_approve'} | {e + '_land_full_access' for e in host}
                    specs = server.tools_for(mode)
                    self.assertCountEqual([t['name'] for t in specs], expected)
        for engine in runner.ENGINES:
            effort = 'reasoning_effort' if engine == 'codex' else 'effort'
            options = {'title', 'timeout_sec', 'model', effort}
            fields = {
                'read': ({'kind', 'cwd'}, options | {'prompt', 'instructions', 'expected_digest',
                                                     'since_snapshot', 'base', 'commit', 'uncommitted'}),
                'write': ({'prompt', 'repo_path'}, options | {'base_ref', 'branch_name', 'worktree_root',
                          'resume_worktree', 'expected_digest', 'allowed_paths', 'keep_worktree',
                          'allow_extra_rework', 'extra_rework_reason'}),
                'status': ({'job_id'}, {'wait_sec'}),
                'cancel': ({'job_id'}, {'graceful', 'drain_sec'}),
            }
            for action, (required, optional) in fields.items():
                spec = next(s for s in server.tools_for(engine) if s['name'] == engine + '_' + action)
                schema = spec['inputSchema']
                self.assertEqual(set(schema), {'type', 'properties', 'required', 'additionalProperties'})
                self.assertIs(schema['additionalProperties'], False)
                self.assertCountEqual(schema['required'], required)
                props = schema['properties']
                self.assertEqual(set(props), required | optional)
                self.assertIs(spec['annotations']['readOnlyHint'], action in ('read', 'status'))
                if action == 'read':
                    self.assertCountEqual(props['kind']['enum'], ['ask', 'review'])
                    self.assertNotIn('default', props['timeout_sec'])
                    self.assertEqual(props['timeout_sec']['maximum'], 1800)
                    for seconds in (300, 900, 1200, 1800):
                        self.assertIn(str(seconds), props['timeout_sec']['description'])
                if action in ('read', 'write'):
                    self.assertEqual((props['model']['default'], props[effort]['default']), runner.selection(engine))
                    self.assertIn(engine + '_cancel', spec['description'])

    def test_read_write_forward_exact_arguments_and_contract(self):
        for engine in runner.ENGINES:
            effort = 'reasoning_effort' if engine == 'codex' else 'effort'
            options = dict(model='fixture-model', title='fixture title', **{effort: 'low'})
            ask = dict(prompt='  inspect only  ', cwd=self.cwd)
            review = dict(cwd=self.cwd, instructions='', expected_digest='sha256:' + 'a' * 64)
            write = dict(prompt='edit', repo_path=self.cwd)
            cases = [('ask', ask), ('ask', dict(ask, timeout_sec=900, **options)), ('review', dict(cwd=self.cwd)),
                     ('task', write), ('task', dict(write, timeout_sec=7200, allowed_paths=['src'], **options))]
            for target in (dict(uncommitted=False), dict(uncommitted=True), dict(base='HEAD'),
                           dict(commit='a' * 40), dict(since_snapshot='refs/ai-bridge-snap/fixture/1')):
                cases.append(('review', dict(review, timeout_sec=1800, **target, **options)))
            for mode, args in cases:
                with self.subTest(engine=engine, mode=mode, args=args):
                    start = self.entry['start' if mode == 'task' else 'start_' + mode]
                    receipt = dict(ok=True, job_id='a' * 32, mode=mode, engine=engine, status='running', wait_hint='wait')
                    start.return_value = receipt
                    request = args.copy() if mode == 'task' else dict(args, kind=mode)
                    original = request.copy()
                    result = server.execute(engine + ('_write' if mode == 'task' else '_read'), request)
                    self.assertIs(result, receipt)
                    self.assertEqual(request, original)
                    start.assert_called_once_with(engine, args, server.CONTRACT)
                    start.reset_mock()
        for entry in self.entry.values():
            entry.assert_not_called()

    def test_read_rejects_cross_kind_fields_by_presence_and_conflicting_targets(self):
        targets = dict(uncommitted=False, base='HEAD', commit='1234567', since_snapshot='refs/ai-bridge-snap/x/1')
        ask = dict(kind='ask', prompt='q')
        review = dict(kind='review')
        bad = [{}, dict(prompt='legacy'), dict(kind='task'), dict(kind=None), dict(kind='ask'),
               dict(ask, prompt=' '), dict(ask, prompt=''), dict(ask, prompt=None), dict(ask, timeout_sec=900.01),
               dict(review, timeout_sec=1800.01), dict(review, prompt='q'), dict(review, prompt=''),
               dict(review, uncommitted=0), dict(review, instructions=None), dict(review, base='-bad'),
               dict(review, commit='notsha1'), dict(review, expected_digest='bad'), dict(review, since_snapshot='')]
        for key, value in dict(targets, instructions='', expected_digest='sha256:' + '0' * 64).items():
            bad.append(dict(ask, **{key: value}))
        for pair in itertools.combinations(targets.items(), 2):
            bad.append(dict(review, **dict(pair)))
        for engine in runner.ENGINES:
            for args in bad:
                with self.subTest(engine=engine, args=args), self.assertRaises(runner.BridgeError):
                    server.execute(engine + '_read', dict(args, cwd=self.cwd))
            for args in (ask, review):
                with self.assertRaises(runner.BridgeError):
                    server.execute(engine + '_read', args)
        self.assert_no_dispatch()

    def assert_no_dispatch(self):
        for entry in self.entry.values():
            entry.assert_not_called()

    def test_preflight_before_dispatch(self):
        for engine in runner.ENGINES:
            effort = 'reasoning_effort' if engine == 'codex' else 'effort'
            wrong = 'effort' if engine == 'codex' else 'reasoning_effort'
            for suffix, args in (('_read', dict(kind='ask', cwd=self.cwd, prompt='q')),
                                 ('_read', dict(kind='review', cwd=self.cwd)),
                                 ('_write', dict(repo_path=self.cwd, prompt='edit'))):
                name = engine + suffix
                invalid = [{wrong: 'low'}, {effort: 'bogus'}, dict(model='a..b'), dict(title='x' * 201),
                           dict(extra_env={}), dict(timeout_sec=7201), dict(timeout_sec=0), dict(timeout_sec=True),
                           dict(timeout_sec=float('nan')), dict(timeout_sec=float('inf'))]
                if suffix == '_write':
                    invalid.extend((dict(kind='task'), dict(resume_worktree=self.cwd), dict(instructions='')))
                if engine == 'opencode':
                    invalid.append(dict(model='provider/model#low', effort='high'))
                for extra in invalid:
                    with self.subTest(name=name, extra=extra), self.assertRaises(runner.BridgeError):
                        server.execute(name, dict(args, **extra))
                prefix = 'AI_BRIDGE_' + engine.upper()
                for key in ('AI_BRIDGE_NICE', 'AI_BRIDGE_BUILD_JOBS', prefix + '_MODEL', prefix + '_EFFORT'):
                    with mock.patch.dict(os.environ, {key: 'bad value'}), self.assertRaises(runner.BridgeError):
                        server.execute(name, args)
                if engine == 'opencode':
                    gate = 'AI_BRIDGE_ALLOW_UNSANDBOXED_WRITE' if suffix == '_write' else 'AI_BRIDGE_ALLOW_OPENCODE_APP_POLICY'
                    with mock.patch.dict(os.environ, {gate: 'true'}), self.assertRaisesRegex(runner.BridgeError, gate):
                        server.execute(name, args)
                if engine == 'deepseek':
                    gate = prefix + ('_WRITE_PROFILE' if suffix == '_write' else '_READONLY_PROFILE')
                    with mock.patch.dict(os.environ, {gate: '--bad'}), self.assertRaisesRegex(runner.BridgeError, gate):
                        server.execute(name, args)
                    field = 'instructions' if args.get('kind') == 'review' else 'prompt'
                    for text in ('x' * 30001, '\U0001f310' * 15000, '"' * 15000):
                        with self.subTest(name=name, kind=args.get('kind'), char=text[0]), \
                                mock.patch.object(pc, 'IS_WINDOWS', True), self.assertRaisesRegex(runner.BridgeError, 'Windows'):
                            server.execute(name, dict(args, **{field: text}))
        self.assert_no_dispatch()

    def test_land_and_verify_preserve_contract_and_require_opt_in(self):
        for engine in ('codex', 'claude'):
            name = engine + '_land_full_access'
            for run_kind, contract in (('landing', server.LAND_CONTRACT), ('verify', server.VERIFY_CONTRACT)):
                args = dict(run_kind=run_kind, prompt='fixture', repo_path=self.cwd)
                with self.assertRaises(runner.BridgeError):
                    server.execute(name, args)
                self.assert_no_dispatch()
                with mock.patch.dict(os.environ, AI_BRIDGE_ALLOW_FULL_ACCESS='1'):
                    result = server.execute(name, args)
                    self.assertIs(result, self.entry['start_land'].return_value)
                    self.entry['start_land'].assert_called_once_with(engine, args, contract)
                    self.entry['start_land'].reset_mock()

    def test_status_cancel_pass_owner_defaults_and_request_event(self):
        jid, event = 'c' * 32, threading.Event()
        for engine in runner.ENGINES:
            for extra, wait in (({}, 0), ({'wait_sec': 120}, 120)):
                server.execute(engine + '_status', dict(job_id=jid, **extra), event)
                self.entry['status'].assert_called_once_with(jid, wait, engine, event)
                self.entry['status'].reset_mock()
            for extra, graceful, drain in (({}, False, 30), (dict(graceful=True, drain_sec=0), True, 0)):
                server.execute(engine + '_cancel', dict(job_id=jid, **extra))
                self.entry['cancel'].assert_called_once_with(jid, engine, graceful=graceful, drain_sec=drain)
                self.entry['cancel'].reset_mock()
            for action in ('_status', '_cancel'):
                with self.assertRaises(runner.BridgeError):
                    server.execute(engine + action, dict(job_id=jid, engine='other'))
        self.assert_no_dispatch()

    def test_legacy_names_rejected_before_dispatch(self):
        sink = io.BytesIO()
        bridge = server.Server('all', server.Transport(io.BytesIO(), sink))
        bridge.ready = True
        names = [engine + '_' + action for engine in runner.ENGINES for action in
                 ('ask', 'review', 'review_start', 'task', 'task_start', 'task_status', 'task_cancel')]
        names.append('codex_worktree_cleanup')
        with mock.patch.object(worktree, 'cleanup') as cleanup, mock.patch.object(runner, 'run_engine') as run:
            for rid, name in enumerate(names):
                with self.subTest(name=name), self.assertRaisesRegex(runner.BridgeError, 'unknown tool'):
                    server.execute(name, {})
                bridge.dispatch(dict(jsonrpc='2.0', id=rid, method='tools/call', params=dict(name=name)))
            cleanup.assert_not_called()
            run.assert_not_called()
        self.assertFalse(bridge.threads)
        replies = [json.loads(line) for line in sink.getvalue().splitlines()]
        self.assertEqual([r['id'] for r in replies], list(range(len(names))))
        for reply in replies:
            self.assertEqual(reply['error']['code'], -32602)
            self.assertIn('1.13.0', reply['error']['message'])
        self.assert_no_dispatch()

    def test_wire_rejects_invalid_read_even_without_tools_list(self):
        bridge, sink = test_bridge.BridgeTests.handshake(self, 'codex')
        args = dict(kind='ask', prompt='private', cwd=self.cwd, uncommitted=False)
        with mock.patch.object(runner, 'metadata'):
            bridge.dispatch(dict(jsonrpc='2.0', id=2, method='tools/call',
                                 params=dict(name='codex_read', arguments=args)))
            for thread in bridge.threads:
                thread.join(2)
                self.assertFalse(thread.is_alive())
        result = json.loads(sink.getvalue().splitlines()[-1])['result']
        self.assertTrue(result['isError'])
        self.assertNotIn('private', result['content'][0]['text'])
        self.assert_no_dispatch()

    def test_metadata_omits_prompt_answer_and_raw_output(self):
        bridge, sink = test_bridge.BridgeTests.handshake(self, 'codex')
        self.entry['status'].return_value = dict(ok=True, answer='private answer', stdout='raw output')
        self.entry['start_ask'].return_value = dict(ok=True, job_id='a' * 32)
        with mock.patch.object(runner, 'metadata') as metadata:
            bridge.call(2, 'codex_read', dict(kind='ask', cwd=self.cwd, prompt='private prompt'), threading.Event())
            bridge.call(3, 'codex_status', dict(job_id='a' * 32), threading.Event())
        self.assertIn(b'private answer', sink.getvalue())
        self.assertEqual([call.args[0] for call in metadata.call_args_list].count('mcp-call'), 2)
        for secret in ('private prompt', 'private answer', 'raw output'):
            self.assertNotIn(secret, str(metadata.call_args_list))


if __name__ == '__main__':
    unittest.main()
