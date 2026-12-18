"""Static resource policy and detached worker handoff with synthetic settings."""
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

import jobs
import platform_compat as pc
import runner


class ResourceProfileTests(unittest.TestCase):
    def setUp(self):
        essentials = {k: os.environ[k] for k in ('SYSTEMROOT', 'WINDIR', 'TEMP', 'TMP')
                      if pc.IS_WINDOWS and k in os.environ}
        env = mock.patch.dict(os.environ, essentials, clear=True)
        env.start()
        self.addCleanup(env.stop)

    def test_off_keeps_defaults_and_explicit_limits(self):
        for settings in ({}, {'AI_BRIDGE_RESOURCE_PROFILE': 'off'}):
            with self.subTest(settings=settings), mock.patch.dict(os.environ, settings), \
                    mock.patch.object(os, 'cpu_count', side_effect=AssertionError):
                self.assertEqual(runner.resource_controls(), (None, None))
                os.environ.update(AI_BRIDGE_NICE='0', AI_BRIDGE_BUILD_JOBS='1024')
                self.assertEqual(runner.resource_controls(), (0, 1024))

    def test_cpu_budget_rounding_and_bounds(self):
        for cpus, slots, balanced, low in (
                (None, None, 1, 1), (1, '32', 1, 1), (12, None, 1, 1), (47, None, 5, 2),
                (48, ' 08 ', 6, 3), (24, '4', 6, 3), (512, '1', 8, 4)):
            settings = {} if slots is None else {'AI_BRIDGE_MAX_CONCURRENT_JOBS': slots}
            with self.subTest(cpus=cpus, slots=slots), mock.patch.dict(os.environ, settings), \
                    mock.patch.object(os, 'cpu_count', return_value=cpus):
                os.environ['AI_BRIDGE_RESOURCE_PROFILE'] = 'balanced'
                self.assertEqual(runner.resource_controls(), (5, balanced))
                os.environ['AI_BRIDGE_RESOURCE_PROFILE'] = 'low-impact'
                self.assertEqual(runner.resource_controls(), (10, low))

    def test_independent_overrides(self):
        for profile, nice, jobs_count in (('balanced', 5, 4), ('low-impact', 10, 2)):
            with self.subTest(profile=profile), mock.patch.dict(os.environ, AI_BRIDGE_RESOURCE_PROFILE=profile), \
                    mock.patch.object(os, 'cpu_count', return_value=32):
                with mock.patch.dict(os.environ, AI_BRIDGE_NICE='00'):
                    self.assertEqual(runner.resource_controls(), (0, jobs_count))
                with mock.patch.dict(os.environ, AI_BRIDGE_BUILD_JOBS='01024'):
                    self.assertEqual(runner.resource_controls(), (nice, 1024))
                    os.environ['AI_BRIDGE_NICE'] = '19'
                    self.assertEqual(runner.resource_controls(), (19, 1024))

    def test_invalid_settings_stop_before_resolution_and_do_not_echo(self):
        os.environ.update(AI_BRIDGE_RESOURCE_PROFILE='balanced', AI_BRIDGE_NICE='1', AI_BRIDGE_BUILD_JOBS='2')
        for key, values in (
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

    def test_worker_to_engine_propagation_and_isolation(self):
        build = ('GOMAXPROCS', 'CARGO_BUILD_JOBS', 'CMAKE_BUILD_PARALLEL_LEVEL', 'RAYON_NUM_THREADS')
        controls = {'AI_BRIDGE_RESOURCE_PROFILE', 'AI_BRIDGE_MAX_CONCURRENT_JOBS',
                    'AI_BRIDGE_NICE', 'AI_BRIDGE_BUILD_JOBS'}
        os.environ.update(PATH=os.defpath, AI_BRIDGE_MAX_CONCURRENT_JOBS='4',
                          AI_BRIDGE_ALLOW_FULL_ACCESS='1', AI_BRIDGE_FULL_ACCESS_PASS_ENV='MAKEFLAGS,GOMAXPROCS',
                          MAKEFLAGS='private', GOMAXPROCS='77', UNRELATED='private')
        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch.object(runner, 'STATE', Path(tmp).resolve() / 'state'), \
                mock.patch.object(runner, 'resolve_binary', return_value=sys.executable), \
                mock.patch.object(os, 'cpu_count', return_value=24):
            for profile, override, nice, count in (
                    ('balanced', {}, 5, '6'), ('low-impact', {}, 10, '3'),
                    ('low-impact', {'AI_BRIDGE_NICE': '0'}, 0, '3'),
                    ('balanced', {'AI_BRIDGE_BUILD_JOBS': '12'}, 5, '12')):
                with self.subTest(profile=profile, override=override), \
                        mock.patch.dict(os.environ, override, AI_BRIDGE_RESOURCE_PROFILE=profile):
                    worker = jobs.worker_env('claude')
                    self.assertNotIn('UNRELATED', worker)
                    for full in (False, True):
                        with mock.patch.dict(os.environ, worker, clear=True), \
                                mock.patch.object(runner, '_execute', return_value=(
                                    {'ok': True}, {'stdout': '{"result":"ok"}', 'stderr': ''})) as run:
                            result = runner.run_engine('claude', 'fixture', tmp, 5, write=full, full_access=full)
                            self.assertTrue(result['ok'])
                        env = run.call_args.args[3]
                        self.assertEqual(run.call_args.kwargs.get('nice', 0), nice)
                        self.assertEqual([env[key] for key in build], [count] * len(build))
                        self.assertEqual(env['AI_BRIDGE_DEPTH'], '1')
                        self.assertEqual(env['GIT_TERMINAL_PROMPT'], '0')
                        self.assertEqual(env['SSH_ASKPASS_REQUIRE'], 'never')
                        self.assertTrue((controls | {'MAKEFLAGS', 'UNRELATED'}).isdisjoint(env))
                        self.assertEqual('--restricted' in run.call_args.args[0], not full)
                    self.assertEqual(os.environ['GOMAXPROCS'], '77')
