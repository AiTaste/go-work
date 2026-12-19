"""Standalone native CLI tests using only disposable Git fixtures."""

import hashlib
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest import mock

import native


class WindowsExecutableTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix='native-path-')
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.bin = self.root / 'allowed bin'
        self.bin.mkdir()
        self.target = self.root / 'tool.exe'
        self.allowed = self.bin / 'tool.exe'
        self.target.touch()
        self.allowed.touch()

    def test_git_longpaths_only_on_windows(self):
        (self.bin / 'git.exe').touch()
        for name in ('nt', 'posix'):
            platform = SimpleNamespace(name=name, devnull=os.devnull, environ={}, get_exec_path=lambda: [str(self.bin)])
            with self.subTest(name=name), mock.patch.object(native, 'os', platform), \
                    mock.patch.object(subprocess, 'run', return_value=mock.Mock(returncode=0, stderr=b'')) as run:
                native.git(self.root, 'status')
                argv = run.call_args.args[0]
                self.assertEqual(argv.count('core.longpaths=true'), int(name == 'nt'))
                if name == 'nt':
                    index = argv.index('core.longpaths=true')
                    self.assertEqual(argv[index - 1], '-c')
                    self.assertLess(index, argv.index('status'))
                self.assertNotIn('core.symlinks=false', argv)

    def test_explicit_relative_and_absolute(self):
        for program in ('./tool', './tool.exe', str(self.target)):
            with self.subTest(program=program):
                actual = native.windows_executable(self.root, program, [str(self.bin)])
                self.assertEqual(Path(actual), self.target)
        with self.assertRaises(native.Blocked):
            native.windows_executable(self.root, 'missing/tool', [str(self.bin)])

    def test_bare_requires_absolute_path_entry(self):
        previous = Path.cwd()
        self.addCleanup(os.chdir, previous)
        os.chdir(self.root)
        relative = ['', '.', self.bin.name]
        for program in ('tool', 'tool.exe'):
            with self.assertRaises(native.Blocked):
                native.windows_executable(self.root, program, relative)
            actual = native.windows_executable(self.root, program, relative + [str(self.bin)])
            self.assertEqual(Path(actual), self.allowed)

    def test_ambiguous_paths_and_batch_targets_blocked(self):
        for program in ('C:tool.exe', r'\tool.exe', 'tool.CmD. ', './tool.BAT'):
            with self.subTest(program=program), self.assertRaises(native.Blocked):
                native.windows_executable(self.root, program, [str(self.bin)])
        for suffix in ('.bAt', '.CMD'):
            with mock.patch.object(Path, 'resolve', return_value=self.allowed.with_suffix(suffix)):
                with self.assertRaisesRegex(native.Blocked, 'batch'):
                    native.windows_executable(self.root, 'tool', [str(self.bin)])


class NativeTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix='go-work-native-')
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve() / 'repo space'
        self.nested = self.root / 'nested'
        self.nested.mkdir(parents=True)
        self.local = self.root / 'local'
        self.branch = 'refs/heads/topic-A'
        self.ref = 'refs/heads/' + self.branch
        slug = hashlib.sha256(self.branch.encode()).hexdigest()
        self.lock = self.local / 'locks' / f'landing-{slug}.lock'
        self.owner = self.lock / 'owner'
        self.args = ['--repo', str(self.nested), '--branch', self.branch]
        env = {k: v for k, v in native.environment().items() if not k.startswith('AI_BRIDGE_')}
        env.update(HOME=temp.name, USERPROFILE=temp.name, XDG_CONFIG_HOME=temp.name,
                   GIT_CONFIG_NOSYSTEM='1', GIT_CONFIG_GLOBAL=os.devnull, GIT_ATTR_NOSYSTEM='1')
        patch = mock.patch.dict(os.environ, env, clear=True)
        patch.start()
        self.addCleanup(patch.stop)
        self.git('init', '--quiet', '--template=')
        self.git('symbolic-ref', 'HEAD', self.ref)
        (self.root / '.gitignore').write_bytes(b'local/\n')
        self.tracked = self.root / 'tracked'
        self.tracked.write_bytes(b'text\n')
        self.git('add', '.gitignore', 'tracked')
        self.tree = self.git('write-tree')
        self.head = self.set_head('initial')

    def git(self, *args, data=b''):
        return subprocess.run(['git', '-C', self.root, *args], input=data, check=True,
                              capture_output=True, timeout=20).stdout.decode().strip()

    def set_head(self, message):
        who = 'Fixture <test@example.invalid> 1000000000 +0000'
        raw = f'tree {self.tree}\nauthor {who}\ncommitter {who}\n\n{message}\n'
        sha = self.git('hash-object', '-w', '-t', 'commit', '--stdin', data=raw.encode())
        self.git('update-ref', self.ref, sha)
        return sha

    def cli(self, *args, code=0):
        result = subprocess.run([sys.executable, native.__file__, *args], cwd=self.nested,
                                capture_output=True, timeout=60)
        self.assertEqual(result.returncode, code, result.stderr)
        self.assertNotIn(b'Traceback', result.stderr)
        return result.stdout

    def wrap(self, script, *args, code=0):
        return self.cli('with-lock', *self.args, '--', sys.executable, '-c', script,
                        str(self.owner), *args, code=code)

    def test_read_only_root_and_exact_bare_branch(self):
        index = self.root / '.git/index'
        baseline = index.read_bytes(), index.stat().st_mtime_ns
        with mock.patch.dict(os.environ, GIT_INDEX_FILE='bogus', GIT_DIR='elsewhere'):
            for args in (['doctor'], ['preflight', *self.args]):
                result = json.loads(self.cli(*args))
                self.assertEqual(result['root'], str(self.root))
                self.assertEqual(result['branch'], self.branch)
                self.assertEqual(result['head'], self.head)
                self.assertEqual(result['lock'], str(self.lock))
        self.assertEqual((index.read_bytes(), index.stat().st_mtime_ns), baseline)
        self.assertFalse(self.local.exists())

    def test_legacy_worktree_list_requires_one_unambiguous_record(self):
        real_git = native.git
        record = f'worktree {self.root}\nHEAD {self.head}\nbranch {self.ref}\n\n'.encode()

        def legacy_git(root, *args):
            if args == ('version',):
                return b'git version 2.20.1\n'
            if args[:2] == ('worktree', 'list'):
                self.assertEqual(args, ('worktree', 'list', '--porcelain'))
                return output
            return real_git(root, *args)

        with mock.patch.object(native, 'git', side_effect=legacy_git):
            output = record
            self.assertEqual(native.checkout(self.nested)[:3], (self.root, self.branch, self.head))
            for output in (record + record, record[:-1], record.replace(b'\nHEAD', b'\nextra\nHEAD'),
                           record.replace(b'\nHEAD', b'\r\nHEAD'), record.replace(b'\nHEAD', b'\0HEAD')):
                with self.subTest(output=output), self.assertRaises(native.Blocked):
                    native.checkout(self.nested)

    def test_held_for_command_literal_argv_and_release(self):
        script = """
import sys
from pathlib import Path
owner = Path(sys.argv[1])
assert owner.parents[3] == Path.cwd()
assert owner.read_text().startswith('owner_token=')
assert sys.argv[2:] == ['a b', '--', '$HOME; &']
Path('tracked').write_bytes(b'edited')
"""
        self.wrap(script, 'a b', '--', '$HOME; &')
        self.assertFalse(self.lock.exists())
        self.assertEqual(self.tracked.read_bytes(), b'edited')

    def test_child_failure_and_launch_error(self):
        self.wrap('import sys; sys.exit(43)', code=43)
        self.assertFalse(self.lock.exists())
        self.cli('with-lock', *self.args, '--', str(self.root / 'missing'), code=2)
        self.assertFalse(self.lock.exists())
        self.cli('with-lock', *self.args, code=2)

    @unittest.skipUnless(os.name == 'nt', 'Windows CreateProcess')
    def test_windows_relative_launch_from_nested_cwd(self):
        try:
            program = os.path.relpath(sys.executable, self.root)
        except ValueError:
            self.skipTest('interpreter on another drive')
        self.cli('with-lock', *self.args, '--', program, '-c', 'raise SystemExit(37)', code=37)
        self.assertFalse(self.lock.exists())

    @unittest.skipIf(os.name == 'nt', 'POSIX signals')
    def test_interrupt_stops_group_and_retains_owner(self):
        # Only the wrapper receives SIGINT. Both descendants inherit the
        # capture pipes, so a survivor can report itself before EOF.
        grandchild = """
import os, signal, sys, time
signal.signal(signal.SIGINT, signal.SIG_IGN)
os.kill(int(sys.argv[1]), signal.SIGINT)
time.sleep(2)
print('grandchild survived')
"""
        output = self.wrap("""
import os, subprocess, sys, time
subprocess.Popen([sys.executable, '-c', sys.argv[2], str(os.getppid())])
time.sleep(2)
print('child survived')
""", grandchild, code=130)
        self.assertEqual(output, b'')
        self.assertTrue(self.owner.read_bytes().startswith(b'owner_token='))
        self.blocked('landing lock present')

    @unittest.skipIf(os.name == 'nt', 'POSIX signals')
    def test_confirmed_signal_exit(self):
        self.wrap('import os, signal; os.kill(os.getpid(), signal.SIGTERM)',
                  code=128 + signal.SIGTERM)
        self.assertFalse(self.lock.exists())

    def test_background_descendant_blocks_release(self):
        self.wrap("""
import subprocess, sys
subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(2)'])
""", code=2)
        self.assertTrue(self.owner.is_file())

    def test_uncertain_wait_retains_owner(self):
        wait = subprocess.Popen.wait

        def uncertain(proc, *args, **kwargs):
            code = wait(proc, *args, **kwargs)
            if proc.args[-1] == 'pass':
                raise OSError('uncertain wait')
            return code

        with mock.patch.object(subprocess.Popen, 'wait', uncertain), mock.patch('sys.stderr'):
            with self.assertRaisesRegex(OSError, 'uncertain wait'):
                native.run_locked(self.root, self.branch, [sys.executable, '-c', 'pass'])
        self.assertTrue(self.owner.is_file())

    def test_group_probe_failure_preserves_child_error_and_owner(self):
        with mock.patch.object(native, 'group_empty', side_effect=PermissionError), mock.patch('sys.stderr'):
            code = native.run_locked(self.root, self.branch, [sys.executable, '-c', 'raise SystemExit(31)'])
        self.assertEqual(code, 31)
        self.assertTrue(self.owner.is_file())

    def test_windows_launch_and_interrupted_job(self):
        windows = SimpleNamespace(**vars(os))
        windows.name = 'nt'
        self.local.mkdir()
        exe = self.local / 'tool.exe'
        exe.touch()
        before = native.preflight(self.root, self.branch)
        command = ['local/tool', 'literal & argument']

        def first_thread(snapshot, entry):
            entry[2], entry[3] = 43, 42
            return True

        with mock.patch.object(native, 'os', windows), \
                mock.patch.object(native, 'preflight', return_value=before), \
                mock.patch.object(native, 'line', side_effect=[self.ref, self.head]), \
                mock.patch.object(native.ctypes, 'WinDLL', create=True) as dll, \
                mock.patch.object(subprocess, 'Popen') as launch, mock.patch('sys.stderr'):
            api = dll.return_value
            api.CreateJobObjectW.return_value = 100
            api.CreateToolhelp32Snapshot.return_value = 101
            api.Thread32First.side_effect = first_thread
            api.OpenThread.return_value = 102
            api.GetProcessIdOfThread.return_value = 42
            api.ResumeThread.return_value = 1
            proc = launch.return_value
            proc.pid, proc._handle = 42, 103
            proc.returncode = None
            proc.wait.side_effect = [KeyboardInterrupt, 1]
            with self.assertRaises(KeyboardInterrupt):
                native.run_locked(self.nested, self.branch, command)
        self.assertEqual(launch.call_args.args, (command,))
        self.assertEqual(launch.call_args.kwargs['executable'], str(exe))
        self.assertEqual(launch.call_args.kwargs['cwd'], self.root)
        self.assertFalse(launch.call_args.kwargs['shell'])
        self.assertTrue(launch.call_args.kwargs['creationflags'] & 4)
        calls = [call[0] for call in api.method_calls]
        self.assertLess(calls.index('AssignProcessToJobObject'), calls.index('ResumeThread'))
        self.assertEqual(api.TerminateJobObject.call_args.args[0].value, 100)
        self.assertEqual([c.args[0].value for c in api.CloseHandle.call_args_list], [102, 101, 100])
        self.assertEqual(proc.wait.call_args_list, [mock.call(timeout=1), mock.call(timeout=5)])
        self.assertTrue(self.owner.is_file())

    @staticmethod
    def _busy(code):
        error = OSError('busy')
        error.winerror = code
        return error

    def test_windows_release_rechecks_owner_then_only_empty_lock(self):
        owner = native.acquire(self.lock)
        unlink, rmdir = self.owner.unlink, self.lock.rmdir
        with mock.patch.object(os, 'name', 'nt'), mock.patch.object(native.time, 'sleep') as sleep, \
                mock.patch.object(native, 'assert_owner', wraps=native.assert_owner) as verify, \
                mock.patch.object(Path, 'unlink', side_effect=[self._busy(5), self._busy(32), mock.DEFAULT],
                                  wraps=unlink), \
                mock.patch.object(Path, 'rmdir', side_effect=[self._busy(145), self._busy(5), self._busy(32),
                                                             mock.DEFAULT], wraps=rmdir):
            native._release_lock(self.lock, *owner)
        self.assertEqual(verify.call_count, 3)
        self.assertEqual(sleep.call_count, 5)
        self.assertFalse(self.lock.exists())

    def test_windows_release_owner_gone_after_unlink(self):
        for error in (FileNotFoundError(), self._busy(32)):
            owner = native.acquire(self.lock)
            unlink = self.owner.unlink

            def gone():
                unlink()
                raise error

            with self.subTest(error=error), mock.patch.object(os, 'name', 'nt'), \
                    mock.patch.object(native.time, 'sleep'), mock.patch.object(Path, 'unlink', side_effect=gone), \
                    mock.patch.object(native, 'assert_owner', wraps=native.assert_owner) as verify:
                native._release_lock(self.lock, *owner)
            verify.assert_called_once()
            self.assertFalse(self.lock.exists())

    def test_windows_release_never_reclaims_changed_directory(self):
        for change in ('replace', 'populate', 'owner'):
            lock = self.lock.with_suffix('.' + change)
            owner = native.acquire(lock)

            def mutate(_):
                if change == 'replace':
                    lock.rename(lock.with_suffix('.saved'))
                    lock.mkdir()
                else:
                    (lock / change).write_bytes(b'foreign')

            method = 'unlink' if change == 'owner' else 'rmdir'
            with self.subTest(change=change), mock.patch.object(os, 'name', 'nt'), \
                    mock.patch.object(native.time, 'sleep', side_effect=mutate), \
                    mock.patch.object(Path, method, side_effect=self._busy(32)) as remove, \
                    self.assertRaises(native.Blocked):
                native._release_lock(lock, *owner)
            remove.assert_called_once()
            self.assertTrue(lock.is_dir())

    def test_windows_release_unlink_does_not_retry_directory_errors(self):
        owner = native.acquire(self.lock)
        with mock.patch.object(os, 'name', 'nt'), mock.patch.object(native.time, 'sleep') as sleep, \
                mock.patch.object(Path, 'unlink', side_effect=self._busy(145)), self.assertRaises(OSError):
            native._release_lock(self.lock, *owner)
        sleep.assert_not_called()
        self.assertEqual(self.owner.read_bytes(), owner[1])

    def test_busy_lock_never_reclaimed(self):
        self.lock.mkdir(parents=True)
        self.wrap('raise SystemExit(99)', code=2)
        self.assertTrue(self.lock.is_dir())
        self.owner.write_bytes(b'old-token\n')
        self.wrap('raise SystemExit(99)', code=2)
        self.assertEqual(self.owner.read_bytes(), b'old-token\n')

    def test_competing_mkdir(self):
        acquire = native.acquire

        def race(lock):
            lock.mkdir(parents=True)
            self.owner.write_bytes(b'other')
            return acquire(lock)

        with mock.patch.object(native, 'acquire', race), self.assertRaises(FileExistsError):
            native.run_locked(self.root, self.branch, [sys.executable, '-c', 'pass'])
        self.assertEqual(self.owner.read_bytes(), b'other')

    def test_owner_drift_during_command(self):
        self.wrap("import sys; from pathlib import Path; Path(sys.argv[1]).write_bytes(b'changed')", code=2)
        self.assertEqual(self.owner.read_bytes(), b'changed')

    def test_child_error_survives_replaced_directory(self):
        self.wrap("""
import sys
from pathlib import Path
owner = Path(sys.argv[1])
lock = owner.parent
lock.rename(lock.with_suffix('.saved'))
lock.mkdir()
owner.write_bytes(b'other')
sys.exit(27)
""", code=27)
        self.assertEqual(self.owner.read_bytes(), b'other')
        self.assertTrue((self.lock.with_suffix('.saved') / 'owner').is_file())

    def test_ref_moves_at_end_of_second_probe(self):
        probe = native.preflight

        def change(repo, target, owned=None):
            result = probe(repo, target, owned)
            if owned:
                self.set_head('late move')
            return result

        with mock.patch.object(native, 'preflight', change), self.assertRaisesRegex(native.Blocked, 'changed'):
            native.run_locked(self.root, self.branch, [sys.executable, '-c', 'pass'])
        self.assertFalse(self.lock.exists())

    def test_rechecks_before_launch(self):
        probe = native.preflight
        for drift in ('head', 'status', 'owner'):
            def change(repo, target, owned=None):
                if owned and drift == 'head':
                    self.set_head('different')
                if owned and drift == 'status':
                    self.tracked.write_bytes(b'different')
                result = probe(repo, target, owned)
                if owned and drift == 'owner':
                    self.owner.write_bytes(b'foreign')
                return result

            with self.subTest(drift=drift), mock.patch.object(native, 'preflight', change):
                with self.assertRaises(native.Blocked):
                    native.run_locked(self.root, self.branch, [sys.executable, '-c', 'pass'])
                if drift == 'owner':
                    self.assertEqual(self.owner.read_bytes(), b'foreign')
                else:
                    self.assertFalse(self.lock.exists())
                self.tracked.write_bytes(b'text\n')

    def blocked(self, reason):
        with self.assertRaisesRegex(native.Blocked, reason):
            native.preflight(self.nested, self.branch)

    def test_checkout_and_hidden_index_entries(self):
        self.cli('preflight', '--branch', 'topic-A', code=2)
        for flag in ('assume-unchanged', 'skip-worktree'):
            self.git('update-index', '--' + flag, 'tracked')
            self.blocked('hidden')
            self.git('update-index', '--no-' + flag, 'tracked')
        self.git('update-ref', '--no-deref', 'HEAD', self.head)
        self.blocked('symbolic-ref')

    def test_untracked_staged_and_operation(self):
        (self.root / 'new').write_bytes(b'untracked')
        self.blocked('dirty')
        self.git('add', 'new')
        self.blocked('dirty')
        (self.root / '.git' / 'rebase-apply').mkdir()
        self.blocked('rebase-apply')
        self.assertFalse(self.local.exists())

    def test_local_must_be_ignored_and_untracked(self):
        (self.root / '.gitignore').write_bytes(b'')
        self.blocked('check-ignore')
        (self.root / '.gitignore').write_bytes(b'local/\n')
        self.local.mkdir()
        (self.local / 'tracked').write_bytes(b'')
        self.git('add', '-f', 'local/tracked')
        self.blocked('tracked local')

    def test_candidate_residue_and_refs(self):
        for name in ('worktrees.native', 'worktrees.noindex'):
            directory = self.local / name
            directory.mkdir(parents=True)
            item = directory / 'stale.owner.json'
            item.write_bytes(b'{}')
            self.blocked('residue')
            item.rename(self.local / name.replace('.', '-'))
        self.git('update-ref', 'refs/heads/ai-bridge-test/topic/task', self.head)
        self.blocked('refs')

    @unittest.skipIf(os.name == 'nt', 'symlink privileges vary')
    def test_redirected_locks(self):
        self.local.mkdir()
        (self.local / 'locks').symlink_to(self.nested, target_is_directory=True)
        self.wrap('raise SystemExit(99)', code=2)
        self.assertEqual(list(self.nested.iterdir()), [])


if __name__ == '__main__':
    unittest.main()
