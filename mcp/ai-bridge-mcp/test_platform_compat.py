"""Native bridge boundary tests plus Win32 API doubles usable on POSIX."""
import ctypes as ct
from contextlib import ExitStack, nullcontext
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
import worktree as wt


_BATCH_FLAGS = ['-c', 'model_reasoning_effort="high"', r'C:\Program Files (x86)\demo',
                '--settings', '{"permissions":{"deny":["mcp(*)"]}}',
                '--settings', '{"disableAllHooks":true,"sandbox":{"enabled":true}}']
_BATCH_MODELS = ('model="openai/gpt-6.1-sol"', 'model="provider/model:latest#high"')


class UsernameTests(unittest.TestCase):
    @unittest.skipIf(pc.IS_WINDOWS, 'requires POSIX account database')
    def test_native_uid(self):
        import pwd
        self.assertEqual(pc.current_posix_username(), pwd.getpwuid(os.getuid()).pw_name)

    def test_missing_or_invalid_account(self):
        with mock.patch.object(pc, 'IS_WINDOWS', True):
            self.assertIsNone(pc.current_posix_username())
        database = mock.Mock()
        with mock.patch.object(pc, 'IS_WINDOWS', False), mock.patch.dict(sys.modules, pwd=database), \
                mock.patch.object(os, 'getuid', return_value=123, create=True):
            with mock.patch.object(os, 'getuid', None):
                self.assertIsNone(pc.current_posix_username())
            with mock.patch.dict(sys.modules, pwd=None):
                self.assertIsNone(pc.current_posix_username())
            for name in ('', None, 123, 'a\0b', 'a\nb', 'a\rb', 'a\tb', 'a\x7fb'):
                database.getpwuid.return_value.pw_name = name
                self.assertIsNone(pc.current_posix_username())
            for error in (KeyError, OSError):
                database.getpwuid.side_effect = error
                self.assertIsNone(pc.current_posix_username())


class BridgePathTests(unittest.TestCase):
    def test_selection_counts_and_redaction(self):
        absolute = r'C:\private\bin' if pc.IS_WINDOWS else '/private/bin'
        mixed = os.pathsep.join(('', absolute, 'relative', '', absolute, '.'))
        self.assertEqual(pc.sanitize_path_entries(mixed), (os.pathsep.join([absolute] * 2), 2, 2))
        invalid = os.pathsep.join(('private-relative', '', '.'))
        cases = (
            (dict(AI_BRIDGE_PATH=mixed, PATH=absolute), 'AI_BRIDGE_PATH', True, 2, 2, False),
            (dict(AI_BRIDGE_PATH=invalid, PATH=absolute), 'AI_BRIDGE_PATH', True, 0, 2, True),
            (dict(AI_BRIDGE_PATH='', PATH=mixed), 'PATH', False, 2, 2, False),
            (dict(PATH=absolute), 'PATH', False, 1, 0, False),
            (dict(PATH=invalid), 'default_system_path', False, 0, 2, False),
            ({}, 'default_system_path', False, 0, 0, False),
        )
        with mock.patch.object(pc, 'default_system_path', side_effect=AssertionError):
            for env, source, explicit, valid, rejected, fails in cases:
                with self.subTest(env=env):
                    self.assertEqual(pc.inspect_bridge_path(env), dict(
                        source=source, explicit_env=explicit, valid_dir_count=valid,
                        invalid_entry_count=rejected, would_fail=fails,
                        full_access_override_note='Explicit full-access environment forwarding may override child PATH.'))

    def test_windows_unc_is_counted_without_lookup(self):
        unc = r'\\server\share\bin'
        local = r'C:\private\bin'
        with mock.patch.object(pc, 'IS_WINDOWS', True), mock.patch.object(os, 'pathsep', ';'), \
                mock.patch.object(os, 'stat', side_effect=AssertionError), \
                mock.patch.object(os.path, 'isdir', side_effect=AssertionError):
            self.assertTrue(pc.is_abs_path(unc))
            self.assertFalse(pc.is_local_absolute_path(unc))
            self.assertEqual(pc.sanitize_path_entries('|'.join((unc, '', 'bin', local)), sep='|'),
                             (unc + '|' + local, 2, 1))
            env = dict(Ai_Bridge_Path=unc, Path='relative')
            report = pc.inspect_bridge_path(env)
            self.assertEqual(report['source'], 'AI_BRIDGE_PATH')
            self.assertEqual(report['valid_dir_count'], 1)
            self.assertFalse(report['would_fail'])
            self.assertNotIn('server', str(report))
            with mock.patch.object(os, 'environ', dict(Path=local)):
                self.assertEqual(pc.inspect_bridge_path()['source'], 'PATH')


