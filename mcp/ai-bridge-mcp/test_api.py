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


if __name__ == '__main__':
    unittest.main()
