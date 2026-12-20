"""Native bridge boundary tests plus Win32 API doubles usable on POSIX."""
import ctypes as ct
from contextlib import nullcontext
import errno
import os
from pathlib import Path
import signal
import stat
import struct
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock
import uuid

import platform_compat as pc


_BATCH_FLAGS = ['-c', 'model_reasoning_effort="high"', r'C:\Program Files (x86)\demo',
                '--settings', '{"permissions":{"deny":["mcp(*)"]}}',
                '--settings', '{"disableAllHooks":true,"sandbox":{"enabled":true}}']
_BATCH_MODELS = ('model="openai/gpt-6.1-sol"', 'model="provider/model:latest#high"')


class NativeFiles(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()


    @unittest.skipUnless(pc.IS_WINDOWS, 'NTFS junction')
    def test_native_junction(self):
        target = self.root / 'target'
        target.mkdir()
        subprocess.run([os.environ['COMSPEC'], '/d', '/c', 'mklink', '/J', 'junction', 'target'],
                       cwd=self.root, check=True, capture_output=True, timeout=10)
        junction = self.root / 'junction'
        self.assertTrue(pc.is_reparse_point(junction))
        with self.assertRaises(OSError):
            pc.open_pinned_dir(junction)
        with self.assertRaises(OSError):
            pc.ensure_private_dir(junction)
        with pc.open_pinned_dir(self.root) as pin:
            self.assertTrue(pc.inspect_directory_junction(pin, 'junction'))
            with self.assertRaises(OSError):
                pin.open_subdir('junction')
            with self.assertRaises(OSError):
                pin.read_regular_file('junction', max_bytes=1)
            with self.assertRaises(OSError):
                pin.remove_tree_entry('junction')
            (target / 'outside').write_bytes(b'intact')
            pin.unbind_directory_junction('junction')
        self.assertFalse(os.path.lexists(junction))
        self.assertEqual((target / 'outside').read_bytes(), b'intact')


class WindowsLogic(unittest.TestCase):
    HANDLE = 0x123456789 if ct.sizeof(ct.c_void_p) == 8 else 0x1234567


    def setUp(self):
        self.kernel, self.security = mock.Mock(), mock.Mock()
        self.kernel.CloseHandle.return_value = 1
        self.kernel.GetLongPathNameW.side_effect = self._expand_path
        self.error = mock.Mock(return_value=5)
        for patch in (mock.patch.object(pc, 'IS_WINDOWS', True),
                      mock.patch.object(pc, '_kernel', self.kernel),
                      mock.patch.object(pc, '_security', self.security),
                      mock.patch.object(pc, '_error', self.error),
                      mock.patch.object(ct, 'WinError', side_effect=lambda code: OSError(code, 'Win32'), create=True)):
            patch.start()
            self.addCleanup(patch.stop)

    @staticmethod
    def _expand_path(path, buf, size):
        expanded = path.replace('LONGDI~1', 'longdirectory')
        if size <= len(expanded):
            return len(expanded) + 1
        buf.value = expanded
        return len(expanded)

    def test_environment(self):
        home = Path('profile')
        env = {'LocalAppData': 'local', 'SystemRoot': r'C:\Windows', 'Temp': 't',
               'HTTP_PROXY': 'a', 'https_proxy': 'b', 'All_Proxy': 'c', 'no_proxy': 'd'}
        self.assertEqual(pc.windows_essential_env(dict(env, IGNORED='x', PATH='z')), env)
        self.assertEqual(pc.default_state_dir(env, home), Path('local') / 'ai-bridge-mcp/v1.11')
        self.assertEqual(pc.default_state_dir({}, home), home / 'AppData/Local/ai-bridge-mcp/v1.11')
        self.assertEqual(pc.default_state_dir(dict(env, ai_bridge_state_dir='exact'), home), Path('exact') / 'v1.11')
        with mock.patch.object(os.path, 'isdir', return_value=True):
            paths = pc.default_system_path(r'C:\Work', dict(env, **{'ProgramFiles(x86)': r'c:\program files'}))
        dirs = paths.split(';')
        self.assertIn(r'C:\Windows\System32', dirs)
        self.assertIn(r'C:\Program Files\Git\cmd', dirs)
        self.assertIn(r'C:\Work\.local\bin', dirs)
        self.assertEqual(len(dirs), len(set(map(str.lower, dirs))))
        self.assertTrue(all(map(pc.is_abs_path, dirs)))


    @staticmethod
    def _file_info(attributes):
        def populate(handle, info):
            info._obj.attributes = attributes
            info._obj.volume = 4
            info._obj.index_low = 21
            return 1
        return populate

    def _inspect(self, target=r'\??\C:\missing', *, tag=0xA0000003, attrs=0x410, tag_attrs=0x410,
                 file_type=1, final=r'\\?\C:\root\link', payload=None, returned=None, ok=True,
                 unbind=False, lingering=False, replaced=False, moved=False):
        self.kernel.reset_mock()
        self.kernel.CreateFileW.return_value = self.HANDLE
        self.kernel.GetFileType.return_value = file_type
        self.kernel.GetFileInformationByHandle.side_effect = self._file_info(attrs)

        def attribute_tag(handle, kind, buf, size):
            self.assertEqual((handle, kind, size, ct.sizeof(buf._obj)), (self.HANDLE, 9, 8, 8))
            buf._obj.attributes, buf._obj.reparse_tag = tag_attrs, tag
            return 1

        def reparse(handle, code, arg, count, buf, size, out, overlapped):
            self.assertEqual((handle, code, arg, count, size, overlapped),
                             (self.HANDLE, 0x900A8, None, 0, 16384, None))
            self.assertEqual(ct.sizeof(out._obj), 4)
            data = payload
            if data is None:
                raw = target.encode('utf-16-le')
                data = struct.pack('<I6H', 0xA0000003, 12 + len(raw), 0, 2, len(raw), 0, 0) + b'\0\0' + raw + b'\0\0'
            buf[:len(data)] = data
            out._obj.value = len(data) if returned is None else returned
            return ok

        self.kernel.GetFileInformationByHandleEx.side_effect = attribute_tag
        self.kernel.DeviceIoControl.side_effect = reparse
        pin = pc.PinnedDir(handle=10, final_path=r'\\?\C:\root')
        with pin, mock.patch.object(pin, '_verify_parent') as verify, \
                mock.patch.object(pc, '_final_path', return_value=final) as resolve:
            try:
                if unbind:
                    if replaced:
                        verify.side_effect = [None, None, PermissionError('replaced')]
                    if moved:
                        resolve.side_effect = [final, r'\\?\C:\root\moved']

                    def after_close(name):
                        self.kernel.CloseHandle.assert_called_once_with(self.HANDLE)
                        if not lingering:
                            raise FileNotFoundError

                    with mock.patch.object(pin, 'lstat', side_effect=after_close) as check:
                        pin.unbind_directory_junction('link')
                        check.assert_called_once_with('link')
                    return
                result = pc.inspect_directory_junction(pin, 'link')
                if result:
                    self.assertEqual(verify.call_count, 2)
                return result
            finally:
                self.kernel.CreateFileW.assert_called_once_with(
                    r'\\?\C:\root\link', 0x10080 if unbind else 0x80, 3 if unbind else 7,
                    None, 3, 0x02200000, None)
                self.kernel.CloseHandle.assert_called_once_with(self.HANDLE)

    def test_unbind_only_writable_local_junction_by_handle(self):
        self._inspect(unbind=True)
        disposition = self.kernel.SetFileInformationByHandle
        disposition.assert_called_once()
        handle, kind, pointer, size = disposition.call_args.args
        self.assertEqual((handle, kind, pointer._obj.value, size), (self.HANDLE, 4, 1, 4))
        with self.assertRaisesRegex(OSError, 'still present'):
            self._inspect(unbind=True, lingering=True)
        for invalid in (dict(attrs=0x411), dict(tag_attrs=0x411), dict(attrs=0x400), dict(attrs=0x10),
                        dict(target='\\??\\Volume{123}\\'), dict(target=r'\??\UNC\host\share'),
                        dict(tag=0xA000000C), dict(tag=0x8000001B), dict(tag=123), dict(file_type=2),
                        dict(replaced=True), dict(moved=True), dict(final=r'\\?\C:\other\link')):
            with self.subTest(invalid=invalid), self.assertRaises(PermissionError):
                self._inspect(unbind=True, **invalid)
            disposition.assert_not_called()
            self.kernel.SetFileAttributesW.assert_not_called()


    def test_dead_leader_job_termination_still_verifies_exit(self):
        self.kernel.OpenProcess.return_value = 0
        self.error.return_value = 87
        for after, expected in ((('dead', []), 'dead'), (('alive', [456]), 'unknown')):
            with self.subTest(after=after), \
                    mock.patch.object(pc, 'query_job_object_pids', side_effect=[('alive', [456]), after]) as query, \
                    mock.patch.object(pc, 'terminate_job_object') as terminate, \
                    mock.patch.object(pc, '_wait_tree', side_effect=lambda probe, seconds: probe()) as wait:
                result = pc.settle_process_tree(123, job_handle=self.HANDLE, grace_sec=7)
                self.assertEqual(result, expected)
                terminate.assert_called_once_with(self.HANDLE)
                self.assertEqual(query.call_args_list, [mock.call(self.HANDLE)] * 2)
                wait.assert_called_once_with(mock.ANY, 2)
                self.kernel.GenerateConsoleCtrlEvent.assert_not_called()


if __name__ == '__main__':
    unittest.main()
