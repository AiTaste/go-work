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


class RunnerPlatformTests(unittest.TestCase):

    def test_empty_stdin_immediate_eof(self):
        command = [sys.executable, '-I', '-c', 'import sys; print(sys.stdin.buffer.read(1) == b"")']
        env = {key: os.environ[key] for key in ('SYSTEMROOT', 'WINDIR') if key in os.environ}
        with tempfile.TemporaryDirectory() as tmp:
            result, output = runner._execute(command, tmp, 10, env)
        self.assertTrue(result['ok'], result)
        self.assertEqual(output['stdout'].strip(), 'True')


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


if __name__ == '__main__':
    unittest.main()
