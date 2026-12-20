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
