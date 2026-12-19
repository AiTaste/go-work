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

    def test_defaults(self):
        home = self.root
        self.assertEqual(pc.DEVNULL_PATH, os.devnull)
        self.assertEqual(pc.default_state_dir({'AI_BRIDGE_STATE_DIR': str(home)}), home / 'v1.11')
        self.assertEqual(pc.default_worktree_base(home), home / ('ai-bridge-worktrees-' + pc.current_user_id()))
        if pc.IS_WINDOWS:
            self.assertTrue(pc.current_user_id().startswith('S-1-'))
            self.assertEqual(pc.default_state_dir({}, home), home / 'AppData/Local/ai-bridge-mcp/v1.11')
            self.assertTrue(all(pc.is_abs_path(p) for p in pc.default_system_path().split(';')))
        else:
            self.assertEqual(pc.current_user_id(), str(os.getuid()))
            self.assertEqual(pc.default_state_dir({}, home), home / '.local/state/ai-bridge-mcp/v1.11')
            self.assertEqual(pc.default_system_path(home),
                             str(home / '.local/bin') + ':/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin')
            self.assertEqual(pc.windows_essential_env({'TEMP': '/x'}), {})
            self.assertFalse(pc.paths_equal('A', 'a'))
            self.assertEqual(pc.prepare_windows_command(['a.cmd', '%x%']), (['a.cmd', '%x%'], None))
            self.assertIsNone(pc.find_executable('sh', ':.:bin'))
            self.assertEqual(pc.find_executable('sh', ':.:/bin'), '/bin/sh')

    def test_versioned_state_import_and_first_use(self):
        # Import afresh so the module-level STATE values use only the fixture home.
        probe = """
import sys
from pathlib import Path
sys.path.insert(0, sys.argv[1])
import doctor, jobs, runner, wait, watch, worktree
expected = Path(sys.argv[2])
assert runner.STATE == worktree.STATE == doctor.root() == expected
absent = expected if sys.argv[3] in ('upgrade', 'retained') else expected.parent
assert not absent.exists()
assert watch._snapshot_rows() == []
try:
    wait.open_jobs_dir()
except wait.WaitError:
    pass
else:
    raise AssertionError('wait found jobs outside the selected state')
assert not absent.exists()
assert jobs.directory() == expected / 'jobs'
jobs.atomic(jobs.job_path('a' * 32), dict(job_id='a' * 32, mode='ask', status='done',
            phase='done', started_epoch=1, reasoning_effort='high', recent_events=[]))
with wait.open_jobs_dir() as pin:
    assert pin.listdir() == ['a' * 32 + '.json']
assert [row['job_id'] for row in watch._snapshot_rows()] == ['a' * 32]
"""
        for case in ('fresh', 'upgrade', 'override', 'retained'):
            with self.subTest(case=case):
                home = self.root / case
                env = {k: os.environ[k] for k in ('SYSTEMROOT', 'WINDIR', 'PATH', 'TMPDIR') if k in os.environ}
                env.update(HOME=str(home), USERPROFILE=str(home), LOCALAPPDATA=str(home / 'local'))
                old = home / ('local' if pc.IS_WINDOWS else '.local/state') / 'ai-bridge-mcp'
                expected = old / 'v1.11'
                if case in ('override', 'retained'):
                    old = home / 'private' / 'explicit'
                    env['AI_BRIDGE_STATE_DIR'] = str(old)
                    expected = old / 'v1.11'
                if case in ('upgrade', 'retained'):
                    legacy = pc.ensure_private_dir(old / 'jobs') / ('b' * 32 + '.json')
                    legacy.write_bytes(b'legacy')
                subprocess.run([sys.executable, '-I', '-B', '-c', probe, str(Path(__file__).resolve().parent),
                                str(expected), case], env=env, check=True, timeout=15)
                pc.verify_owner(expected, is_dir=True)
                if case in ('upgrade', 'retained'):
                    self.assertEqual(legacy.read_bytes(), b'legacy')
                    self.assertEqual(list(legacy.parent.iterdir()), [legacy])
                if case == 'override':
                    self.assertFalse((home / ('local' if pc.IS_WINDOWS else '.local/state') / 'ai-bridge-mcp').exists())

    @unittest.skipIf(pc.IS_WINDOWS, 'POSIX writable base permissions')
    def test_insecure_version_parent_blocks_even_read_only_startup(self):
        base = self.root / 'shared'
        base.mkdir()
        base.chmod(0o775)
        env = dict(os.environ, AI_BRIDGE_STATE_DIR=str(base))
        for existing in (False, True):
            if existing:
                (base / 'v1.11').mkdir(mode=0o700)
            with self.subTest(existing=existing):
                probe = subprocess.run([sys.executable, '-B', '-c', 'import runner'],
                                       cwd=Path(__file__).parent, env=env, capture_output=True, timeout=10)
                self.assertNotEqual(probe.returncode, 0)
                self.assertIn(b'unsafe owner or permissions', probe.stderr)
                self.assertEqual(stat.S_IMODE(base.stat().st_mode), 0o775)
                self.assertEqual((base / 'v1.11').exists(), existing)

    @unittest.skipUnless(pc.IS_WINDOWS, 'Windows state base DACL')
    def test_shared_version_parent_blocks_read_only_startup(self):
        base = pc.ensure_private_dir(self.root / 'shared')
        # Grant DELETE_CHILD to a synthetic SID only, confined to this fixture.
        sddl = f'D:P(A;;FA;;;{pc.current_user_id()})(A;;0x40;;;S-1-5-21-100-200-300-1234)'
        sd = ct.c_void_p()
        pc._check(pc._security.ConvertStringSecurityDescriptorToSecurityDescriptorW(sddl, 1, ct.byref(sd), None))
        try:
            pc._set_private_dacl(base, pc._SecurityAttributes(ct.sizeof(pc._SecurityAttributes), sd, False))
        finally:
            pc._kernel.LocalFree(sd)
        env = dict(os.environ, AI_BRIDGE_STATE_DIR=str(base))
        for existing in (False, True):
            if existing:
                pc.ensure_private_dir(base / 'v1.11')
            with self.subTest(existing=existing):
                probe = subprocess.run([sys.executable, '-B', '-c', 'import runner'],
                                       cwd=Path(__file__).parent, env=env, capture_output=True, timeout=10)
                self.assertNotEqual(probe.returncode, 0)
                self.assertIn(b'unsafe state base DACL', probe.stderr)
                self.assertEqual((base / 'v1.11').exists(), existing)

    def test_lock_contention(self):
        path = self.root / 'test.lock'
        with self.assertRaises(FileNotFoundError):
            pc.open_lock_file(path, readonly=True, create=False)
        with os.fdopen(pc.open_lock_file(path), 'r+b') as first, \
                os.fdopen(pc.open_lock_file(path, readonly=True, create=False), 'rb') as reader, \
                os.fdopen(pc.open_lock_file(path), 'r+b') as second:
            pc.lock_file(first, exclusive=False)
            pc.lock_file(reader.fileno(), exclusive=False, nonblocking=True)
            with self.assertRaises(BlockingIOError):
                pc.lock_file(second, nonblocking=True)
            pc.unlock_file(first)
            pc.unlock_file(reader.fileno())
            pc.lock_file(second, nonblocking=True)
            with self.assertRaises(BlockingIOError):
                pc.lock_file(first, nonblocking=True)
            pc.unlock_file(second)
            pc.lock_file(first, nonblocking=True)
            pc.unlock_file(first)

    def test_lock_cross_process(self):
        program = """
import os, sys, platform_compat as pc
fd = pc.open_lock_file(sys.argv[1])
try:
    pc.lock_file(fd, exclusive=sys.argv[2]=='ex', nonblocking=True)
except BlockingIOError:
    sys.exit(42)
finally:
    os.close(fd)
"""
        path = self.root / 'test.lock'
        with os.fdopen(pc.open_lock_file(path), 'r+b') as parent:
            for exclusive, child, expected in [(False, 'sh', 0), (False, 'ex', 42), (True, 'ex', 42)]:
                pc.lock_file(parent, exclusive=exclusive)
                result = subprocess.run([sys.executable, '-B', '-c', program, str(path), child],
                                        cwd=Path(__file__).parent, timeout=10)
                pc.unlock_file(parent)
                self.assertEqual(result.returncode, expected)

    def test_private_owner_and_atomic(self):
        directory = pc.ensure_private_dir(self.root / 'storage' / 'nested')
        pc.verify_owner(directory, is_dir=True)
        self.assertFalse(pc.is_reparse_point(directory))
        path = directory / 'receipt'
        pc.atomic_write_bytes(path, b'first')
        with path.open('rb') as stream:
            pc.verify_owner(stream.fileno(), is_dir=False)
        with self.assertRaises(PermissionError):
            pc.verify_owner(path, is_dir=True)
        pc.atomic_write_bytes(path, b'second')
        self.assertEqual(path.read_bytes(), b'second')
        with mock.patch.object(os, 'replace', side_effect=PermissionError()):
            with self.assertRaises(PermissionError):
                pc.atomic_write_bytes(path, b'third')
        self.assertEqual(path.read_bytes(), b'second')
        self.assertEqual(list(directory.iterdir()), [path])
        with pc.open_pinned_dir(directory, verify_owner_check=True) as pin:
            self.assertEqual(pin.read_regular_file(path.name, max_bytes=6), b'second')
        for unsafe in (Path('relative'), self.root / '..' / 'other'):
            with self.assertRaises(ValueError):
                pc.ensure_private_dir(unsafe)
            with self.assertRaises(ValueError):
                pc.open_pinned_dir(unsafe)

    @unittest.skipIf(pc.IS_WINDOWS, 'POSIX modes and raw paths')
    def test_posix_permissions_and_raw_bytes(self):
        directory = self.root / 'dir'
        directory.mkdir()
        directory.chmod(0o755)
        with self.assertRaises(PermissionError):
            pc.verify_owner(directory)
        pc.verify_owner(directory, allow_group_read=True)
        directory.chmod(0o775)
        with self.assertRaises(PermissionError):
            pc.open_pinned_dir(directory, verify_owner_check=True)
        pc.ensure_private_dir(directory)
        self.assertEqual(stat.S_IMODE(directory.stat().st_mode), 0o700)
        with mock.patch.object(os, 'getuid', return_value=os.getuid() + 1):
            with self.assertRaises(PermissionError):
                pc.verify_owner(directory)
        raw = b'non-utf8:hex:\xff'
        self.assertEqual(os.fsencode(pc.normalize_path_key(raw)), raw)
        path = directory / os.fsdecode(raw)
        try:
            pc.atomic_write_bytes(path, b'raw')
        except OSError as exc:
            if exc.errno != errno.EILSEQ:
                raise
            # APFS enforces UTF-8. Check the actual dir_fd call still receives the bytes.
            with pc.open_pinned_dir(directory) as pin, mock.patch.object(os, 'open', side_effect=exc) as call:
                with self.assertRaises(OSError):
                    pin.read_regular_file(raw, max_bytes=3)
                self.assertEqual(os.fsencode(call.call_args.args[0]), raw)
            raw = b'non-utf8:hex:ff'
            path = directory / os.fsdecode(raw)
            pc.atomic_write_bytes(path, b'raw')
        self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
        with pc.open_pinned_dir(directory) as pin:
            self.assertEqual(pin.read_regular_file(raw, max_bytes=3), b'raw')
            os.mkfifo(directory / 'fifo')
            with self.assertRaises(OSError):
                pin.read_regular_file('fifo', max_bytes=1)

    def test_pinned_read_only(self):
        sub = self.root / 'sub'
        sub.mkdir()
        (sub / 'data').write_bytes(b'abc')
        (sub / 'empty').touch()

        def snapshot():
            return [(p, p.stat().st_mode, p.stat().st_mtime_ns, p.stat().st_size)
                    for p in [self.root, *sorted(self.root.rglob('*'))]]

        before = snapshot()
        with pc.open_pinned_dir(self.root) as pin, pin.open_subdir('sub') as child:
            self.assertEqual(set(child.listdir()), {'data', 'empty'})
            self.assertEqual(child.lstat('data').st_size, 3)
            for base in (child, sub, str(sub)):
                self.assertEqual(pc.open_regular_readonly(base, 'data', max_bytes=3), b'abc')
                with self.assertRaises(ValueError):
                    pc.open_regular_readonly(base, 'data', max_bytes=2)
            self.assertEqual(child.read_regular_file('data', max_bytes=3), b'abc')
            self.assertEqual(child.read_regular_file('empty', max_bytes=0), b'')
            with self.assertRaises(ValueError):
                child.read_regular_file('data', max_bytes=2)
            with self.assertRaises(OSError):
                pin.read_regular_file('sub', max_bytes=10)
            for bad in ('', '.', '..', '../data', '/data', 'a\\b', 'a/b', 'NUL', 'aux.txt',
                        'CON', 'prN', 'com9', 'LPT1.dat', 'COM1 .log', 'x\0y'):
                for fn in (child.open_subdir, child.lstat, child.remove_tree_entry,
                           lambda name: child.read_regular_file(name, max_bytes=10)):
                    with self.subTest(name=bad), self.assertRaises(ValueError):
                        fn(bad)
        child.close()
        with self.assertRaises(ValueError):
            child.listdir()
        with self.assertRaises(FileNotFoundError):
            pc.open_pinned_dir(self.root / 'missing')
        self.assertEqual(snapshot(), before)

    def test_pinned_replacement(self):
        target = self.root / 'dir'
        target.mkdir()
        (target / 'data').write_bytes(b'original')
        with pc.open_pinned_dir(target) as pin:
            target.rename(self.root / 'old')
            target.mkdir()
            (target / 'data').write_bytes(b'new')
            if pc.IS_WINDOWS:
                with self.assertRaises(OSError):
                    pin.read_regular_file('data', max_bytes=10)
            else:
                self.assertEqual(pin.read_regular_file('data', max_bytes=10), b'original')

    def test_no_follow(self):
        data = self.root / 'data'
        data.write_bytes(b'safe')
        link = self.root / 'link'
        try:
            link.symlink_to(data)
            (self.root / 'dirlink').symlink_to(self.root, target_is_directory=True)
        except OSError as exc:
            if pc.IS_WINDOWS and exc.winerror == 1314:
                self.skipTest('Windows developer mode or symlink privilege required')
            raise
        self.assertTrue(pc.is_reparse_point(link))
        with self.assertRaises(OSError):
            pc.open_lock_file(link)
        with self.assertRaises(OSError):
            pc.verify_owner(link)
        with pc.open_pinned_dir(self.root) as pin:
            with self.assertRaises(OSError):
                pin.read_regular_file('link', max_bytes=10)
            with self.assertRaises(OSError):
                pin.remove_tree_entry('link')
        for fn in (pc.open_pinned_dir, pc.ensure_private_dir):
            with self.assertRaises(OSError):
                fn(self.root / 'dirlink' / 'child')
        self.assertFalse((self.root / 'child').exists())
        self.assertEqual(data.read_bytes(), b'safe')

    @unittest.skipUnless(pc.IS_WINDOWS, 'Windows 8.3 aliases')
    def test_native_short_path(self):
        target = self.root / 'directory with a long name'
        target.mkdir()
        (target / 'data').write_bytes(b'abc')
        buf = ct.create_unicode_buffer(32768)
        length = pc._kernel.GetShortPathNameW(str(target), buf, len(buf))
        if not length or pc.paths_equal(buf.value, target):
            self.skipTest('8.3 short names unavailable on this volume')
        self.assertLess(length, len(buf))
        with pc.open_pinned_dir(buf.value) as pin:
            self.assertEqual(pin.read_regular_file('data', max_bytes=3), b'abc')
        with self.assertRaises(PermissionError):
            pc.open_pinned_dir(buf.value, allow_top_level_alias=False)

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

    @unittest.skipUnless(pc.IS_WINDOWS, 'NTFS junction attributes')
    def test_native_readonly_junction(self):
        target = self.root / 'target'
        target.mkdir()
        (target / 'outside').write_bytes(b'intact')
        subprocess.run([os.environ['COMSPEC'], '/d', '/c', 'mklink', '/J', 'junction', 'target'],
                       cwd=self.root, check=True, capture_output=True, timeout=10)
        link = self.root / 'junction'

        def fixture_attributes(attrs):
            # FILE_BASIC_INFO on the fixture link itself, never on the target.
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

    def test_remove_tree(self):
        sub = self.root / 'sub'
        (sub / 'nested').mkdir(parents=True)
        (sub / 'nested' / 'item').write_bytes(b'abc')
        with pc.open_pinned_dir(self.root) as pin:
            pin.remove_tree_entry('sub')
            self.assertEqual(pin.listdir(), [])

    def test_anonymous_payload(self):
        data = b'\x00secret\n' * 10000
        with mock.patch.object(tempfile, 'gettempdir', return_value=str(self.root)):
            with pc.open_anonymous_stdin(data) as stream:
                self.assertEqual(os.get_inheritable(stream.fileno()), pc.IS_WINDOWS)
                self.assertEqual(stream.read(), data)
                if not pc.IS_WINDOWS:
                    self.assertEqual(os.fstat(stream.fileno()).st_nlink, 0)
            self.assertEqual(list(self.root.iterdir()), [])
            with pc.open_anonymous_stdin(data) as stream:
                proc = subprocess.Popen([sys.executable, '-c', 'import sys;sys.stdout.buffer.write(sys.stdin.buffer.read())'],
                                        stdin=stream, stdout=subprocess.PIPE)
            with proc:
                self.assertEqual(proc.communicate(timeout=10)[0], data)
                self.assertEqual(proc.returncode, 0)
            self.assertEqual(list(self.root.iterdir()), [])