class SpawnUmaskTests(unittest.TestCase):
    def test_invalid_umask_rejected_before_platform_dispatch(self):
        for windows in (False, True):
            for mask in (True, -1, 0o1000, '022', 1.0):
                with self.subTest(windows=windows, mask=mask), mock.patch.object(pc, 'IS_WINDOWS', windows), \
                        self.assertRaisesRegex(ValueError, '^invalid umask$'):
                    pc.spawn_isolated_popen(['fixture'], cwd=None, env={}, stdin=None, stdout=None,
                                            stderr=None, umask=mask)

    @unittest.skipIf(pc.IS_WINDOWS, 'POSIX umask')
    def test_child_umask_with_and_without_nice(self):
        script = """
import os, sys
open(sys.argv[1], 'x').close()
print(os.umask(0o077), os.getenv('TEST_NICE', '0'))
"""
        # Some sandboxes deny even positive nice adjustments. Keep the real exec handshake.
        helper = """
import os
def try_nice(adjustment, nice=os.nice):
    os.environ['TEST_NICE'] = str(adjustment)
    try:
        return nice(adjustment)
    except PermissionError:
        pass
os.nice = try_nice
""" + pc._NICE_EXEC
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(pc, '_NICE_EXEC', helper):
            original = os.umask(0o077)
            try:
                for nice in (0, 1):
                    for mask in (0o022, 0o077, None):
                        with self.subTest(nice=nice, mask=mask):
                            path = Path(tmp) / f'child-{nice}-{mask}'
                            with mock.patch.object(os, 'umask', wraps=os.umask) as parent_umask:
                                proc, _ = pc.spawn_isolated_popen(
                                    [sys.executable, '-I', '-S', '-c', script, str(path)], cwd=tmp,
                                    env={}, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                    stderr=subprocess.PIPE, nice=nice, umask=mask)
                            with proc:
                                stdout, stderr = proc.communicate(timeout=10)
                            parent_umask.assert_not_called()
                            self.assertEqual(os.umask(0o077), 0o077)
                            self.assertEqual(proc.returncode, 0, stderr)
                            expected = 0o077 if mask is None else mask
                            self.assertEqual(tuple(map(int, stdout.split())), (expected, nice))
                            self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o666 & ~expected)
            finally:
                os.umask(original)


class ScaleLimits(unittest.TestCase):
    def test_operator_limits_and_redaction(self):
        bounds = {
            'MAX_DIGEST_BYTES': (1048576, 4294967296),
            'MAX_RAW_MANIFEST_BYTES': (1048576, 8589934592),
            'MAX_RAW_MANIFEST_FILES': (100, 1000000),
            'MAX_CHECKOUT_SIDECAR_BYTES': (65536, 268435456),
            'MAX_CLEANUP_DEPTH': (4, 256),
            'MAX_CLEANUP_ENTRIES': (100, 5000000),
            'MAX_CLEANUP_JUNCTIONS': (1, 10000),
            'MAX_SUBMODULE_DEPTH': (1, 32),
            'MAX_ALLOWED_PATHS': (1, 1024),
            'REWORK_CAP': (0, 100),
        }
        with mock.patch.dict(os.environ):
            for key, (low, high) in bounds.items():
                name = 'AI_BRIDGE_' + key
                get = wt.rework_cap_limit if key == 'REWORK_CAP' else getattr(wt, key.lower())
                with self.subTest(name=name):
                    os.environ.pop(name, None)
                    self.assertEqual(get(), getattr(wt, key, None))
                    for value in (low, high):
                        os.environ[name] = f' {value}\t'
                        self.assertEqual(get(), value or None)
                    for bad in ('', '+5', '５０', '1_0', 'PRIVATE', '9' * 5000, str(low - 1), str(high + 1)):
                        os.environ[name] = bad
                        with self.assertRaises(wt.BridgeError) as error:
                            get()
                        self.assertIn(name, str(error.exception))
                        self.assertIn(f'{low}..{high}', str(error.exception))
                        self.assertNotIn('PRIVATE', str(error.exception))
                os.environ.pop(name, None)
            paths = [f'src/{i}' for i in range(257)]
            self.assertEqual(len(wt.normalize_allowed_paths(paths[:256])), 256)
            with self.assertRaisesRegex(wt.BridgeError, '256.*257.*AI_BRIDGE_MAX_ALLOWED_PATHS'):
                wt.normalize_allowed_paths(paths)
            os.environ['AI_BRIDGE_MAX_ALLOWED_PATHS'] = '257'
            self.assertEqual(len(wt.normalize_allowed_paths(paths)), 257)


