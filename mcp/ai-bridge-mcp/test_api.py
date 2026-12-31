"""v2 detached MCP surface. All model entry points are test doubles."""
import io
import itertools
import json
import os
import runpy
import signal
import sys
import threading
import unittest
from unittest import mock

import jobs
import platform_compat as pc
import runner
import server
import test_bridge
import wait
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

    def test_startup_captures_operator_umask_once(self):
        for mask in (0o027, 0o077):
            with self.subTest(mask=mask), mock.patch.object(jobs, '_HOST_CHILD_UMASK', None), \
                    mock.patch.object(os, 'umask', return_value=mask) as tighten, \
                    mock.patch.object(signal, 'signal'), \
                    mock.patch.object(sys, 'argv', [server.__file__, '--mode', 'both']), \
                    mock.patch.object(sys, 'stdin', buffer=io.BytesIO()), \
                    mock.patch.object(sys, 'stdout', buffer=io.BytesIO()):
                runpy.run_path(server.__file__, run_name='__main__')
                if pc.IS_WINDOWS:
                    tighten.assert_not_called()
                    self.assertIsNone(jobs._HOST_CHILD_UMASK)
                else:
                    tighten.assert_called_once_with(0o077)
                    self.assertEqual(jobs._HOST_CHILD_UMASK, mask)

    def test_static_wait_hint(self):
        hint = jobs.wait_hint('codex')
        self.assertIn('ai-bridge-wait --job-id <job_id> --mode any', hint)
        self.assertIn('--timeout-sec N or --timeout N', hint)
        self.assertNotRegex(hint, r'--timeout(?:-sec)?\s+\d')
        self.assertIn('without cancelling the job', hint)
        self.assertIn('codex_status(wait_sec=0)', hint)
        self.assertIn('codex_cancel(job_id=<job_id>)', hint)
        self.assertNotIn('_task_', hint)

    def test_started_wait_hint_parses_with_live_limits(self):
        jid = 'a' * 32
        capped = dict(AI_BRIDGE_MAX_TIMEOUT_SEC='600')
        floor = dict(AI_BRIDGE_MIN_TIMEOUT_SEC='120')
        for mode, limits, timeout, expected in (
                (None, {}, 3600, 1800), ('unknown', {}, 3600, 1800), ('ask', {}, 3600, 1800),
                ('review', {}, 3600, 1800), ('review', capped, 3600, 600), ('ask', {}, 0.25, 0.25),
                ('task', {}, 3600, 3600), ('land', {}, 5400, 5400), ('verify', {}, 9000, 7200),
                ('land', capped, 3600, 600), ('verify', floor, 60, 120), ('task', floor, 300, 300)):
            with self.subTest(mode=mode, limits=limits, timeout=timeout), mock.patch.dict(os.environ, limits, clear=True):
                hint = jobs.wait_hint('codex', jid, timeout_sec=timeout, mode=mode)
                data = dict(engine='codex', job_id=jid, timeout_sec=timeout)
                if mode is not None:
                    data['mode'] = mode
                self.assertEqual(jobs._started(data)['wait_hint'], hint)
                command = hint.split(' (', 1)[0]
                self.assertEqual(command, f'Prefer ai-bridge-wait --job-id {jid} --mode any --timeout-sec {expected}')
                self.assertEqual(wait.parse_args(command.split()[2:]).timeout_sec, expected)

    def test_started_keeps_status_fallback_when_wait_limits_are_invalid(self):
        data = dict(engine='codex', job_id='a' * 32, timeout_sec=300)
        for mode, maximum in (('review', '60'), ('task', 'invalid')):
            with self.subTest(mode=mode, maximum=maximum), mock.patch.dict(
                    os.environ, AI_BRIDGE_MAX_TIMEOUT_SEC=maximum, AI_BRIDGE_MIN_TIMEOUT_SEC='120'):
                hint = jobs._started(dict(data, mode=mode))['wait_hint']
                self.assertNotIn('--timeout-sec', hint)
                self.assertIn('codex_status(wait_sec=90..120)', hint)

    def test_exact_surface_and_flat_schemas(self):
        shared = {'workspace_status', 'candidate_inspect', 'worktree_cleanup',
                  'worktree_prepare_patch', 'worktree_seal_patch'}
        for enabled in ('0', '1'):
            for mode in (*runner.ENGINES, 'both', 'all', 'claude,agy,claude'):
                with self.subTest(mode=mode, enabled=enabled), mock.patch.dict(os.environ, AI_BRIDGE_ALLOW_FULL_ACCESS=enabled):
                    engines = server.parse_mode(mode)
                    expected = shared | {e + '_' + suffix for e in engines
                                         for suffix in ('read', 'write', 'status', 'cancel')}
                    host = set(engines) & set(runner.FULL_ACCESS_ENGINES)
                    if enabled == '1' and host:
                        expected |= {'candidate_approve'} | {e + '_land_full_access' for e in host}
                    specs = server.tools_for(mode)
                    self.assertCountEqual([t['name'] for t in specs], expected)
                    for tool in specs:
                        option = tool['inputSchema']['properties'].get('require_managed_lock')
                        if tool['name'].endswith('_land_full_access'):
                            self.assertEqual((option['type'], option['default']), ('boolean', False))
                            self.assertNotIn('require_managed_lock', tool['inputSchema']['required'])
                        else:
                            self.assertIsNone(option)
        for engine in runner.ENGINES:
            effort = 'reasoning_effort' if engine == 'codex' else 'effort'
            options = {'title', 'timeout_sec', 'model', effort}
            fields = {
                'read': ({'kind', 'cwd'}, options | {'prompt', 'instructions', 'expected_digest',
                                                     'review_mode', 'since_snapshot', 'base', 'commit', 'uncommitted'}),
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


    def test_review_mode_presence_rules(self):
        spec = next(t for t in server.TOOLS if t['name'] == 'codex_read')
        for fields in (dict(kind='ask', prompt='q', review_mode='primary'),
                       dict(kind='review', review_mode='primary', since_snapshot='x'),
                       dict(kind='review', review_mode='delta'), dict(kind='review', review_mode='other')):
            args = dict(fields, cwd=self.cwd)
            with self.subTest(fields=fields):
                with self.assertRaises(runner.BridgeError):
                    server.validate(spec, args)
                with self.assertRaises(runner.BridgeError):
                    jobs.prepare_review('codex', args)

    def test_recursive_approval_options(self):
        spec = next(t for t in server.TOOLS if t['name'] == 'candidate_approve')
        args = dict(repo_path=self.cwd, worktree_path=self.cwd, expected_digest='sha256:' + 'a' * 64,
                    note='GO', review_job_id='1' * 32)
        item = dict(review_job_id=args['review_job_id'], finding_ref='R1', severity='p2',
                    disposition='p2_style_nitpick', rationale='keep existing style')
        server.validate(spec, dict(args, triage_overrides=[item]))
        server.validate(spec, dict(args, triage_overrides=[dict(item, severity='dismissed',
                                                                disposition='dismissed_contrived')]))
        with self.assertRaisesRegex(runner.BridgeError, 'docs_only_exempt'):
            server.validate_approval_options(dict(docs_only_exempt=True, triage_overrides=[]))
        bad = [[42], [{}], [item, dict(item, rationale='another reason')],
               [dict(item, finding_ref=str(i)) for i in range(33)],
               [dict(item, severity='p2', disposition='dismissed_contrived')]]
        for changes in (dict(foo=1), dict(review_job_id='bad'), dict(review_job_id='2' * 32),
                        dict(severity='p0'), dict(severity='p1'), dict(disposition='needs_evidence'),
                        dict(finding_ref=' '), dict(finding_ref='x' * 121), dict(rationale=''),
                        dict(rationale='  '), dict(rationale='x\n'), dict(rationale='a\x00b'),
                        dict(rationale='y' * 501)):
            bad.append([dict(item, **changes)])
        for items in bad:
            with self.subTest(items=items), self.assertRaises(runner.BridgeError):
                server.validate(spec, dict(args, triage_overrides=items))
        unique = server.tool('fixture', '', dict(rows=server.prop('array', uniqueItems=True,
            items=server.prop('object', properties=dict(flag=server.prop('boolean'), count=server.prop('integer'))))), [])
        for rows in ([dict(flag=True, count=1), dict(count=1, flag=True)], [dict(flag=1)], [dict(count=False)]):
            with self.assertRaises(runner.BridgeError):
                server.validate(unique, dict(rows=rows))

    def test_patch_modes_validated_before_dispatch(self):
        create = dict(repo_path=self.cwd)
        patch = dict(create, worktree_path=self.cwd, expected_digest='sha256:' + '1' * 64,
                     expected_resume_count=0)
        resumed = dict(patch, expected_resume_count=1, expected_latest_snapshot_oid='a' * 40)
        with mock.patch.object(jobs, 'prepare_patch') as prepare:
            for args in (dict(create, allow_extra_rework=False), dict(create, expected_resume_count=0),
                         dict(patch, branch_name='ai-bridge-x'), dict(patch, base_ref='HEAD'),
                         dict(patch, worktree_root=self.cwd), dict(patch, expected_resume_count=True),
                         dict(patch, expected_resume_count=-1), dict(patch, expected_resume_count=1),
                         dict(resumed, expected_resume_count=0), dict(resumed, expected_latest_snapshot_oid='bad'),
                         dict(create, worktree_path=self.cwd, expected_resume_count=0),
                         dict(create, worktree_path=self.cwd, expected_digest=patch['expected_digest'])):
                with self.subTest(args=args), self.assertRaises(runner.BridgeError):
                    server.execute('worktree_prepare_patch', args)
            prepare.assert_not_called()
            for args in (create, patch, resumed):
                server.execute('worktree_prepare_patch', args)
                prepare.assert_called_with(args, cancel=None)
        with self.assertRaises(runner.BridgeError):
            server.execute('worktree_seal_patch', dict(create, worktree_path=self.cwd, patch_token='a' * 64,
                                                       action='delete'))

    def test_seal_recovery_fields_are_exclusive_and_required(self):
        target = dict(repo_path=self.cwd, worktree_path=self.cwd)
        seal = dict(target, patch_token='a' * 64)
        fields = dict(expected_patch_id='b' * 32, expected_digest='sha256:' + 'c' * 64, recovery_reason='lost reply')
        recover = dict(target, action='recover', **fields)
        spec = next(t for t in server.TOOLS if t['name'] == 'worktree_seal_patch')
        self.assertCountEqual(spec['inputSchema']['required'], target)
        for args in (seal, dict(seal, action='abandon'), recover):
            server.validate(spec, args)
        invalid = [target, dict(target, action='abandon'), dict(recover, patch_token=seal['patch_token']),
                   dict(recover, recovery_reason='  '), dict(recover, recovery_reason='bad\x1b'),
                   dict(recover, recovery_reason='x' * 501), dict(recover, expected_patch_id='bad'),
                   dict(recover, expected_digest='bad')]
        for key in fields:
            invalid.append({k: v for k, v in recover.items() if k != key})
            for action in ('seal', 'abandon'):
                invalid.append(dict(seal, action=action, **{key: fields[key]}))
        with mock.patch.object(jobs, '_patch_repo', side_effect=AssertionError):
            for args in invalid:
                with self.subTest(args=args):
                    with self.assertRaises(runner.BridgeError):
                        server.validate(spec, args)
                    with self.assertRaises(runner.BridgeError):
                        jobs.seal_patch(args)

    def test_read_rejects_cross_kind_fields_by_presence_and_conflicting_targets(self):
        targets = dict(uncommitted=True, base='HEAD', commit='1234567', since_snapshot='refs/ai-bridge-snap/x/1')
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
        server.execute('codex_read', dict(ask, cwd=self.cwd, uncommitted=False))
        server.execute('codex_read', dict(review, cwd=self.cwd, base='HEAD', uncommitted=False))
        self.entry['start_ask'].assert_called_once()
        self.entry['start_review'].assert_called_once()

    @mock.patch.dict(os.environ, AI_BRIDGE_MAX_RPC_INFLIGHT='16')
    def test_runtime_limits_and_independent_rpc_pools(self):
        with mock.patch.dict(os.environ, AI_BRIDGE_MAX_RPC_INFLIGHT='１６'):
            with self.assertRaises(runner.BridgeError):
                server.max_rpc_inflight()
        with mock.patch.dict(os.environ, AI_BRIDGE_ALLOW_FULL_ACCESS='1', AI_BRIDGE_MAX_ALLOWED_PATHS='300',
                             AI_BRIDGE_MAX_TIMEOUT_SEC='8000', AI_BRIDGE_MAX_LAND_CANDIDATES='48',
                             AI_BRIDGE_MAX_READ_TIMEOUT_SEC='90', AI_BRIDGE_MAX_ASK_TIMEOUT_SEC='120',
                             AI_BRIDGE_MIN_TIMEOUT_SEC='2'):
            tools = {s['name']: s['inputSchema']['properties'] for s in server.tools_for('codex')}
            self.assertEqual(tools['codex_write']['allowed_paths']['maxItems'], 300)
            self.assertEqual(tools['codex_land_full_access']['expected_digests']['maxItems'], 48)
            self.assertEqual(tools['codex_read']['timeout_sec']['maximum'], 120)
            args = dict(repo_path=self.cwd, prompt='x', allowed_paths=['a'] * 300, timeout_sec=8000)
            server.execute('codex_write', args)
            for key, value in [('timeout_sec', 1), ('timeout_sec', 8001), ('allowed_paths', ['a'] * 301)]:
                with self.assertRaises(runner.BridgeError):
                    server.execute('codex_write', dict(args, **{key: value}))
            with self.assertRaises(runner.BridgeError):
                server.execute('codex_read', dict(kind='review', cwd=self.cwd, timeout_sec=100))
            server.execute('codex_read', dict(kind='ask', cwd=self.cwd, prompt='q', timeout_sec=100))

        bridge, sink = test_bridge.BridgeTests.handshake(self)
        release = threading.Event()
        def dispatch(rid, name):
            bridge.dispatch(dict(jsonrpc='2.0', method='tools/call', id=rid, params=dict(name=name)))
        with mock.patch.object(server, 'execute', side_effect=lambda *a: release.wait(15) and dict(ok=True)), \
                mock.patch.object(runner, 'metadata'):
            try:
                for rid in range(16):
                    dispatch(rid, 'codex_write')
                dispatch(0, 'workspace_status')
                self.assertIn(b'duplicate request id', sink.getvalue())
                for rid in range(16, 32):
                    dispatch(rid, ('codex_status', 'candidate_inspect', 'workspace_status', 'codex_cancel')[rid % 4])
                self.assertEqual(len(bridge.active), 32)
            finally:
                release.set()
                for thread in bridge.threads:
                    thread.join()
        self.assertFalse(bridge.active)

    def assert_no_dispatch(self):
        for entry in self.entry.values():
            entry.assert_not_called()


if __name__ == '__main__':
    unittest.main()
