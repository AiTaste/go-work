"""Dynamic resource policy and detached worker handoff with synthetic settings."""
import os
from pathlib import Path
import tempfile
import unittest
from unittest import mock

import platform_compat as pc
import runner


class ResourceProfileTests(unittest.TestCase):
    def setUp(self):
        essentials = {k: os.environ[k] for k in ('SYSTEMROOT', 'WINDIR', 'TEMP', 'TMP')
                      if pc.IS_WINDOWS and k in os.environ}
        env = mock.patch.dict(os.environ, essentials, clear=True)
        env.start()
        self.addCleanup(env.stop)


    def test_host_umask_reaches_engine_spawn_with_resource_controls(self):
        os.environ.update(AI_BRIDGE_ALLOW_FULL_ACCESS='1', AI_BRIDGE_NICE='1')
        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch.object(runner, 'STATE', Path(tmp).resolve() / 'state'), \
                mock.patch.object(runner, 'resolve_binary', return_value='fixture'), \
                mock.patch.object(pc, 'spawn_isolated_popen', side_effect=OSError('stop at spawn')) as spawn:
            for engine in runner.FULL_ACCESS_ENGINES:
                for full_access, mask in ((True, 0o027), (True, 0), (True, None), (False, None)):
                    extra = {'AI_BRIDGE_ALLOW_UNSANDBOXED_WRITE': '1'} if (engine == 'opencode' and not full_access) else {}
                    with self.subTest(engine=engine, full_access=full_access, mask=mask), \
                            mock.patch.dict(os.environ, extra):
                        with self.assertRaisesRegex(OSError, 'stop at spawn'):
                            runner.run_engine(engine, 'question', tmp, 5, write=True,
                                              full_access=full_access, child_umask=mask)
                        kwargs = spawn.call_args.kwargs
                        self.assertEqual(kwargs['nice'], 1)
                        if mask is None:
                            self.assertNotIn('umask', kwargs)
                        else:
                            self.assertEqual(kwargs['umask'], mask)

    def test_cpu_budget_rounding_and_bounds(self):
        for cpus, slots, active, balanced, low in (
                (None, None, None, 1, 1), (1, '32', None, 1, 1), (12, None, None, 6, 1),
                (47, ' 08 ', None, 16, 5), (24, '4', 8, 6, 3), (512, '1', None, 16, 8),
                (24, None, 1, 16, 8), (24, None, 2, 12, 6), (24, None, 4, 6, 3), (24, None, 8, 3, 1)):
            settings = {} if slots is None else {'AI_BRIDGE_MAX_CONCURRENT_JOBS': slots}
            with self.subTest(cpus=cpus, slots=slots, active=active), mock.patch.dict(os.environ, settings), \
                    mock.patch.object(os, 'cpu_count', return_value=cpus):
                os.environ['AI_BRIDGE_RESOURCE_PROFILE'] = 'balanced'
                self.assertEqual(runner.resource_controls(active_jobs=active), (5, balanced))
                os.environ['AI_BRIDGE_RESOURCE_PROFILE'] = 'low-impact'
                self.assertEqual(runner.resource_controls(active_jobs=active), (10, low))
        self.assertEqual(runner.resource_controls(), (None, None))
        self.assertEqual((runner.max_diag_bytes(), runner.max_answer_bytes()), (runner.MAX_OUTPUT,) * 2)
        os.environ.update(AI_BRIDGE_RESOURCE_PROFILE='balanced', AI_BRIDGE_MAX_DIAG_BYTES='262144',
                          AI_BRIDGE_MAX_ANSWER_BYTES='67108864')
        with mock.patch.object(os, 'cpu_count', return_value=12), \
                mock.patch.object(runner, 'resolve_binary', return_value='fixture'), \
                mock.patch.object(runner, 'metadata', return_value=''), \
                mock.patch.object(runner, '_execute', return_value=({'ok': True}, {'stdout': '', 'stderr': ''})) as run:
            worker = runner.minimal_env(0, active_jobs=4)
            self.assertEqual(worker['AI_BRIDGE_BUILD_JOBS'], '3')
            self.assertEqual(worker['AI_BRIDGE_MAX_ANSWER_BYTES'], '67108864')
            runner.run_cli('claude', [], os.getcwd(), 5, active_jobs=4)
            child = run.call_args.args[3]
            self.assertEqual(child['GOMAXPROCS'], '3')
            self.assertNotIn('AI_BRIDGE_MAX_DIAG_BYTES', child)
        os.environ.update(AI_BRIDGE_NICE='0', AI_BRIDGE_BUILD_JOBS='1024')
        self.assertEqual(runner.resource_controls(5), (0, 1024))
        for bad in (True, 0, -1, 1.5, 'PRIVATE'):
            with self.assertRaisesRegex(runner.BridgeError, 'active_jobs'):
                runner.resource_controls(bad)

    def test_invalid_settings_stop_before_resolution_and_do_not_echo(self):
        os.environ.update(AI_BRIDGE_RESOURCE_PROFILE='balanced', AI_BRIDGE_NICE='1', AI_BRIDGE_BUILD_JOBS='2')
        invalid_limits = ('', '262143', '67108865', ' 262144', '+262144', '２６２１４４', '9' * 5000, 'PRIVATE')
        for key, values in (
                ('AI_BRIDGE_MAX_DIAG_BYTES', invalid_limits),
                ('AI_BRIDGE_MAX_ANSWER_BYTES', invalid_limits),
                ('AI_BRIDGE_RESOURCE_PROFILE', ('', 'OFF', 'balanced ', 'low_impact', 'PRIVATE')),
                ('AI_BRIDGE_MAX_CONCURRENT_JOBS', ('', '0', '33', '+1', '１', '9' * 5000, 'PRIVATE')),
                ('AI_BRIDGE_NICE', ('20', '-1', 'PRIVATE')),
                ('AI_BRIDGE_BUILD_JOBS', ('0', '1025', 'PRIVATE'))):
            for index, value in enumerate(values):
                with self.subTest(key=key, index=index), mock.patch.dict(os.environ, {key: value}), \
                        mock.patch.object(runner, 'resolve_binary') as resolve:
                    with self.assertRaisesRegex(runner.BridgeError, key) as error:
                        runner.run_cli('claude', [], os.getcwd(), 5)
                    self.assertNotIn('PRIVATE', str(error.exception))
                    resolve.assert_not_called()