class NativeProcesses(unittest.TestCase):
    def ps_available(self):
        if pc.IS_WINDOWS:
            return True
        try:
            pc._ps('-p', str(os.getpid()), '-o', 'stat=')
        except PermissionError:
            return False
        return True

    def test_identity(self):
        self.assertFalse(pc.identity_matches(None, None))
        self.assertFalse(pc.identity_matches({}, {}))
        self.assertEqual(pc.process_identity(-1), ('unknown', None))
        state, info = pc.process_identity(os.getpid())
        if not self.ps_available():
            self.assertEqual((state, info), ('unknown', None))
            return
        self.assertEqual(state, 'alive')
        self.assertEqual(info['uid'], pc.current_user_id())
        self.assertTrue(pc.identity_matches(info, dict(info)))
        for field in ('started', 'uid', 'pid', 'pgid'):
            self.assertEqual(pc.identity_matches(info, dict(info, **{field: 'changed'})),
                             pc.IS_WINDOWS and field == 'pgid')
        if not pc.IS_WINDOWS:
            self.assertEqual(info['pgid'], os.getpgid(os.getpid()))

    def test_process_name(self):
        if pc.IS_WINDOWS:
            self.assertTrue(pc.process_name_running(Path(sys.executable).stem))
        else:
            with subprocess.Popen(['/bin/sleep', '5']) as sleeper:
                try:
                    probe = subprocess.run(['pgrep', '-x', '--', 'sleep'], stdout=subprocess.DEVNULL,
                                           stderr=subprocess.DEVNULL)
                    # BSD pgrep returns 3 when process enumeration is sandboxed.
                    self.assertIn(probe.returncode, (0, 3))
                    self.assertEqual(pc.process_name_running('sleep'), probe.returncode == 0)
                except PermissionError:
                    self.assertFalse(pc.process_name_running('sleep'))
                finally:
                    sleeper.terminate()
        self.assertFalse(pc.process_name_running('.*'))
        self.assertFalse(pc.process_name_running('no_such_' + uuid.uuid4().hex))

    def test_job_name(self):
        job_id = uuid.uuid4().hex
        self.assertEqual(pc.job_object_name(job_id), 'Local\\ai-bridge-mcp-job-' + job_id)
        for bad in (None, '', 'a' * 31, 'z' * 32, '../' + 'a' * 29, job_id + '\n'):
            with self.assertRaises(ValueError):
                pc.job_object_name(bad)

    def _fixture_ps(self, proc, grandchild):
        # Only for a sandbox denying ps. Use known test children, actual liveness
        # and a synthetic birth timestamp to exercise real killpg and escalation.
        def observe(*args):
            proc.poll()
            rows = {}
            for pid in (proc.pid, grandchild):
                try:
                    pgid = os.getpgid(pid)
                except ProcessLookupError:
                    continue
                rows[pid] = pgid
            if args[0] == '-p':
                pid = int(args[1])
                if pid not in rows:
                    if pid == proc.pid:
                        proc.wait(timeout=1)
                    return subprocess.CompletedProcess(args, 1, '')
                data = f'S {os.getuid()} {rows[pid]} Mon Jan 1 00:00:00 2024'
            else:
                rows[os.getpid()] = os.getpgrp()
                data = '\n'.join(f'{p} {g} {os.getuid()} S' for p, g in rows.items())
            return subprocess.CompletedProcess(args, 0, data)
        return observe

    def _assert_dead(self, pid):
        deadline = time.monotonic() + 2
        while pc.process_identity(pid)[0] == 'unknown' and time.monotonic() < deadline:
            time.sleep(0.05)
        self.assertEqual(pc.process_identity(pid), ('dead', None), pid)

    @unittest.skipIf(pc.IS_WINDOWS, 'POSIX orphan process group')
    def test_settle_after_leader_exit(self):
        child = ('import os, signal, time; signal.signal(signal.SIGTERM, signal.SIG_IGN); '
                 'print(os.getpid(), flush=True); time.sleep(20)')
        leader = f'import subprocess, sys; subprocess.Popen([sys.executable, "-c", {child!r}])'
        with subprocess.Popen([sys.executable, '-c', leader], start_new_session=True,
                              stdout=subprocess.PIPE) as proc:
            try:
                self.assertEqual(proc.wait(timeout=5), 0)
                grandchild = int(proc.stdout.readline())
                self.assertEqual(os.getpgid(grandchild), proc.pid)
                if not self.ps_available():
                    fixture = mock.patch.object(pc, '_ps', side_effect=self._fixture_ps(proc, grandchild))
                    fixture.start()
                    self.addCleanup(fixture.stop)
                with mock.patch.object(os, 'killpg', wraps=os.killpg) as send:
                    self.assertEqual(pc.settle_process_tree(proc.pid, grace_sec=0.1), 'dead')
                    self.assertEqual([c.args for c in send.call_args_list if c.args[1]],
                                     [(proc.pid, signal.SIGTERM), (proc.pid, signal.SIGKILL)])
                self._assert_dead(grandchild)
            finally:
                try:
                    os.killpg(proc.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass

    def test_settle_tree(self):
        child = ('import signal, time; signal.signal(signal.SIGTERM, signal.SIG_IGN); '
                 'print("ready", flush=True); time.sleep(20)')
        parent = f"""
import subprocess, sys, time
p = subprocess.Popen([sys.executable, '-c', {child!r}], stdout=subprocess.PIPE)
assert p.stdout.readline().strip() == b'ready'
print(p.pid, flush=True)
time.sleep(20)
"""
        name = pc.job_object_name(uuid.uuid4().hex)
        proc, job = pc.spawn_isolated_popen([sys.executable, '-c', parent], cwd=None, env=None,
                                            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                            stderr=None, job_name=name)
        try:
            grandchild = int(proc.stdout.readline())
            if not self.ps_available():
                self.assertEqual(pc.settle_process_tree(proc.pid), 'unknown')
                self.assertIsNone(proc.poll())
                fixture = mock.patch.object(pc, '_ps', side_effect=self._fixture_ps(proc, grandchild))
                fixture.start()
                self.addCleanup(fixture.stop)
            state, identity = pc.process_identity(proc.pid)
            self.assertEqual(state, 'alive')
            self.assertEqual(identity['pgid'], proc.pid)
            if pc.IS_WINDOWS:
                for ref in (name, job):
                    status, pids = pc.query_job_object_pids(ref)
                    self.assertEqual(status, 'alive')
                    self.assertTrue({grandchild, proc.pid}.issubset(set(pids)))
            else:
                self.assertIsNone(job)
                self.assertEqual(os.getsid(proc.pid), proc.pid)
            self.assertEqual(pc.settle_process_tree(proc.pid, job_handle=job,
                                                    expected_identity=dict(identity, started='reused')), 'unknown')
            self.assertIsNone(proc.poll())
            with tempfile.TemporaryDirectory() as tmp:
                flag = Path(tmp) / 'pause'
                result = pc.settle_process_tree(proc.pid, job_handle=job, expected_identity=identity,
                                                graceful_pause_file=flag, drain_sec=0.02, grace_sec=0.1)
                self.assertEqual(result, 'dead')
                self.assertEqual(flag.read_bytes(), b'')
            proc.wait(timeout=3)
            for pid in (proc.pid, grandchild):
                self._assert_dead(pid)
            if pc.IS_WINDOWS:
                self.assertEqual(pc.query_job_object_pids(job), ('dead', []))
        finally:
            if pc.IS_WINDOWS:
                pc.close_handle(job)
            else:
                try:
                    os.killpg(proc.pid, 9)
                except ProcessLookupError:
                    pass
            proc.stdout.close()
            proc.wait(timeout=3)

    @unittest.skipUnless(pc.IS_WINDOWS, 'native Windows batch forwarding')
    def test_cmd_forwarding(self):
        import json
        flags = [*_BATCH_FLAGS, *_BATCH_MODELS, 'contains spaces', 'end\\']
        for ext in ('.cmd', '.bat'):
            with self.subTest(ext=ext), tempfile.TemporaryDirectory() as tmp:
                batch = Path(tmp) / ('test wrapper' + ext)
                batch.write_text('@echo off\n"%BRIDGE_PYTHON%" -c "import sys, json; print(json.dumps(sys.argv[1:]))" %*\n')
                proc, job = pc.spawn_isolated_popen([str(batch), *flags], cwd=tmp,
                                                    env=dict(os.environ, BRIDGE_PYTHON=sys.executable),
                                                    stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=None)
                try:
                    self.assertEqual(json.loads(proc.communicate(timeout=10)[0]), flags)
                    self.assertEqual(proc.returncode, 0)
                finally:
                    pc.close_handle(job)
                    proc.wait(timeout=3)


class PosixLogic(unittest.TestCase):
    @unittest.skipIf(pc.IS_WINDOWS, 'POSIX priority helper')
    def test_priority_helper_failure_reaps_before_return_and_closes_pipes(self):
        popen = subprocess.Popen
        for setup, failure in (
                ('import os\ndef deny(n): raise PermissionError\nos.nice = deny\n' + pc._NICE_EXEC, PermissionError),
                ('import os\nos.nice = lambda n: 0\n' + pc._NICE_EXEC, OSError),
                ('raise SystemExit(19)', OSError),
                ('import time\ntime.sleep(30)', TimeoutError)):
            children = []
            def spawn(*args, **kwargs):
                children.append(popen(*args, **kwargs))
                return children[-1]
            with self.subTest(setup=setup), mock.patch.object(pc, '_NICE_EXEC', setup), \
                    mock.patch.object(subprocess, 'Popen', side_effect=spawn):
                with self.assertRaises(failure):
                    pc.spawn_isolated_popen(['/missing-engine'], cwd=None, env={}, nice=1,
                                            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                            startup_timeout=0.2 if failure is TimeoutError else 5)
                proc, = children
                self.assertIsNotNone(proc.returncode)
                self.assertTrue(all(s.closed for s in (proc.stdin, proc.stdout, proc.stderr)))

    @unittest.skipIf(pc.IS_WINDOWS, 'POSIX')
    def test_priority_requires_absolute_paths_and_never_accepts_a_raise(self):
        with mock.patch.object(subprocess, 'Popen') as popen:
            for binary, nice in (('tool', 1), (sys.executable, -1), (sys.executable, 20)):
                with self.subTest(binary=binary, nice=nice), self.assertRaises(ValueError):
                    pc.spawn_isolated_popen([binary], cwd=None, env={}, stdin=None,
                                            stdout=None, stderr=None, nice=nice)
            popen.assert_not_called()

    @unittest.skipIf(pc.IS_WINDOWS, 'POSIX')
    def test_leader_exits_during_graceful_drain(self):
        leader = dict(pid=42, pgid=42, uid=pc.current_user_id(), started='first')
        alive = {42: leader, 43: dict(leader, pid=43, started='second')}

        def members(pgid):
            if flag.exists():
                alive.pop(42, None)
            return list(alive)

        def identity(pid):
            return ('alive', alive[pid]) if pid in alive else ('dead', None)

        def send(pgid, sig):
            self.assertEqual(list(alive), [43])
            if sig == signal.SIGKILL:
                alive.pop(43)

        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch.object(os, 'getpid', return_value=100), \
                mock.patch.object(os, 'getpgrp', return_value=100), \
                mock.patch.object(pc, '_group_members', side_effect=members), \
                mock.patch.object(pc, 'process_identity', side_effect=identity), \
                mock.patch.object(os, 'killpg', side_effect=send) as killpg:
            flag = Path(tmp) / 'pause'
            result = pc.settle_process_tree(42, expected_identity=leader, graceful_pause_file=flag,
                                            drain_sec=0.01, grace_sec=0)
            self.assertEqual(flag.read_bytes(), b'')
            self.assertEqual(result, 'dead')
            self.assertEqual(killpg.call_args_list, [mock.call(42, signal.SIGTERM), mock.call(42, signal.SIGKILL)])
            self.assertFalse(alive)

    @unittest.skipIf(pc.IS_WINDOWS, 'POSIX')
    def test_orphan_authorization(self):
        uid = pc.current_user_id()
        leader = dict(pid=42, pgid=42, uid=uid, started='first')
        child = dict(leader, pid=43)
        foreign = str(int(uid) + 1)
        for expected, allow, mixed, result in (
                (leader, False, False, 'dead'),
                (dict(leader, pgid=45), False, False, 'unknown'),
                (dict(leader, uid=foreign), False, False, 'unknown'),
                (dict(pid=42), True, False, 'dead'),
                (leader, True, True, 'unknown')):
            rows = f'43 42 {uid} S\n'
            if mixed:
                rows += f'44 42 {foreign} S\n'
            listing = subprocess.CompletedProcess([], 0, rows)

            def send(pgid, sig):
                if sig:
                    listing.stdout = f'45 45 {uid} S\n'

            def identity(pid):
                return ('alive', child) if pid == 43 else ('dead', None)

            with self.subTest(expected=expected, mixed=mixed), \
                    mock.patch.object(os, 'getpid', return_value=100), \
                    mock.patch.object(os, 'getpgrp', return_value=100), \
                    mock.patch.object(os, 'killpg', side_effect=send) as killpg, \
                    mock.patch.object(pc, '_ps', return_value=listing), \
                    mock.patch.object(pc, 'process_identity', side_effect=identity):
                self.assertEqual(pc.settle_process_tree(42, expected_identity=expected,
                                                       allow_orphan_group=allow, grace_sec=0), result)
                signals = [c.args for c in killpg.call_args_list if c.args[1]]
                self.assertEqual(signals, [(42, signal.SIGTERM)] if result == 'dead' else [])

    @unittest.skipIf(pc.IS_WINDOWS, 'POSIX')
    def test_ps_and_pgrep(self):
        result = subprocess.CompletedProcess([], 0, 'Ss 501 42   Tue Dec  3 01:02:03 2024\n')
        with mock.patch.object(subprocess, 'run', return_value=result) as run:
            state, info = pc.process_identity(42)
            self.assertEqual(run.call_args.args[0][1:], ['-p', '42', '-o', 'stat=,uid=,pgid=,lstart='])
            self.assertEqual(state, 'alive')
            self.assertEqual(info, dict(pid=42, uid='501', pgid=42, started='Tue Dec 3 01:02:03 2024'))
            self.assertTrue(pc.identity_matches(info, dict(info)))
            self.assertFalse(pc.identity_matches(info, dict(info, pgid=43)))
            result.stdout = 'Z' + result.stdout
            self.assertEqual(pc.process_identity(42), ('dead', None))
            result.stdout = ''
            self.assertEqual(pc.process_identity(42), ('unknown', None))
            self.assertTrue(pc.process_name_running('literal.a+'))
            self.assertEqual(run.call_args.args[0][1:], ['-x', '--', r'literal\.a\+'])
            run.side_effect = PermissionError()
            self.assertEqual(pc.process_identity(42), ('unknown', None))


class WindowsLogic(unittest.TestCase):
    HANDLE = 0x123456789 if ct.sizeof(ct.c_void_p) == 8 else 0x1234567

    def test_state_base_acl_grants(self):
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
            with self.assertRaises(PermissionError):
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
        for trusted in (22, 26):
            self.security.IsWellKnownSid.side_effect = lambda sid, kind: kind == trusted
            check()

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

    def test_paths(self):
        for name in ('C:/dir', 'd:\\', r'\\server\share', r'\\server\share\dir', '//host/share/dir'):
            self.assertTrue(pc.is_abs_path(name), name)
        for name in ('', 'C:foo', 'C:', r'\foo', '/foo', r'\\host', r'\\.\nul', 'dir'):
            self.assertFalse(pc.is_abs_path(name), name)
        self.assertTrue(pc.paths_equal('C:/Foo/../BAR/', 'c:\\bar'))
        self.assertTrue(pc.paths_equal(r'\\Host\SHARE\Dir', '//host/share/dir'))
        self.assertFalse(pc.paths_equal(r'C:\foo', r'C:foo'))
        self.assertEqual(pc.normalize_path_key('D:/a/b'), r'd:\a\b')

    def test_find_and_prepare(self):
        env = {'PATH': r'.;relative;C:bad;\root;C:\tools', 'ComSpec': r'C:\Windows\System32\cmd.exe'}
        with mock.patch.object(os.path, 'isfile', side_effect=lambda p: p.endswith(('.bat', '.cmd'))) as exists, \
                mock.patch.object(os, 'access', return_value=True):
            self.assertEqual(pc.find_executable('cli', env['PATH']), r'C:\tools\cli.cmd')
            self.assertEqual(exists.call_args_list, [mock.call(r'C:\tools\cli.exe'), mock.call(r'C:\tools\cli.cmd')])
            command, exe = pc.prepare_windows_command(['cli', '-c', 'model_reasoning_effort="high"'], env)
            self.assertEqual(exe, env['ComSpec'])
            self.assertEqual(command, r'"C:\Windows\System32\cmd.exe" /d /e:on /v:off /c ""C:\tools\cli.cmd" "-c" model_reasoning_effort=\"high\""')
        args = [r'C:\bin\cli.exe', '%var%', 'a|b', '"', 'foo&calc']
        self.assertEqual(pc.prepare_windows_command(args, env), (args, None))

    def test_batch_settings(self):
        for ext in ('.cmd', '.bat'):
            binary = r'C:\Program Files (x86)\cli' + ext
            command, exe = pc.prepare_windows_command([binary, *_BATCH_FLAGS], {})
            self.assertEqual(command, f'"{exe}" /d /e:on /v:off /c ""{binary}" '
                             r'"-c" model_reasoning_effort=\"high\" "C:\Program Files (x86)\demo" '
                             r'"--settings" {\"permissions\":{\"deny\":[\"mcp(*)\"]}} '
                             r'"--settings" {\"disableAllHooks\":true,\"sandbox\":{\"enabled\":true}}"')

    def test_batch_model_tokens(self):
        for ext in ('.cmd', '.bat'):
            binary = r'C:\Work\cli' + ext
            with self.subTest(ext=ext):
                command, _ = pc.prepare_windows_command([binary, *_BATCH_FLAGS, *_BATCH_MODELS], {})
                self.assertTrue(command.endswith(r'model=\"openai/gpt-6.1-sol\" model=\"provider/model:latest#high\""'))
            for value in ('../escape', 'a..b', 'a//b', '', '-bad', 'a b', 'a(b)'):
                with self.subTest(ext=ext, value=value), self.assertRaisesRegex(
                        ValueError, 'unsupported quoted or JSON argument'):
                    pc.prepare_windows_command([binary, f'model="{value}"'], {})
            for value in ('a&whoami', 'a%TEMP%'):
                with self.subTest(ext=ext, value=value), self.assertRaisesRegex(ValueError, 'shell metacharacters'):
                    pc.prepare_windows_command([binary, f'model="{value}"'], {})

    def test_batch_rejections(self):
        for ext in ('.CMD', '.bat'):
            binary = r'C:\Program Files\cli' + ext
            for arg in ('\r', 'x\ny', 'x\0y'):
                with self.assertRaisesRegex(ValueError, 'control characters not allowed for Windows batch wrapper'):
                    pc.prepare_windows_command([binary, arg], {})
            for arg in ('foo&calc', 'foo|whoami', '%COMSPEC%', 'foo" & echo pwned', '%', '!var!',
                        '<a', '>b', 'ab^', '"', 'a="x"&z', 'a="x%var%"', 'a="a b"',
                        '{"a": true}', '{"a":"two words"}', '{"a":(true)}', '{"a()":true}',
                        '{"a":{"()":0}}', '{"a":}', '["mcp(*)"]', r'{"a":"b\"c"}', r'{"a":"b\\c"}',
                        *('{"a":"' + c + '"}' for c in '%!&|<>^')):
                with self.subTest(arg=arg), self.assertRaises(ValueError):
                    pc.prepare_windows_command([binary, arg], {})
            command, exe = pc.prepare_windows_command([binary, 'two words', '', 'end\\'], {})
            self.assertIn(r'"two words" "" "end\\"', command)
            self.assertTrue(exe.endswith('cmd.exe'))
            with self.assertRaises(ValueError):
                pc.prepare_windows_command([binary], {'COMSPEC': 'cmd.exe'})

    def test_locks(self):
        with mock.patch.object(pc, '_stream_handle', return_value=self.HANDLE):
            for exclusive, nonblock, expected in ((False, False, 0), (True, False, 2),
                                                  (False, True, 1), (True, True, 3)):
                pc.lock_file(1, exclusive=exclusive, nonblocking=nonblock)
                args = self.kernel.LockFileEx.call_args.args
                self.assertEqual(args[:-1], (self.HANDLE, expected, 0, 1, 0))
                self.assertEqual((args[-1]._obj.offset, args[-1]._obj.offset_high), (0, 0))
            pc.unlock_file(1)
            self.assertEqual(self.kernel.UnlockFileEx.call_args.args[:-1], (self.HANDLE, 0, 1, 0))
            self.kernel.LockFileEx.return_value = 0
            for code in (33, 997):
                self.error.return_value = code
                with self.assertRaises(BlockingIOError):
                    pc.lock_file(1, nonblocking=True)

    def test_lock_handle_reparse(self):
        self.kernel.CreateFileW.return_value = self.HANDLE
        self.kernel.GetFileType.return_value = 1
        self.kernel.GetFileInformationByHandle.side_effect = self._file_info(0x400)
        with self.assertRaises(PermissionError):
            pc.open_lock_file(r'C:\lock', readonly=True, create=False)
        self.kernel.CloseHandle.assert_called_once_with(self.HANDLE)
        self.assertEqual(self.kernel.CreateFileW.call_args.args[2:6], (7, None, 3, 0x200000))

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

    def test_recursive_delete_shared_backoff_and_replacement(self):
        def busy(code):
            error = OSError('busy')
            error.winerror = code
            return error

        directory = pc._FileInfo(attributes=0x10, volume=4, index_low=21)
        file = pc._FileInfo(volume=4, index_low=22)
        root = pc.PinnedDir(handle=10)
        disposition = self.kernel.SetFileInformationByHandle
        for replaced in (False, True):
            with self.subTest(replaced=replaced), mock.patch.object(pc.time, 'sleep') as sleep, \
                    mock.patch.object(pc.PinnedDir, '_verify_parent') as verify, \
                    mock.patch.object(pc.PinnedDir, '_open_child', side_effect=[
                        (11, directory, 'sub'), (13, file, 'leaf')]), \
                    mock.patch.object(pc, '_file_info', side_effect=lambda h: file if h == 13 else directory), \
                    mock.patch.object(pc, '_final_path', side_effect=lambda h: 'leaf' if h == 13 else 'sub'):
                children = [pc.PinnedDir(handle=20+i, identity=directory.identity) for i in range(5)]
                for i, child in enumerate(children):
                    child.listdir = mock.Mock(return_value=[] if i else ['leaf'])
                if replaced:
                    children[1].identity = (4, 99)
                root.open_subdir = mock.Mock(side_effect=children)
                disposition.reset_mock()
                disposition.side_effect = [busy(5), busy(32), 1] + [busy(145)] * 5
                with self.assertRaisesRegex(OSError, 'replaced' if replaced else 'busy'):
                    root.remove_tree_entry('sub')
                self.assertEqual(sleep.call_count, 3 if replaced else 5)
                self.assertLessEqual(sum(c.args[0] for c in sleep.call_args_list), 1.5)
                self.assertGreater(verify.call_count, sleep.call_count)
                self.assertEqual(disposition.call_count, 4 if replaced else 7)
                self.kernel.CloseHandle.assert_any_call(11)
                self.kernel.CloseHandle.assert_any_call(13)

    def test_inspect_local_junction_without_target_lookup(self):
        for target in (r'\??\C:\missing', r'\??\d:\deps\缓存', '\\??\\Z:\\'):
            with self.subTest(target=target):
                self.assertTrue(self._inspect(target))
        for target in ('\\??\\Volume{1234}\\', r'\??\UNC\server\share', r'\\server\share',
                       r'\\?\C:\deps', r'\Device\HarddiskVolume1', r'\??\C:deps', r'\??\1:\deps',
                       r'C:\deps', r'..\deps', r'\??\C:\a' + '\0b'):
            with self.subTest(target=target):
                self.assertFalse(self._inspect(target))

    def test_inspect_refuses_other_tags_types_and_moved_child(self):
        for invalid in (dict(tag=0xA000000C), dict(tag=0x8000001B), dict(tag=123),
                        dict(attrs=0x400), dict(attrs=0x10), dict(tag_attrs=0x400), dict(tag_attrs=0x10),
                        dict(file_type=2), dict(final=r'\\?\C:\other\link'), dict(final=r'\\?\C:\root\moved')):
            with self.subTest(invalid=invalid):
                self.assertFalse(self._inspect(**invalid))
                self.kernel.DeviceIoControl.assert_not_called()
        with self.assertRaises(OSError):
            self._inspect(ok=False)

    def test_inspect_malformed_reparse_data(self):
        raw = r'\??\C:\deps'.encode('utf-16-le')
        size = 8 + len(raw)
        for values in ((0xA000000C, size, 0, len(raw)), (0xA0000003, size + 2, 0, len(raw)),
                       (0xA0000003, size - 2, 0, len(raw)), (0xA0000003, size, 0, 0),
                       (0xA0000003, size, 1, 2), (0xA0000003, size, 0, 3),
                       (0xA0000003, size, 65534, 2), (0xA0000003, size, 0, 65534)):
            tag, length, start, count = values
            data = struct.pack('<I6H', tag, length, 0, start, count, 0, 0) + raw
            with self.subTest(values=values):
                self.assertFalse(self._inspect(payload=data))
        for count in (0, 15, 16385):
            self.assertFalse(self._inspect(returned=count))
        data = struct.pack('<I6H', 0xA0000003, size, 0, 0, len(raw), 0, 0) + raw[:-2] + b'\0\xd8'
        self.assertFalse(self._inspect(payload=data))

    def test_inspect_parent_replacement_and_generic_refusal(self):
        self.kernel.CreateFileW.return_value = self.HANDLE
        self.kernel.GetFileType.return_value = 1
        self.kernel.GetFileInformationByHandle.side_effect = self._file_info(0x410)
        with pc.PinnedDir(handle=10, final_path=r'\\?\C:\root') as pin, \
                mock.patch.object(pin, '_verify_parent') as verify, \
                mock.patch.object(pc, '_final_path', return_value=r'\\?\C:\root\link'):
            with self.assertRaises(ValueError):
                pc.inspect_directory_junction(pin, '../link')
            verify.side_effect = [None, PermissionError('replaced')]
            with self.assertRaises(PermissionError):
                pc.inspect_directory_junction(pin, 'link')
            self.kernel.CloseHandle.assert_called_once_with(self.HANDLE)
            verify.side_effect = None
            for action in (pin.open_subdir, pin.remove_tree_entry, lambda n: pin.read_regular_file(n, max_bytes=1)):
                with self.assertRaises(PermissionError):
                    action('link')
            self.kernel.DeviceIoControl.assert_not_called()
            self.kernel.SetFileInformationByHandle.assert_not_called()
        with self.assertRaises(ValueError):
            pc.inspect_directory_junction(pin, 'link')

    def test_junction(self):
        self.kernel.GetFileAttributesW.side_effect = [16, 16, 0x410, 0x410]
        with self.assertRaises(PermissionError):
            pc.open_pinned_dir(r'C:\app\junction\jobs')
        self.assertTrue(pc.is_reparse_point(r'C:\app\junction'))
        self.kernel.CreateFileW.assert_not_called()

    def test_short_path(self):
        short = r'C:\Work\LONGDI~1\Temp'
        long = r'C:\Work\longdirectory\Temp'
        self.kernel.GetFileAttributesW.return_value = 16
        self.kernel.CreateFileW.return_value = self.HANDLE
        self.kernel.GetFileType.return_value = 1
        self.kernel.GetFileInformationByHandle.side_effect = self._file_info(16)
        with mock.patch.object(pc, '_final_path', return_value='\\\\?\\' + long):
            with pc.open_pinned_dir(short):
                self.assertEqual(self.kernel.CreateFileW.call_args.args[0], long)
                self.assertEqual(self.kernel.GetFileAttributesW.call_args_list,
                                 [mock.call(p) for p in ('C:\\', r'C:\Work', r'C:\Work\longdirectory', long)])
            self.kernel.GetLongPathNameW.reset_mock()
            with self.assertRaises(PermissionError):
                pc.open_pinned_dir(short, allow_top_level_alias=False)
            self.kernel.GetLongPathNameW.assert_not_called()
        self.kernel.GetFileAttributesW.side_effect = [16, 16, 0x410]
        with self.assertRaises(PermissionError):
            pc.open_pinned_dir(short)

    def test_private_directory_sharing(self):
        self.kernel.GetFileAttributesW.return_value = 16
        self.kernel.CreateFileW.return_value = self.HANDLE
        self.kernel.GetFileType.return_value = 1
        self.kernel.GetFileInformationByHandle.side_effect = self._file_info(16)
        with mock.patch.object(pc, '_private_attributes', return_value=nullcontext(None)), \
                mock.patch.object(pc, '_verify_handle'), mock.patch.object(pc, '_set_private_dacl'):
            pc.ensure_private_dir(r'C:\Work\demo\private')
        self.assertEqual([call.args[2] for call in self.kernel.CreateFileW.call_args_list], [7, 7, 3])

    def test_directory_handle_and_identity(self):
        self.kernel.GetFileAttributesW.return_value = 16
        self.kernel.CreateFileW.return_value = self.HANDLE
        self.kernel.GetFileType.return_value = 1
        self.kernel.GetFileInformationByHandle.side_effect = self._file_info(16)
        with mock.patch.object(pc, '_final_path', return_value=r'\\?\C:\state'):
            with pc.open_pinned_dir(r'C:\state') as pin:
                self.assertEqual(pin.identity, (4, 21))
                self.assertEqual(self.kernel.CreateFileW.call_args.args[1:6], (129, 7, None, 3, 0x2200000))
                pin.identity = (4, 22)
                with self.assertRaises(PermissionError):
                    pin.read_regular_file('data', max_bytes=20)
                self.kernel.ReadFile.assert_not_called()
        self.assertEqual(self.kernel.CloseHandle.call_count, 2)

    def test_list_by_handle(self):
        data = 'file.json'.encode('utf-16-le')
        def populate(handle, kind, buf, size):
            self.assertEqual(handle, self.HANDLE)
            if kind == 10:
                return 0
            self.assertEqual(kind, 11)
            pc._DWORD.from_buffer(buf, 60).value = len(data)
            buf[104:104 + len(data)] = data
            return 1
        self.error.return_value = 18
        self.kernel.GetFileInformationByHandleEx.side_effect = populate
        with pc.PinnedDir(handle=self.HANDLE) as pin:
            self.assertEqual(pin.listdir(), ['file.json'])

    def test_delete_refuses_moved_entry(self):
        self.kernel.GetFileType.return_value = 1
        self.kernel.GetFileInformationByHandle.side_effect = self._file_info(0)
        self.kernel.CreateFileW.return_value = self.HANDLE
        directory = pc.PinnedDir(handle=10, final_path=r'\\?\C:\state')
        paths = [r'\\?\C:\state\entry', r'\\?\C:\other\entry']
        with directory, mock.patch.object(directory, '_verify_parent'), \
                mock.patch.object(pc, '_final_path', side_effect=paths):
            with self.assertRaises(PermissionError):
                directory.remove_tree_entry('entry')
            self.assertEqual(self.kernel.CreateFileW.call_args.args[2], 3)
            self.kernel.SetFileInformationByHandle.assert_not_called()
            self.kernel.CloseHandle.assert_called_with(self.HANDLE)

    def test_admin_ownership_requires_elevation_and_membership(self):
        self.security.EqualSid.return_value = 1
        def duplicate(handle, level, result):
            result._obj.value = self.HANDLE
            return 1
        self.security.DuplicateToken.side_effect = duplicate
        with mock.patch.object(pc, '_token', return_value=nullcontext(123)):
            for elevated, member in [(0, 1), (1, 0), (1, 1)]:
                def elevation(handle, kind, result, length, size):
                    self.assertEqual(kind, 20)
                    result._obj.value = elevated
                    return 1
                def membership(handle, sid, result):
                    self.assertEqual(handle, self.HANDLE)
                    result._obj.value = member
                    return 1
                self.security.GetTokenInformation.side_effect = elevation
                self.security.CheckTokenMembership.side_effect = membership
                self.assertEqual(pc._admin_owner(99), bool(elevated and member))
        self.assertEqual(self.security.CheckTokenMembership.call_count, 2)
        self.assertEqual(self.kernel.CloseHandle.call_count, 2)
        self.assertEqual(self.kernel.LocalFree.call_count, 3)

    def test_read_boundaries(self):
        self.kernel.GetFileType.return_value = 1
        self.kernel.CreateFileW.return_value = self.HANDLE
        self.kernel.GetFileInformationByHandle.side_effect = self._file_info(0)
        directory = pc.PinnedDir(handle=10, final_path=r'\\?\C:\app\jobs', identity=(4, 21))
        with directory, mock.patch.object(directory, '_verify_parent'):
            for file_type, attrs, final in [(2, 0, r'\\?\C:\app\jobs\x'),
                                            (1, 0x400, r'\\?\C:\app\jobs\x'),
                                            (1, 16, r'\\?\C:\app\jobs\x'),
                                            (1, 0, r'\\?\C:\app\jobs2\x')]:
                self.kernel.GetFileType.return_value = file_type
                self.kernel.GetFileInformationByHandle.side_effect = self._file_info(attrs)
                with mock.patch.object(pc, '_final_path', return_value=final), self.assertRaises(PermissionError):
                    directory.read_regular_file('x', max_bytes=3)
                self.kernel.CloseHandle.assert_called_with(self.HANDLE)
            self.kernel.ReadFile.assert_not_called()
            self.assertEqual(self.kernel.CreateFileW.call_args.args[1:6], (0x80000000, 7, None, 3, 0x200000))
        self.kernel.CloseHandle.assert_called_with(10)

    def test_final_path_and_read(self):
        expected = r'\\?\C:\root\file'
        def path(handle, buf, size, flags):
            if not size:
                return len(expected) + 1
            buf.value = expected
            return len(expected)
        self.kernel.GetFinalPathNameByHandleW.side_effect = path
        self.assertEqual(pc._final_path(self.HANDLE), expected)

        def read(handle, buf, length, count, overlapped):
            count._obj.value = 1
            buf[0] = b'a'
            return 1
        self.kernel.ReadFile.side_effect = read
        with self.assertRaises(ValueError):
            pc._read_windows(self.HANDLE, 3)
        self.assertEqual(self.kernel.ReadFile.call_count, 4)

    def test_creation_identity(self):
        self.kernel.OpenProcess.return_value = self.HANDLE
        def status(handle, result):
            result._obj.value = 259
            return 1
        def times(handle, created, *rest):
            created._obj[0] = (1 << 55) + self.kernel.GetProcessTimes.call_count
            return 1
        self.kernel.GetExitCodeProcess.side_effect = status
        self.kernel.GetProcessTimes.side_effect = times
        with mock.patch.object(pc, '_sid_string', return_value='S-1-5-21-1'):
            state, expected = pc.process_identity(78)
            self.assertEqual(state, 'alive')
            self.assertEqual(expected, dict(uid='S-1-5-21-1', pid=78, pgid=78, started=f'win:{(1 << 55) + 1}'))
            self.assertFalse(pc.identity_matches(expected, pc.process_identity(78)[1]))
            self.assertEqual(pc.settle_process_tree(78, expected_identity=expected), 'unknown')
        self.kernel.TerminateProcess.assert_not_called()
        self.kernel.CloseHandle.assert_called_with(self.HANDLE)
        self.kernel.OpenProcess.return_value = None
        for error, state in [(87, 'dead'), (5, 'unknown')]:
            self.error.return_value = error
            self.assertEqual(pc.process_identity(78), (state, None))

    def test_toolhelp_literal(self):
        self.kernel.CreateToolhelp32Snapshot.return_value = self.HANDLE
        def entry(name):
            def populate(snapshot, ref):
                ref._obj.exe = name
                return 1
            return populate
        self.kernel.Process32FirstW.side_effect = entry('other.exe')
        self.kernel.Process32NextW.side_effect = entry('Tool.Exe')
        self.assertTrue(pc.process_name_running('tool'))
        self.assertTrue(pc.process_name_running('TOOL.exe'))
        self.kernel.Process32NextW.side_effect = None
        self.kernel.Process32NextW.return_value = 0
        for pattern in ('oth', 'oth.*', 'o.her'):
            self.assertFalse(pc.process_name_running(pattern))
        self.kernel.CloseHandle.assert_called_with(self.HANDLE)

    def test_token_sid_and_cleanup(self):
        sid = ct.create_unicode_buffer('S-1-5-21-123')
        def token(process, flags, out):
            out._obj.value = self.HANDLE
            return 1
        def query(handle, kind, buf, length, size):
            size._obj.value = 32
            if buf is None:
                return 0
            ct.c_void_p.from_buffer(buf).value = 1234
            return 1
        def convert(pointer, out):
            self.assertEqual(pointer, 1234)
            out._obj.value = ct.addressof(sid)
            return 1
        self.error.return_value = 122
        self.security.OpenProcessToken.side_effect = token
        self.security.GetTokenInformation.side_effect = query
        self.security.ConvertSidToStringSidW.side_effect = convert
        self.assertEqual(pc.current_user_id(), sid.value)
        self.kernel.LocalFree.assert_called_once()
        self.kernel.CloseHandle.assert_called_once_with(self.HANDLE)
        self.security.OpenProcessToken.side_effect = None
        self.security.OpenProcessToken.return_value = 0
        with self.assertRaises(OSError):
            pc.current_user_id()

    def test_job_status(self):
        self.kernel.OpenJobObjectW.return_value = None
        for error, state in [(2, 'dead'), (5, 'unknown')]:
            self.error.return_value = error
            self.assertEqual(pc.query_job_object_pids('test'), (state, []))
        self.kernel.OpenJobObjectW.return_value = self.HANDLE
        def query(job, kind, buf, size, returned):
            (pc._DWORD * 2).from_buffer(buf)[:] = (2, 2)
            (pc._SIZE * 2).from_buffer(buf, 8)[:] = (123, 456)
            return 1
        self.kernel.QueryInformationJobObject.side_effect = query
        self.assertEqual(pc.query_job_object_pids('test'), ('alive', [123, 456]))
        self.kernel.CloseHandle.assert_called_once_with(self.HANDLE)
        self.assertTrue(pc.terminate_job_object(self.HANDLE))
        self.kernel.TerminateJobObject.assert_called_with(self.HANDLE, 1)
        self.kernel.CloseHandle.assert_called_once()

    def test_job_limits_and_collision(self):
        self.kernel.CreateJobObjectW.return_value = self.HANDLE
        with mock.patch.object(ct, 'set_last_error', create=True), \
                mock.patch.object(pc, 'current_user_id', return_value='S-1-5-21-123'):
            self.error.return_value = 0
            for enabled, flag in [(True, 0x2000), (False, 0)]:
                job = pc.create_job_object('test', kill_on_close=enabled)
                args = self.kernel.SetInformationJobObject.call_args.args
                self.assertEqual(args[0:2], (self.HANDLE, 9))
                self.assertEqual(args[2]._obj.basic.flags, flag)
                self.assertEqual(self.security.ConvertStringSecurityDescriptorToSecurityDescriptorW.call_args.args[0],
                                 'D:P(A;OICI;FA;;;S-1-5-21-123)(A;OICI;FA;;;SY)')
                pc.close_handle(job)
            self.error.return_value = 183
            with self.assertRaises(FileExistsError):
                pc.create_job_object('test')
            self.assertEqual(self.kernel.CloseHandle.call_count, 3)
            self.assertEqual(self.kernel.SetInformationJobObject.call_count, 2)

    def test_nice_preserves_idle_parent_and_suspended_assignment(self):
        with mock.patch.object(subprocess, 'CREATE_NEW_PROCESS_GROUP', 512, create=True), \
                mock.patch.object(subprocess, 'CREATE_NO_WINDOW', 0x8000000, create=True), \
                mock.patch.object(subprocess, 'BELOW_NORMAL_PRIORITY_CLASS', 0x4000, create=True), \
                mock.patch.object(subprocess, 'IDLE_PRIORITY_CLASS', 0x40, create=True), \
                mock.patch.object(subprocess, 'Popen') as popen, \
                mock.patch.object(pc, 'create_job_object', return_value=self.HANDLE), \
                mock.patch.object(pc, 'assign_process_to_job') as assign, \
                mock.patch.object(pc, '_resume_primary_thread') as resume:
            for parent, expected in ((0x20, 0x4000), (0x40, 0x40)):
                with self.subTest(parent=parent):
                    self.kernel.GetPriorityClass.return_value = parent
                    proc, job = pc.spawn_isolated_popen([r'C:\tools\cli.exe'], cwd=None, env={}, nice=19,
                                                        stdin=None, stdout=None, stderr=None)
                    self.assertEqual(popen.call_args.kwargs['creationflags'], 0x8000204 | expected)
                    self.assertNotIn('nice', popen.call_args.kwargs)
                    assign.assert_called_with(job, proc)
                    resume.assert_called_with(proc.pid)

    def test_spawn_assignment_failure(self):
        def launch():
            return pc.spawn_isolated_popen(['cli'], cwd=None, env={'PATH': r'C:\tools'},
                                           stdin=None, stdout=subprocess.PIPE, stderr=None)
        with mock.patch.object(subprocess, 'CREATE_NEW_PROCESS_GROUP', 512, create=True), \
                mock.patch.object(subprocess, 'CREATE_NO_WINDOW', 0x8000000, create=True), \
                mock.patch.object(subprocess, 'Popen') as popen, \
                mock.patch.object(pc, 'create_job_object', return_value=self.HANDLE), \
                mock.patch.object(pc, 'find_executable', return_value=r'C:\tools\cli.exe') as resolve, \
                mock.patch.object(pc, '_resume_primary_thread') as resume:
            proc = popen.return_value
            proc._handle = self.HANDLE + 1
            proc.stdin = proc.stderr = None
            self.kernel.AssignProcessToJobObject.return_value = 0
            with self.assertRaises(OSError):
                launch()
            self.kernel.AssignProcessToJobObject.assert_called_with(self.HANDLE, proc._handle)
            self.kernel.CloseHandle.assert_called_once_with(self.HANDLE)
            resolve.assert_called_once()
            resume.assert_not_called()
            proc.kill.assert_called_once()
            proc.stdout.close.assert_called_once()
            self.assertEqual(popen.call_args.kwargs['creationflags'], 0x8000204)
            self.assertTrue(popen.call_args.kwargs['close_fds'])
            self.assertFalse(popen.call_args.kwargs.get('shell'))
            self.kernel.AssignProcessToJobObject.return_value = 1
            self.assertEqual(launch(), (proc, self.HANDLE))
            resume.assert_called_once_with(proc.pid)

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

    def test_windows_job_grace_and_cooperative_drain(self):
        identity = dict(pid=123, uid='S-1-1', pgid=123, started='win:1')
        self.kernel.OpenProcess.return_value = 42
        for leader, pause, members, durations in (
                ('alive', None, [123, 456], [7, 2]),
                ('dead', 'pause', [456], [9, 7, 2]),
                ('dead', None, [], [7, 2])):
            with self.subTest(leader=leader, pause=pause, members=members), \
                    mock.patch.object(pc, '_win_process_identity', return_value=(leader, identity)), \
                    mock.patch.object(pc, 'current_user_id', return_value=identity['uid']), \
                    mock.patch.object(pc, 'query_job_object_pids', return_value=('alive', members)), \
                    mock.patch.object(pc, 'send_ctrl_break') as notify, \
                    mock.patch.object(pc, 'terminate_job_object') as terminate, \
                    mock.patch.object(pc, '_pause') as request, \
                    mock.patch.object(pc, '_wait_tree', side_effect=['alive'] * (len(durations) - 1) + ['dead']) as wait:
                result = pc.settle_process_tree(123, job_handle=self.HANDLE, graceful_pause_file=pause,
                                                drain_sec=9, grace_sec=7)
                self.assertEqual(result, 'dead')
                self.assertEqual(wait.call_args_list, [mock.call(mock.ANY, seconds) for seconds in durations])
                self.assertEqual(request.call_args_list, [mock.call(pause)] if pause else [])
                self.assertEqual(notify.call_args_list, [mock.call(123)] if leader == 'alive' else [])
                terminate.assert_called_once_with(self.HANDLE)

    def test_dead_leader_unknown_job_refuses_termination(self):
        self.kernel.OpenProcess.return_value = 42
        with mock.patch.object(pc, '_win_process_identity', return_value=('dead', None)), \
                mock.patch.object(pc, 'query_job_object_pids', return_value=('unknown', [])), \
                mock.patch.object(pc, 'terminate_job_object') as terminate, \
                mock.patch.object(pc, '_wait_tree') as wait:
            self.assertEqual(pc.settle_process_tree(123, job_handle=self.HANDLE), 'unknown')
            terminate.assert_not_called()
            wait.assert_not_called()
            self.kernel.GenerateConsoleCtrlEvent.assert_not_called()

    def test_windows_settlement_fallback(self):
        identity = dict(pid=123, uid='S-1-1', pgid=123, started='win:1')
        self.kernel.OpenProcess.return_value = self.HANDLE
        def status(h, pid):
            if self.kernel.TerminateProcess.called:
                return 'dead', None
            return 'alive', identity
        with mock.patch.object(pc, '_win_process_identity', side_effect=status), \
                mock.patch.object(pc, 'current_user_id', return_value=identity['uid']):
            self.assertEqual(pc.settle_process_tree(123, expected_identity=identity, grace_sec=0), 'dead')
            self.kernel.GenerateConsoleCtrlEvent.assert_called_once_with(1, 123)
            self.kernel.TerminateProcess.assert_called_once_with(self.HANDLE, 1)
            self.assertEqual(self.kernel.CloseHandle.call_count, 2)

    def test_replace_retries(self):
        error = PermissionError()
        error.winerror = 32
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(time, 'sleep') as wait:
            path = Path(tmp) / 'receipt'
            replace = os.replace
            calls = []
            def attempt(src, dst):
                calls.append(src)
                if len(calls) < 3:
                    raise error
                return replace(src, dst)
            with mock.patch.object(os, 'replace', side_effect=attempt):
                pc.atomic_write_bytes(path, b'finished')
            self.assertEqual(wait.call_count, 2)
            self.assertEqual(path.read_bytes(), b'finished')


if __name__ == '__main__':
    unittest.main()