class NativeFiles(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()


    @unittest.skipIf(pc.IS_WINDOWS, 'POSIX mode bits')
    def test_private_leaf_creation_and_state_base(self):
        self.root.chmod(0o2755)
        leaf = self.root / 'leaf'
        with mock.patch.object(os, 'fchmod', wraps=os.fchmod) as change:
            pc.ensure_private_dir(leaf)
            change.assert_called_once_with(mock.ANY, 0o700)
            self.assertEqual(stat.S_IMODE(leaf.stat().st_mode), 0o700)
            pc.ensure_private_dir(leaf)
            for mode in (0o500, 0o755):
                leaf.chmod(mode)
                with self.assertRaisesRegex(PermissionError, 'unsafe owner or permissions'):
                    pc.ensure_private_dir(leaf)
                self.assertEqual(stat.S_IMODE(leaf.stat().st_mode), mode)
            # Some macOS volumes clear setgid even on an explicit chmod.
            inherited = mock.Mock(st_mode=stat.S_IFDIR | 0o2700, st_uid=os.getuid())
            with mock.patch.object(os, 'fstat', return_value=inherited), self.assertRaises(PermissionError):
                pc.ensure_private_dir(leaf)
            self.assertEqual(change.call_count, 1)
        leaf.chmod(0o500)
        with self.assertRaises(PermissionError):
            pc.open_pinned_dir(leaf, state_base=True)
        leaf.chmod(0o755)
        with pc.open_pinned_dir(leaf, state_base=True):
            pass

    def test_bounded_listdir_keeps_pin_open(self):
        for name in ('one', 'two'):
            (self.root / name).touch()
        with pc.open_pinned_dir(self.root) as pin:
            with self.assertRaisesRegex(OSError, 'cleanup entry limit exceeded'):
                pin.listdir(max_entries=1)
            self.assertEqual(sorted(pin.listdir(max_entries=2)), ['one', 'two'])

    def test_persistent_lock_checked_without_repair(self):
        path = self.root / 'recovery'
        os.close(pc.open_persistent_lock_file(path))
        os.close(pc.open_persistent_lock_file(path))
        if not pc.IS_WINDOWS:
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
            path.chmod(0o640)
            with self.assertRaises(PermissionError):
                pc.open_persistent_lock_file(path)
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o640)
            path.chmod(0o600)
        path.write_bytes(b'occupied')
        with self.assertRaises(PermissionError):
            pc.open_persistent_lock_file(path)
        self.assertEqual(path.read_bytes(), b'occupied')
        path.write_bytes(b'')
        os.link(path, self.root / 'alias')
        with self.assertRaises(PermissionError):
            pc.open_persistent_lock_file(path)

    def test_managed_claim_checked_again_after_release_marker(self):
        jid = 'a' * 32
        raw = f'owner_token=abc\nmanaged_by=ai-bridge-mcp\njob_id={jid}\n'.encode()
        identity = pc.acquire_landing_lock(self.root, 'lock', raw, '.tmp')
        args = self.root, 'lock', identity, 'abc'
        owner = self.root / 'local/locks/lock/owner'
        pc.verify_landing_lock(*args, expected_managed_job_id=jid)
        for changed in (raw.replace(b'managed_by=', b'other='), raw + b'job_id=extra\n',
                        raw + b'managed_by=ai-bridge-mcp\n', raw + b'managed_by=other\n',
                        raw.replace(jid.encode(), b'other')):
            owner.write_bytes(changed)
            pc.verify_landing_lock(*args)
            for operation in (pc.verify_landing_lock, pc.release_landing_lock):
                with self.assertRaises(PermissionError):
                    operation(*args, expected_managed_job_id=jid)
        owner.write_bytes(raw)
        with self.assertRaises(PermissionError):
            pc.release_landing_lock(*args, expected_managed_job_id=jid,
                                    on_before_unlink=lambda _: owner.write_bytes(b'owner_token=abc\n'))
        self.assertTrue(owner.exists())
        pc.release_landing_lock(*args)

    def test_landing_lock_identity_contention_and_nonrecursive_release(self):
        name, temp = 'landing-fixture.lock', '.owner-test'
        raw = b'owner_token=abc\n'
        lock = self.root / 'local/locks' / name
        identity = pc.acquire_landing_lock(self.root, name, raw, temp)
        self.assertEqual(len(identity), 2)
        self.assertTrue(all(type(n) is int for n in identity))
        args = (self.root, name, identity, 'abc')
        pc.verify_landing_lock(*args)
        with self.assertRaises(pc.LandingLockContended):
            pc.acquire_landing_lock(self.root, name, raw, temp)
        for bad in (('other', identity), ('abc', [0, 0])):
            with self.assertRaises(OSError):
                pc.release_landing_lock(self.root, name, bad[1], bad[0])
        extra = lock / 'unexpected'
        extra.mkdir()
        with self.assertRaises(OSError):
            pc.release_landing_lock(*args)
        self.assertTrue(extra.exists())
        self.assertEqual((lock / 'owner').read_bytes(), raw)
        extra.rename(self.root / 'saved')
        marker = []
        pc.release_landing_lock(*args, on_before_unlink=marker.append)
        self.assertEqual(marker, [identity])
        self.assertFalse(lock.exists())
        with self.assertRaises(FileNotFoundError):
            pc.release_landing_lock(*args)
        pc.release_landing_lock(*args, owner_unlinked=True)

    def test_acquiring_crash_before_and_after_unlink(self):
        args = self.root, 'landing-fixture.lock', None, 'token'
        temp = '.owner-test'
        lock = self.root / 'local/locks' / args[1]
        recovery = dict(origin='acquiring', temp_name=temp)
        pc.release_landing_lock(*args, **recovery)
        raw = b'owner_token=token\n'
        publish = 'rename' if pc.IS_WINDOWS else 'link'
        with mock.patch.object(os, publish, side_effect=FileExistsError):
            with self.assertRaises(FileExistsError):
                pc.acquire_landing_lock(self.root, args[1], raw, temp)
        if not pc.IS_WINDOWS:
            os.link(lock / temp, lock / 'owner')
        original = pc._remove_landing_entry
        marker = []

        def interrupt(parent, name, identity, directory):
            if directory:
                raise OSError('crash')
            original(parent, name, identity, directory)

        with mock.patch.object(pc, '_remove_landing_entry', side_effect=interrupt), self.assertRaises(OSError):
            pc.release_landing_lock(*args, **recovery, on_before_unlink=marker.append)
        self.assertEqual(list(lock.iterdir()), [])
        with self.assertRaises(OSError):
            pc.release_landing_lock(*args, **recovery)
        pc.release_landing_lock(self.root, args[1], marker[0], 'token', **recovery, owner_unlinked=True)
        self.assertFalse(lock.exists())

    @unittest.skipIf(pc.IS_WINDOWS, 'POSIX permissions')
    def test_landing_accepts_readable_repo_parents_but_keeps_lock_private(self):
        locks = self.root / 'local/locks'
        locks.mkdir(parents=True)
        for path in (self.root, locks.parent, locks):
            path.chmod(0o755)
        identity = pc.acquire_landing_lock(self.root, 'lock', b'owner_token=abc\n', '.tmp')
        pc.verify_landing_lock(self.root, 'lock', identity, 'abc')
        self.assertEqual(stat.S_IMODE((locks / 'lock').stat().st_mode), 0o700)
        self.assertEqual(stat.S_IMODE((locks / 'lock/owner').stat().st_mode), 0o600)
        pc.release_landing_lock(self.root, 'lock', identity, 'abc')

    @unittest.skipIf(pc.IS_WINDOWS, 'POSIX permissions')
    def test_landing_rejects_unsafe_main_before_creating_local(self):
        self.root.chmod(0o775)
        with self.assertRaises(PermissionError):
            pc.acquire_landing_lock(self.root, 'lock', b'owner_token=abc\n', '.tmp')
        self.assertEqual(stat.S_IMODE(self.root.stat().st_mode), 0o775)
        self.assertFalse((self.root / 'local').exists())

    @unittest.skipIf(pc.IS_WINDOWS, 'POSIX permissions')
    def test_landing_lock_under_setgid_parent(self):
        locks = self.root / 'local/locks'
        locks.mkdir(parents=True)
        locks.chmod(0o2755)
        parent_mode = stat.S_IMODE(locks.stat().st_mode)
        with mock.patch.object(os, 'fchmod', wraps=os.fchmod) as chmod:
            identity = pc.acquire_landing_lock(self.root, 'lock', b'owner_token=abc\n', '.tmp')
            chmod.assert_any_call(mock.ANY, 0o700)
        self.assertEqual(stat.S_IMODE((locks / 'lock').stat().st_mode), 0o700)
        self.assertEqual(stat.S_IMODE(locks.stat().st_mode), parent_mode)
        pc.release_landing_lock(self.root, 'lock', identity, 'abc')

    @unittest.skipIf(pc.IS_WINDOWS, 'POSIX permissions')
    def test_landing_rejects_unsafe_parent_without_repair(self):
        local = self.root / 'local'
        local.mkdir()
        local.chmod(0o770)
        with self.assertRaises(PermissionError):
            pc.acquire_landing_lock(self.root, 'lock', b'owner_token=abc\n', '.tmp')
        self.assertEqual(stat.S_IMODE(local.stat().st_mode), 0o770)
        self.assertFalse((local / 'locks').exists())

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

    @unittest.skipUnless(pc.IS_WINDOWS, 'Windows lock pin')
    def test_native_landing_lock_hold_blocks_parent_renames(self):
        repo = self.root / 'repo'
        repo.mkdir()
        name = 'landing-fixture.lock'
        owner = 'abc'
        with ExitStack() as hold:
            identity = pc.acquire_landing_lock(repo, name, b'owner_token=abc\n', '.tmp', hold=hold)
            locks = repo / 'local/locks'
            pc.verify_landing_lock(repo, name, identity, owner)
            for path in (repo, locks.parent, locks, locks / name):
                with self.subTest(path=path), self.assertRaises(OSError):
                    os.rename(path, path.with_name(path.name + '-moved'))
            pc.verify_landing_lock(repo, name, identity, owner)
        pc.release_landing_lock(repo, name, identity, owner)
        self.assertFalse((locks / name).exists())

    @unittest.skipIf(pc.IS_WINDOWS, 'POSIX mode bits')
    def test_insecure_version_parent_blocks_even_read_only_startup(self):
        base = self.root / 'shared'
        base.mkdir()
        base.chmod(0o775)
        env = dict(os.environ, AI_BRIDGE_STATE_DIR=str(base))
        for existing in (False, True):
            if existing:
                (base / 'v2').mkdir(mode=0o700)
            with self.subTest(existing=existing):
                probe = subprocess.run([sys.executable, '-B', '-c', 'import runner'],
                                       cwd=Path(__file__).parent, env=env, capture_output=True, timeout=10)
                self.assertNotEqual(probe.returncode, 0)
                self.assertIn(b'unsafe owner or permissions', probe.stderr)
                self.assertEqual(stat.S_IMODE(base.stat().st_mode), 0o775)
                self.assertEqual((base / 'v2').exists(), existing)

    @unittest.skipUnless(pc.IS_WINDOWS, 'NTFS junction')
    def test_native_readonly_junction(self):
        target = self.root / 'target'
        target.mkdir()
        (target / 'outside').write_bytes(b'intact')
        subprocess.run([os.environ['COMSPEC'], '/d', '/c', 'mklink', '/J', 'junction', 'target'],
                       cwd=self.root, check=True, capture_output=True, timeout=10)
        link = self.root / 'junction'

        def fixture_attributes(attrs):
            buf = ct.create_string_buffer(struct.pack('<4qI4x', 0, 0, 0, 0, attrs))
            with pc._owned(pc._create_file(link, 0x100, flags=pc._NOFOLLOW | pc._BACKUP)) as h:
                pc._check(pc._kernel.SetFileInformationByHandle(h, 0, buf, 40))

        fixture_attributes(1)
        try:
            with pc.open_pinned_dir(self.root) as pin:
                with self.assertRaises(OSError):
                    pin.unbind_directory_junction('junction')
                self.assertTrue(pin.lstat('junction').st_file_attributes & 1)
            self.assertEqual((target / 'outside').read_bytes(), b'intact')
        finally:
            fixture_attributes(0x80)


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

    def test_context_and_offline_sids(self):
        user, admin = 'S-1-5-21-42', 'S-1-5-32-544'
        self.assertEqual(pc.format_owner_sid(admin), r'BUILTIN\Administrators')
        self.assertEqual(pc.format_owner_sid('S-1-5-18'), r'NT AUTHORITY\SYSTEM')
        self.assertEqual(pc.format_owner_sid(user, user), f'CURRENT_USER ({user})')
        self.assertEqual(pc.format_owner_sid(user), user)
        self.assertEqual(pc.format_owner_sid(None), 'unknown')

        def information(handle, kind, buf, size, returned):
            returned._obj.value = ct.sizeof(pc._PTR)
            if buf is None:
                return 0
            if kind == 20:
                buf._obj.value = elevated
            else:
                pc._PTR.from_buffer(buf).value = kind
            return 1

        def session(pid, output):
            output._obj.value = 7
            return 1

        self.error.return_value = 122
        self.kernel.ProcessIdToSessionId.side_effect = session
        self.security.GetTokenInformation.side_effect = information
        self.security.GetSidSubAuthorityCount.return_value = ct.pointer(ct.c_ubyte(1))
        for rid, level, elevated, owner, risk in (
                (0x2000, 'Medium', 0, user, False), (0x3000, 'High', 0, user, True),
                (0x1000, 'Low', 1, user, True), (0x4000, 'System', 1, user, True),
                (0x2100, 'Unknown', 0, admin, True)):
            self.security.GetSidSubAuthority.return_value = ct.pointer(pc._DWORD(rid))
            with mock.patch.object(pc, '_token', return_value=nullcontext(8)), \
                    mock.patch.object(pc, '_sid_text', side_effect={1: user, 4: owner}.__getitem__):
                result = pc.windows_process_context()
            self.assertEqual(result, dict(platform='windows', integrity_level=level, integrity_rid=rid,
                                          token_user_sid=user, token_owner_sid=owner, elevated=bool(elevated),
                                          admin_owner_risk=risk, win_session_id=7))
            self.security.GetSidSubAuthority.assert_called_with(25, 0)

    def test_windows_omits_valid_umask(self):
        with mock.patch.object(subprocess, 'CREATE_NEW_PROCESS_GROUP', 512, create=True), \
                mock.patch.object(subprocess, 'CREATE_NO_WINDOW', 0x08000000, create=True), \
                mock.patch.object(pc, 'create_job_object'), mock.patch.object(pc, 'assign_process_to_job'), \
                mock.patch.object(pc, '_resume_primary_thread'), mock.patch.object(pc, '_isolated_popen') as spawn:
            pc.spawn_isolated_popen([r'C:\fixture.exe'], cwd=None, env={}, stdin=None, stdout=None,
                                    stderr=None, umask=0o027)
            self.assertNotIn('umask', spawn.call_args.kwargs)

    def test_environment(self):
        home = Path('profile')
        env = {'LocalAppData': 'local', 'SystemRoot': r'C:\Windows', 'Temp': 't',
               'HTTP_PROXY': 'a', 'https_proxy': 'b', 'All_Proxy': 'c', 'no_proxy': 'd'}
        self.assertEqual(pc.windows_essential_env(dict(env, IGNORED='x', PATH='z')), env)
        self.assertEqual(pc.default_state_dir(env, home), Path('local') / 'ai-bridge-mcp/v2')
        self.assertEqual(pc.default_state_dir({}, home), home / 'AppData/Local/ai-bridge-mcp/v2')
        self.assertEqual(pc.default_state_dir(dict(env, ai_bridge_state_dir='exact'), home), Path('exact') / 'v2')
        with mock.patch.object(os.path, 'isdir', return_value=True) as isdir:
            paths = pc.default_system_path(r'\\fileserver\users\alice', dict(
                env, **{'ProgramFiles(x86)': r'c:\program files', 'APPDATA': r'\\fileserver\users\alice\AppData'}))
        dirs = paths.split(';')
        self.assertIn(r'C:\Windows\System32', dirs)
        self.assertIn(r'C:\Program Files\Git\cmd', dirs)
        self.assertFalse(any(d.startswith('\\\\') for d in dirs))
        self.assertFalse(any(call.args[0].startswith('\\\\') for call in isdir.call_args_list))
        self.assertEqual(len(dirs), len(set(map(str.lower, dirs))))
        self.assertTrue(all(map(pc.is_local_absolute_path, dirs)))
        with mock.patch.object(os.path, 'isdir', return_value=True):
            local_paths = pc.default_system_path(r'C:\Work', dict(env, **{'ProgramFiles(x86)': r'c:\program files'}))
        self.assertIn(r'C:\Work\.local\bin', local_paths.split(';'))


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


    def test_landing_windows_repo_parents_are_not_private_state(self):
        root = r'D:\workspace\demo-repo'
        paths = {101: root, 102: root + r'\local', 103: root + r'\local\locks',
                 104: root + r'\local\locks\landing-fixture.lock',
                 105: root + r'\local\locks\landing-fixture.lock\owner'}
        handles = {path: handle for handle, path in paths.items()}
        self.kernel.GetFileType.return_value = 1

        def file_info(handle, info):
            info._obj.links = 1
            return self._file_info(0 if handle == 105 else pc._DIRECTORY)(handle, info)

        self.kernel.GetFileInformationByHandle.side_effect = file_info

        def verify(handle, is_dir, *, state_base):
            # Emulate an Administrators-owned repo with inherited Authenticated Users Modify.
            if handle in (101, 102, 103):
                raise PermissionError('ordinary repo ACL is not private state')
            self.assertTrue(state_base)

        with mock.patch.object(pc, '_create_file', side_effect=lambda path, *a, **kw: handles[str(path)]), \
                mock.patch.object(pc, '_final_path', side_effect=paths.__getitem__), \
                mock.patch.object(pc, 'is_reparse_point', return_value=False) as reparse, \
                mock.patch.object(pc, '_verify_handle', side_effect=verify) as strict, \
                mock.patch.object(pc, '_read_windows', return_value=b'owner_token=abc\n'):
            with pc.landing_lock_parent(root) as parent:
                self.assertEqual(parent.handle, 103)
                strict.assert_not_called()
                reparse.assert_any_call(paths[102])
                reparse.assert_any_call(paths[103])
                with pc._landing_dir(parent, 'landing-fixture.lock', private=True) as lock:
                    strict.assert_called_once_with(104, True, state_base=True)
                    self.assertEqual(pc._landing_file(lock, 'owner', 'abc', 1), (4, 21))
                    strict.assert_called_with(105, False, state_base=True)
                    strict.side_effect = PermissionError('unsafe managed owner ACL')
                    with self.assertRaises(PermissionError):
                        pc._landing_file(lock, 'owner', 'abc', 1)
                    strict.assert_called_with(105, False, state_base=True)
                with self.assertRaises(PermissionError):
                    with pc._landing_dir(parent, 'landing-fixture.lock', private=True):
                        self.fail('unsafe managed lock accepted')
                strict.assert_called_with(104, True, state_base=True)
            for bad in (root, paths[102], paths[103]):
                with self.subTest(reparse=bad):
                    reparse.side_effect = lambda path: str(path) == bad
                    with self.assertRaises(PermissionError):
                        with pc.landing_lock_parent(root):
                            self.fail('reparse parent accepted')
            reparse.side_effect = None
            # A reparse introduced after the path check must still fail on the pinned handle.
            self.kernel.GetFileInformationByHandle.side_effect = self._file_info(pc._DIRECTORY | pc._REPARSE)
            with self.assertRaises(PermissionError):
                with pc.landing_lock_parent(root):
                    self.fail('reparse handle accepted')

    def test_landing_lock_hold_acquired_before_owner_and_transferred_only_on_success(self):
        root = r'D:\workspace\demo-repo'
        lock_path = root + r'\local\locks\landing-fixture.lock'
        pin = mock.Mock(final_path=lock_path, identity=(4, 21))
        locks = mock.Mock()
        for failure in (None, 'write', 'rename', 'verify', 'identity', 'path', 'parent_exit'):
            with self.subTest(failure=failure), ExitStack() as patches:
                self.kernel.reset_mock()
                locks.reset_mock()
                parent_context = mock.MagicMock()
                parent_context.__enter__.return_value = locks
                if failure == 'parent_exit':
                    parent_context.__exit__.side_effect = OSError('parent exit failed')
                patches.enter_context(mock.patch.object(pc, 'landing_lock_parent', return_value=parent_context))
                patches.enter_context(mock.patch.object(pc, '_landing_mkdir'))
                landing_dir = patches.enter_context(mock.patch.object(pc, '_landing_dir', return_value=nullcontext(pin)))
                patches.enter_context(mock.patch.object(pc, '_private_attributes', return_value=nullcontext(ct.c_int())))
                verify = patches.enter_context(mock.patch.object(pc, '_verify_handle'))
                if failure == 'verify':
                    verify.side_effect = PermissionError('unsafe ACL')
                info = patches.enter_context(mock.patch.object(
                    pc, '_file_info', return_value=mock.Mock(identity=(4, 22) if failure == 'identity' else pin.identity)))
                final = patches.enter_context(mock.patch.object(
                    pc, '_final_path', return_value=root if failure == 'path' else lock_path))
                patches.enter_context(mock.patch.object(pc, '_to_fd', return_value=43))
                stream = mock.mock_open()
                patches.enter_context(mock.patch.object(os, 'fdopen', stream))
                patches.enter_context(mock.patch.object(os, 'fsync'))
                patches.enter_context(mock.patch.object(os, 'close'))
                rename = patches.enter_context(mock.patch.object(os, 'rename'))
                if failure == 'write':
                    stream.return_value.write.side_effect = OSError('write failed')
                if failure == 'rename':
                    rename.side_effect = OSError('rename failed')

                def create(path, access, share, sa, disposition, flags, template):
                    if path == lock_path:
                        return self.HANDLE
                    # All hold validation must finish before even creating the owner temp file.
                    verify.assert_called_once_with(self.HANDLE, True, state_base=True)
                    info.assert_called_once_with(self.HANDLE, True)
                    final.assert_called_once_with(self.HANDLE)
                    locks._verify_parent.assert_called_once_with()
                    self.kernel.CloseHandle.assert_not_called()
                    return self.HANDLE + 1

                self.kernel.CreateFileW.side_effect = create
                with ExitStack() as hold:
                    callback = patches.enter_context(mock.patch.object(hold, 'callback', wraps=hold.callback))
                    if failure:
                        with self.assertRaises(OSError):
                            pc.acquire_landing_lock(root, 'landing-fixture.lock', b'owner_token=abc\n', '.tmp', hold=hold)
                        callback.assert_not_called()
                        self.assertFalse(hold._exit_callbacks)
                        self.kernel.CloseHandle.assert_called_once_with(self.HANDLE)
                    else:
                        self.assertEqual(pc.acquire_landing_lock(
                            root, 'landing-fixture.lock', b'owner_token=abc\n', '.tmp', hold=hold), [4, 21])
                        callback.assert_called_once_with(pc.close_handle, self.HANDLE)
                        self.kernel.CloseHandle.assert_not_called()
                        stream.return_value.write.assert_called_once_with(b'owner_token=abc\n')
                        rename.assert_called_once_with(lock_path + r'\.tmp', lock_path + r'\owner')
                    landing_dir.assert_called_once_with(locks, 'landing-fixture.lock', private=True, newly_created=True)
                    self.kernel.CreateFileW.assert_any_call(
                        lock_path, 1 | pc._ATTR | pc._READ_CONTROL, 3, None, pc._OPEN_EXISTING,
                        pc._BACKUP | pc._NOFOLLOW, None)
                self.kernel.CloseHandle.assert_called_once_with(self.HANDLE)

    def test_landing_disposition_rechecks_identity_after_sharing_violation(self):
        parent = mock.Mock()
        path = r'C:\locks\owner'
        busy = OSError('sharing violation')
        busy.winerror = 32
        parent._open_child.side_effect = [busy, (41, mock.Mock(identity=(1, 2)), path),
                                          (42, mock.Mock(identity=(1, 3)), path)]
        with mock.patch.object(pc, '_verify_handle') as verify, \
                mock.patch.object(pc, '_final_path', return_value=path), mock.patch.object(time, 'sleep'):
            pc._remove_landing_entry(parent, 'owner', (1, 2), False)
            verify.assert_called_once_with(41, False, state_base=True)
            with self.assertRaises(PermissionError):
                pc._remove_landing_entry(parent, 'owner', (1, 2), False)
        self.kernel.SetFileInformationByHandle.assert_called_once()
        self.kernel.CloseHandle.assert_has_calls([mock.call(41), mock.call(42)])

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

    def test_state_base_acl_grants_and_owner_rights(self):
        self.security.EqualSid.return_value = False
        self.security.IsWellKnownSid.return_value = False
        acl = (ct.c_uint16 * 4)(2, 8, 1, 0)
        ace = (ct.c_uint32 * 5)(20 << 16, 0, 0, 0, 0)

        def get_ace(ptr, index, out):
            self.assertEqual(index, 0)
            out._obj.value = ct.addressof(ace)
            return True

        self.security.GetAce.side_effect = get_ace

        def check():
            pc._check_state_acl(ct.addressof(acl), 123)

        with self.assertRaises(PermissionError):
            pc._check_state_acl(None, 123)
        for mask in (2, 4, 0x40, 0x10000, 0x40000, 0x80000, 0x10000000, 0x40000000):
            ace[1] = mask
            with self.subTest(denied_mask=hex(mask)), self.assertRaises(PermissionError):
                check()
        ace[1] = 0x1200a9  # read + execute
        check()
        ace[1] = 0x1f01ff
        ace[0] |= 0x800  # inherit-only
        check()
        ace[0] &= ~0x800
        self.security.EqualSid.return_value = True
        check()
        self.security.EqualSid.return_value = False
        # LocalSystem (22), BUILTIN/Administrators (26), and Windows 11 OWNER RIGHTS S-1-3-4 (71).
        for trusted in (22, 26, 71):
            with self.subTest(trusted_well_known_sid=trusted):
                self.security.IsWellKnownSid.side_effect = lambda sid, kind, t=trusted: kind == t
                check()
        # Non-trusted well-known SIDs (e.g. Everyone=1, Authenticated Users=11) with broad write must fail.
        for untrusted in (1, 11):
            with self.subTest(untrusted_well_known_sid=untrusted):
                self.security.IsWellKnownSid.side_effect = lambda sid, kind, u=untrusted: kind == u
                with self.assertRaises(PermissionError):
                    check()

    def test_inspect_local_junction_and_malformed_reparse_data(self):
        for target in (r'\??\C:\missing', r'\??\d:\deps\缓存', '\\??\\Z:\\'):
            with self.subTest(valid_target=target):
                self.assertTrue(self._inspect(target))
        for target in ('\\??\\Volume{1234}\\', r'\??\UNC\server\share', r'\\server\share',
                       r'\\?\C:\deps', r'\Device\HarddiskVolume1', r'\??\C:deps', r'\??\1:\deps',
                       r'C:\deps', r'..\deps', r'\??\C:\a' + '\0b'):
            with self.subTest(rejected_target=target):
                self.assertFalse(self._inspect(target))
        raw = r'\??\C:\deps'.encode('utf-16-le')
        size = 8 + len(raw)
        for values in ((0xA000000C, size, 0, len(raw)), (0xA0000003, size + 2, 0, len(raw)),
                       (0xA0000003, size - 2, 0, len(raw)), (0xA0000003, size, 0, 0),
                       (0xA0000003, size, 1, 2), (0xA0000003, size, 0, 3),
                       (0xA0000003, size, 65534, 2), (0xA0000003, size, 0, 65534)):
            tag, length, start, count = values
            data = struct.pack('<I6H', tag, length, 0, start, count, 0, 0) + raw
            with self.subTest(malformed=values):
                self.assertFalse(self._inspect(payload=data))
        for count in (0, 15, 16385):
            self.assertFalse(self._inspect(returned=count))
        bad_utf16 = struct.pack('<I6H', 0xA0000003, size, 0, 0, len(raw), 0, 0) + raw[:-2] + b'\0\xd8'
        self.assertFalse(self._inspect(payload=bad_utf16))

    def test_lock_handle_reparse(self):
        self.kernel.CreateFileW.return_value = self.HANDLE
        self.kernel.GetFileType.return_value = 1
        self.kernel.GetFileInformationByHandle.side_effect = self._file_info(0x400)
        with self.assertRaises(PermissionError):
            pc.open_lock_file(r'C:\lock', readonly=True, create=False)
        self.kernel.CloseHandle.assert_called_once_with(self.HANDLE)
        self.assertEqual(self.kernel.CreateFileW.call_args.args[2:6], (7, None, 3, 0x200000))


if __name__ == '__main__':
    unittest.main()
