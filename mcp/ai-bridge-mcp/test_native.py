"""Standalone native CLI tests using only disposable Git fixtures."""

import hashlib
import json
import os
from pathlib import Path
import shutil
import signal
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest import mock

if __package__:
    from . import native
else:
    import native


class GitProbeTests(unittest.TestCase):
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

    def test_only_successful_hint_lines_are_allowed(self):
        hint = b'hint: advice\nhint: more advice\n'
        result = subprocess.CompletedProcess([], 0, b'output', hint)
        with mock.patch.object(subprocess, 'run', return_value=result):
            self.assertEqual(native.git(self.root, 'config'), result.stdout)
            for command, code, message in (
                    ('for-each-ref', 0, b'warning: ignoring broken ref'),
                    ('ls-files', 0, b'error: index'),
                    ('status', 0, b'fatal: status'),
                    ('config', 0, b'unknown diagnostic'),
                    ('status', 1, b'')):
                result.returncode, result.stderr = code, hint + message
                with self.subTest(command=command, code=code), self.assertRaises(native.Blocked):
                    native.git(self.root, command)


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
        # The Apple shim can emit cache-write errors under a sandboxed test HOME.
        if sys.platform == 'darwin' and shutil.which('git') == '/usr/bin/git':
            tool = subprocess.run(['/usr/bin/xcrun', '--find', 'git'], capture_output=True,
                                  text=True, timeout=20)
            git = Path(tool.stdout.strip())
            if (not tool.returncode and git.is_absolute() and git.is_file()
                    and ':' not in str(git.parent) and os.access(git, os.X_OK)):
                env['PATH'] = str(git.parent) + os.pathsep + env.get('PATH', os.defpath)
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


    def blocked(self, reason):
        with self.assertRaisesRegex(native.Blocked, reason):
            native.preflight(self.nested, self.branch)

    def test_sibling_worktrees_and_main_checkout(self):
        sibling = self.root.parent / 'other checkout'
        self.git('worktree', 'add', '--quiet', '-b', 'go-workspace', str(sibling))
        self.git('worktree', 'lock', '--reason', 'offline', str(sibling))
        with self.subTest(branch='go-workspace'):
            self.assertEqual(native.preflight(self.nested, self.branch)[:3], (self.root, self.branch, self.head))
        with self.assertRaises(native.Blocked):
            native.checkout(sibling)
        self.git('branch', 'go-work/topic')
        for branch in (self.branch, 'go-work', 'go-work/topic', 'ai-bridge', 'ai-bridge/x', 'ai-bridge-x'):
            self.git('-C', str(sibling), 'symbolic-ref', 'HEAD', 'refs/heads/' + branch)
            with self.subTest(branch=branch), self.assertRaisesRegex(native.Blocked, 'candidate or target branch'):
                native.checkout(self.root)
        self.git('-C', str(sibling), 'symbolic-ref', 'HEAD', 'refs/heads/go-workspace')
        candidate = self.root.parent / 'AI-BRIDGE-review'
        self.git('worktree', 'add', '--quiet', '-b', 'feature', str(candidate))
        with self.subTest(role='target'), self.assertRaisesRegex(native.Blocked, 'invalid target checkout'):
            native.checkout(candidate)
        self.git('-C', str(candidate), 'checkout', '--quiet', '--detach')
        with self.subTest(role='sibling'), self.assertRaisesRegex(native.Blocked, 'candidate sibling worktree'):
            native.checkout(self.root)

    def test_strict_worktree_record_boundaries(self):
        main = [f'worktree {self.root}', f'HEAD {self.head}', f'branch {self.ref}', '']
        sibling = [f'worktree {self.root.parent / "other"}', f'HEAD {self.head}', 'detached']
        for version, sep in ((b'2.35', '\n'), (b'2.36', '\0')):
            for tail in (['prunable missing', '', ''], [''], ['unexpected', '', ''], ['detached', '', '']):
                output = sep.join(main + sibling + tail).encode()
                with self.subTest(version=version, tail=tail), mock.patch.object(
                        native, 'git', side_effect=[b'git version ' + version, output]):
                    if tail[0] == 'prunable missing':
                        native._check_worktrees(self.root, self.head, self.ref)
                    else:
                        with self.assertRaises(native.Blocked):
                            native._check_worktrees(self.root, self.head, self.ref)

    def test_git_driver_keys_blocked_by_presence(self):
        self.git('config', 'filter.demo.note', 'metadata')
        self.git('config', 'filter.lfs.enabled', 'true')
        native.preflight(self.nested, self.branch)
        for key in ('filter.demo.smudge', 'filter.demo.clean', 'filter.demo.required',
                    'diff.demo.command', 'diff.demo.textconv', 'merge.demo.driver'):
            with self.subTest(key=key):
                self.git('config', key, 'false' if key.endswith('.required') else '')
                with self.assertRaises(native.Blocked):
                    native._check_git_drivers(self.root)
                self.git('config', '--unset', key)
        self.git('config', 'filter.demo.process', 'fixture-driver')
        self.blocked('driver')


if __name__ == '__main__':
    unittest.main()
