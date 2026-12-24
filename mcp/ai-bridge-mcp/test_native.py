"""Standalone native CLI tests using only disposable Git fixtures."""

from contextlib import ExitStack, redirect_stderr, redirect_stdout
import hashlib
import io
import json
import os
from pathlib import Path
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest import mock

if __package__:
    # Sibling helpers use the same import root as the standalone CLI.
    with mock.patch.object(sys, 'path', [str(Path(__file__).parent), *sys.path]):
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
        if os.name != 'nt':
            for directory in (self.root.parent, self.root, self.nested):
                directory.chmod(0o755)
        self.local = self.root / 'local'
        self.branch = 'refs/heads/topic-A'
        self.ref = 'refs/heads/' + self.branch
        slug = hashlib.sha256(self.branch.encode()).hexdigest()
        self.lock = self.local / 'locks' / f'landing-{slug}.lock'
        self.owner = self.lock / 'owner'
        self.cmd = self.lock / 'cmd'
        self.recover = self.lock.with_name(f'recover-{slug}.lock')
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

    def invoke(self, *args, code=0):
        stdout, stderr = io.StringIO(), io.StringIO()
        with redirect_stdout(stdout), redirect_stderr(stderr):
            result = native.main(args)
        self.assertEqual(result, code, stderr.getvalue())
        return stderr.getvalue() if code else json.loads(stdout.getvalue() or '{}')

    @staticmethod
    def identity(pid):
        if native.pc.IS_WINDOWS:
            return 'alive', dict(pid=pid, uid='S-1-5-21-1-2-3-1001', started='win:123', pgid=pid)
        return 'alive', dict(pid=pid, uid=str(os.getuid()), started='Mon Dec 14 12:34:56 2026',
                             pgid=os.getpgrp() if pid == os.getpid() else pid)

    @staticmethod
    def scope():
        scope = dict(machine_scope='a' * 64, platform=sys.platform)
        if native.pc.IS_WINDOWS:
            scope.update(platform='windows', win_session_id=0)
        else:
            scope.update(boot_scope='b' * 64)
            if sys.platform == 'linux':
                scope.update(pid_ns='c' * 64)
        return scope

    def fixture(self, command=True):
        with ExitStack() as hold, mock.patch.object(native.pc, 'process_identity', self.identity), \
                mock.patch.object(native.si, 'local_execution_scope', return_value=self.scope()):
            record, _ = native.acquire(self.lock, hold)
            if command:
                record = native._publish_cmd(self.lock, record, 2000000001)
        return record

    def dead(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        stack.enter_context(mock.patch.object(native.si, 'local_execution_scope', return_value=self.scope()))
        stack.enter_context(mock.patch.object(native.pc, 'process_identity', return_value=('dead', None)))
        if not native.pc.IS_WINDOWS:
            stack.enter_context(mock.patch.object(os, 'killpg', side_effect=ProcessLookupError))
        stack.enter_context(mock.patch.object(native.pc, '_group_members', return_value=[]))
        stack.enter_context(mock.patch.object(native.pc, 'query_job_object_pids', return_value=('dead', [])))
        return stack

    def test_windows_release_rechecks_files_then_only_empty_lock(self):
        record = self.fixture()
        self.assertIsInstance(record.identity, native.LockIdentity)
        remove = native._remove_entry
        calls = []

        def retry(pin, name, identity, raw=None):
            calls.append(name)
            if len(calls) in (1, 3, 5):
                raise self._busy({'cmd': 32, 'owner': 5, self.lock.name: 145}[name])
            remove(pin, name, identity, raw)

        with mock.patch.object(native, 'os', mock.Mock(wraps=os, name='platform')) as platform, \
                mock.patch.object(native.time, 'sleep') as sleep, \
                mock.patch.object(native, '_verify', wraps=native._verify) as verify, \
                mock.patch.object(native, '_remove_entry', side_effect=retry):
            platform.name = 'nt'
            native._release_lock(self.lock, record)
        self.assertEqual(calls, ['cmd', 'cmd', 'owner', 'owner', self.lock.name, self.lock.name])
        self.assertEqual(verify.call_count, 4)
        self.assertEqual(sleep.call_count, 3)
        self.assertFalse(self.lock.exists())

    def test_release_refuses_replacement_and_changed_bytes(self):
        record = self.fixture()
        self.lock.rename(self.lock.with_name('previous'))
        current = self.fixture()
        with self.assertRaises(native.Blocked):
            native._release_lock(self.lock, record)
        self.cmd.write_bytes(current.cmd.replace(b'2000000001', b'2000000002'))
        with self.assertRaises(native.Blocked):
            native._release_lock(self.lock, current)
        self.assertTrue(self.cmd.exists())
        self.assertEqual(self.owner.read_bytes(), current.owner)

    def test_identity_required_before_creation(self):
        bad_birth = dict(self.identity(os.getpid())[1], started='x')
        with ExitStack() as hold:
            for state in [('unknown', None), ('dead', None), ('alive', {'pid': os.getpid()}),
                          ('alive', dict(pid=os.getpid(), started=1)), ('alive', bad_birth)]:
                with self.subTest(state=state), mock.patch.object(native.pc, 'process_identity', return_value=state), \
                        self.assertRaises(native.Blocked):
                    native.acquire(self.lock, hold)
                self.assertFalse(self.local.exists())

    @unittest.skipIf(os.name == 'nt', 'POSIX ps identity')
    def test_normalized_ps_birth_round_trip(self):
        row = f'S {os.getuid()} 123 Thu Jan  2 03:04:05 2025\n'
        with mock.patch.object(native.pc, '_ps', return_value=subprocess.CompletedProcess([], 0, row)):
            raw = native._encode(native._process_fields('cmd', 123))
        parsed = native._parse_process(native._decode(raw), 'cmd')
        self.assertEqual(parsed['started'], 'Thu Jan 2 03:04:05 2025')

    def test_foreground_sees_both_immutable_files_and_release(self):
        script = """
import json, os, pathlib, sys
owner = pathlib.Path(sys.argv[1])
cmd = owner.with_name('cmd')
seen = [os.getpid(), owner.read_text(), cmd.read_text(), sorted(p.name for p in owner.parent.iterdir())]
pathlib.Path("local/seen").write_text(json.dumps(seen))
"""
        if native.pc.process_identity(os.getpid())[0] == 'alive':
            self.wrap(script)
        else:
            # A sandbox can deny ps even for the test's own subprocess.
            with mock.patch.object(native.pc, 'process_identity', self.identity):
                self.invoke('with-lock', *self.args, '--', sys.executable, '-c', script, str(self.owner))
        pid, owner, command, files = json.loads((self.local / 'seen').read_text())
        self.assertEqual(files, ['cmd', 'owner'])
        fields = native._decode(owner.encode())
        receipt = native._decode(command.encode())
        self.assertEqual(fields['owner_format'], 'native-v2')
        self.assertEqual(fields['managed_by'], 'go-work-native')
        self.assertEqual(receipt['owner_token'], fields['owner_token'])
        self.assertEqual(int(receipt['cmd_pid']), pid)
        if native.pc.IS_WINDOWS:
            self.assertEqual(fields['win_job_name'], native._job_name(fields['owner_token']))
        else:
            self.assertEqual(int(receipt['cmd_pgid']), pid)
        self.assertFalse(self.lock.exists())
        self.assertEqual(self.recover.stat().st_size, 0)

    def test_publication_does_not_replace_owner(self):
        with ExitStack() as hold, mock.patch.object(native.pc, 'process_identity', self.identity), \
                mock.patch.object(native.si, 'local_execution_scope', return_value=None):
            record, _ = native.acquire(self.lock, hold)
            before = self.owner.stat()
            self.assertEqual(native.inspect_lock(self.lock)[0], 'unknown')
            self.assertNotIn(b'machine_scope=', record.owner)
            if native.pc.IS_WINDOWS:
                with self.assertRaises(OSError):
                    self.lock.rename(self.lock.with_name('moved'))
            fn = 'rename' if native.pc.IS_WINDOWS else 'link'
            with mock.patch.object(os, fn, wraps=getattr(os, fn)) as publish:
                record = native._publish_cmd(self.lock, record, 2000000001)
            source, dest = publish.call_args.args[:2]
            self.assertEqual(Path(source).name, '.cmd-' + native._decode(record.owner)['owner_token'])
            self.assertEqual(Path(dest).name, 'cmd')
            self.assertTrue(os.path.samestat(before, self.owner.stat()))
            self.assertEqual(self.owner.read_bytes(), record.owner)
            self.assertEqual(native.inspect_lock(self.lock)[0], 'unknown')
            for path in (self.owner, self.cmd):
                self.assertEqual(path.stat().st_nlink, 1)
                if not native.pc.IS_WINDOWS:
                    self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
        native._release_lock(self.lock, record)
        self.assertFalse(self.lock.exists())

    @unittest.skipIf(os.name == 'nt', 'POSIX pipes')
    def test_gate_eof_or_wrong_byte_never_executes(self):
        for payload in (b'', b'X'):
            with self.subTest(payload=payload), ExitStack() as stack:
                ready_r, ready_w = native._pipe(stack)
                go_r, go_w = native._pipe(stack)
                passed = ready_w.fileno(), go_r.fileno()
                argv = [sys.executable, '-I', '-S', '-c', native._EXEC_GATE, *map(str, passed),
                        sys.executable, '-c', 'raise SystemExit(42)']
                proc = stack.enter_context(subprocess.Popen(argv, pass_fds=passed, cwd=self.root))
                ready_w.close()
                go_r.close()
                self.assertEqual(native._gate_read(ready_r, native.time.monotonic() + 5), b'R')
                go_w.write(payload)
                go_w.close()
                self.assertEqual(proc.wait(timeout=5), 1)

    @unittest.skipIf(os.name == 'nt', 'POSIX exec and signals')
    def test_gate_exec_failure_and_signal_exit_code(self):
        with mock.patch.object(native.pc, 'process_identity', self.identity):
            for exe, code in ((self.root / 'missing', 127), (self.tracked, 126)):
                error = self.invoke('with-lock', *self.args, '--', str(exe), code=code)
                self.assertIn(str(exe), error)
                self.assertIn('Errno', error)
                self.assertFalse(self.lock.exists())
            self.invoke('with-lock', *self.args, '--', sys.executable, '-c',
                        'import os,signal;os.kill(os.getpid(),signal.SIGTERM)', code=128 + signal.SIGTERM)
            self.assertFalse(self.lock.exists())

    @unittest.skipIf(os.name == 'nt', 'POSIX group gate')
    def test_gate_refuses_bad_command_identity_and_timeout(self):
        def mismatch(pid):
            state, fields = self.identity(pid)
            if pid != os.getpid():
                fields['pgid'] += 1
            return state, fields

        with mock.patch.object(native.pc, 'process_identity', mismatch):
            args = ['with-lock', *self.args, '--', sys.executable, '-c', 'open("executed", "w").close()']
            self.assertIn('group', self.invoke(*args, code=2))
            with mock.patch.object(native.select, 'select', return_value=([], [], [])):
                self.assertIn('timed out', self.invoke(*args, code=2))
            self.assertFalse((self.root / 'executed').exists())
            self.assertFalse(self.lock.exists())

    def test_disposition_table(self):
        state = lambda: native.inspect_lock(self.lock)[0]
        self.assertEqual(state(), 'none')
        record = self.fixture(command=False)
        self.dead()
        self.assertEqual(state(), 'dead_reapable')
        tmp = self.lock / '.owner-pending'
        self.owner.rename(tmp)
        self.assertEqual(state(), 'malformed')
        tmp.rename(self.owner)
        if not native.pc.IS_WINDOWS:
            os.link(self.owner, tmp)
            self.assertEqual(state(), 'unknown')
            tmp.unlink()
        for name in ('.cmd-pending', 'extra'):
            other = self.lock / name
            other.touch()
            self.assertEqual(state(), 'malformed')
            other.unlink()
        with mock.patch.object(native.pc, 'process_identity', self.identity):
            published = native._publish_cmd(self.lock, record, 2000000001)
            self.assertEqual(state(), 'live')
        self.assertEqual(state(), 'dead_reapable')
        key = native._decode(record.owner)['owner_token'].encode()
        for bad in (b'', b'garbage', published.cmd[:-1], published.cmd + b'cmd_pid=12\n',
                    published.cmd.replace(key, b'0' * 64)):
            self.cmd.write_bytes(bad)
            self.assertEqual(state(), 'malformed')
        self.cmd.unlink()
        self.cmd.mkdir()
        self.assertEqual(state(), 'malformed')
        self.cmd.rmdir()
        for manual in (b'manual-owner\n', b'owner_token=old\npid=42\n',
                       record.owner.replace(b'go-work-native', b'other'),
                       record.owner.replace(self.lock.stem[8:].encode(), b'1' * 64),
                       b'owner_token=bridge\nmanaged_by=ai-bridge-mcp\njob_id=' + b'f' * 32 + b'\n'):
            self.owner.write_bytes(manual)
            self.assertEqual(state(), 'external_valid')
        self.owner.unlink()
        self.assertEqual(state(), 'malformed')

    def test_scope_and_dead_tree_proof(self):
        record = self.fixture()
        self.dead()
        scope = self.scope()
        variants = [None, dict(scope, machine_scope='d' * 64)]
        if native.pc.IS_WINDOWS:
            variants.append(dict(scope, win_session_id=1))
        elif sys.platform == 'linux':
            variants.append(dict(scope, pid_ns='d' * 64))
        for current in variants:
            with mock.patch.object(native.si, 'local_execution_scope', return_value=current):
                self.assertEqual(native.inspect_lock(self.lock)[0], 'unknown')
        self.owner.write_bytes(record.owner.replace(b'machine_scope=' + b'a' * 64 + b'\n', b''))
        self.assertEqual(native.inspect_lock(self.lock)[0], 'unknown')
        self.owner.write_bytes(record.owner)
        with mock.patch.object(native.pc, 'process_identity', side_effect=[('dead', None), ('unknown', None)]):
            self.assertEqual(native.inspect_lock(self.lock)[0], 'unknown')
        if not native.pc.IS_WINDOWS:
            with mock.patch.object(native.pc, '_group_members', return_value=[2000000002]):
                self.assertEqual(native.inspect_lock(self.lock)[0], 'live')
            with mock.patch.object(native.pc, '_group_members', side_effect=PermissionError):
                self.assertEqual(native.inspect_lock(self.lock)[0], 'unknown')
            with mock.patch.object(native.si, 'local_execution_scope', return_value=dict(scope, boot_scope='e' * 64)), \
                    mock.patch.object(native.pc, 'process_identity') as probe:
                self.assertEqual(native.inspect_lock(self.lock)[0], 'dead_reapable')
                probe.assert_not_called()

    def assert_recovery_refused(self, state, reviewed):
        before = self.owner.read_bytes(), self.cmd.read_bytes()
        self.assertEqual(native.inspect_lock(self.lock)[0], state)
        error = self.invoke('with-lock', *self.args, '--', sys.executable, '-c', 'pass', code=2)
        self.assertIn(state, error)
        preview = self.invoke('unlock-stale', *self.args)
        self.assertEqual(preview['lock_state'], state)
        self.assertFalse(preview['can_unlock'])
        self.assertIsNone(preview['token'])
        self.invoke('unlock-stale', *self.args, '--user-authorized', '--token', reviewed, code=2)
        self.assertEqual((self.owner.read_bytes(), self.cmd.read_bytes()), before)

    @unittest.skipIf(os.name == 'nt', 'POSIX process groups')
    def test_group_probe_precedes_empty_process_listing(self):
        record = self.fixture()
        self.dead()
        with mock.patch.object(native.pc, '_group_members', return_value=[]) as members:
            with mock.patch.object(os, 'killpg', return_value=None) as probe:
                self.assertEqual(native.inspect_lock(self.lock)[0], 'live')
                probe.assert_called_once_with(2000000001, 0)
            with mock.patch.object(os, 'killpg', side_effect=PermissionError):
                self.assert_recovery_refused('unknown', record.review_token(self.lock))
            members.assert_not_called()

    def test_malformed_birth_blocks_recovery_even_after_reboot(self):
        original_record = self.fixture()
        self.dead()
        scopes = [self.scope()]
        if not native.pc.IS_WINDOWS:
            scopes.append(dict(self.scope(), boot_scope='e' * 64))
        for path, field in ((self.cmd, 'cmd_started'), (self.owner, 'holder_started')):
            original = path.read_bytes()
            fields = native._decode(original)
            fields[field] = 'x'
            path.write_bytes(native._encode(fields))
            record = native.LockRecord(original_record.identity, self.owner.read_bytes(), self.cmd.read_bytes())
            for scope in scopes:
                with self.subTest(field=field, scope=scope), mock.patch.object(
                        native.si, 'local_execution_scope', return_value=scope):
                    self.assert_recovery_refused('malformed', record.review_token(self.lock))
            path.write_bytes(original)

    def test_clean_reap_serialized_through_new_owner(self):
        with mock.patch.object(os, 'getpid', return_value=2000000000):
            previous = self.fixture()

        def identity(pid):
            return ('dead', None) if pid in (2000000000, 2000000001) else self.identity(pid)

        self.dead().enter_context(mock.patch.object(native.pc, 'process_identity', side_effect=identity))
        fd = native.pc.open_persistent_lock_file(self.recover)
        try:
            native.pc.lock_file(fd, exclusive=True, nonblocking=True)
            error = self.invoke('with-lock', *self.args, '--', sys.executable, '-c', 'pass', code=2)
            self.assertIn('busy', error)
            self.assertEqual(self.owner.read_bytes(), previous.owner)
        finally:
            os.close(fd)
        original = self.recover.stat()
        publish = native.pc.acquire_landing_lock

        def guarded(*args, **kwargs):
            other = native.pc.open_persistent_lock_file(self.recover)
            try:
                with self.assertRaises(BlockingIOError):
                    native.pc.lock_file(other, exclusive=True, nonblocking=True)
                return publish(*args, **kwargs)
            finally:
                os.close(other)

        with mock.patch.object(native.pc, 'acquire_landing_lock', side_effect=guarded) as create:
            self.invoke('with-lock', *self.args, '--', sys.executable, '-c', 'pass')
            create.assert_called_once()
        self.assertFalse(self.lock.exists())
        current = self.recover.stat()
        self.assertTrue(os.path.samestat(original, current))
        self.assertEqual(current.st_size, 0)
        if not native.pc.IS_WINDOWS:
            self.assertEqual(stat.S_IMODE(current.st_mode), 0o600)
        native.preflight(self.root, self.branch)

    def test_dirty_unlock_requires_review_and_preserves_files(self):
        record = self.fixture()
        self.dead()
        self.tracked.write_bytes(b'local edits')
        args = ['unlock-stale', *self.args]
        error = self.invoke('with-lock', *self.args, '--', sys.executable, '-c', 'pass', code=2)
        self.assertIn('unlock-stale', error)
        sentinel = self.recover.stat()
        preview = self.invoke(*args)
        self.assertTrue(preview['can_unlock'])
        self.assertEqual(preview['checkout_inspection'], 'dirty')
        self.assertEqual(preview['lock_state'], 'dead_reapable')
        reviewed = preview['token']
        self.assertRegex(reviewed, '^[a-f0-9]{64}$')
        self.assertTrue(os.path.samestat(self.recover.stat(), sentinel))
        self.assertEqual(self.recover.stat().st_mtime_ns, sentinel.st_mtime_ns)
        for flags in (['--user-authorized'], ['--token', reviewed],
                      ['--user-authorized', '--token', '0' * 64]):
            self.invoke(*args, *flags, code=2)
            self.assertEqual(self.owner.read_bytes(), record.owner)
        flags = ['--user-authorized', '--token', reviewed]
        self.cmd.write_bytes(record.cmd.replace(b'2000000001', b'2000000002'))
        self.invoke(*args, *flags, code=2)
        self.cmd.write_bytes(record.cmd)
        with mock.patch.object(native, 'inspect_lock', side_effect=[
                ('dead_reapable', record), ('live', record)]):
            self.invoke(*args, *flags, code=2)
        self.assertEqual(self.owner.read_bytes(), record.owner)
        self.assertTrue(self.invoke(*args, *flags)['unlocked'])
        self.assertFalse(self.lock.exists())
        self.assertEqual(self.tracked.read_bytes(), b'local edits')
        self.assertEqual(self.recover.stat().st_size, 0)

    def test_git_operation_and_detached_checkout(self):
        self.fixture(command=False)
        self.dead()
        self.git('checkout', '--detach', '--quiet')
        marker = self.root / '.git' / 'CHERRY_PICK_HEAD'
        marker.write_bytes(self.head.encode() + b'\n')
        blob = self.git('rev-parse', 'HEAD:tracked')
        conflict = f'0 {"0" * len(blob)}\ttracked\n100644 {blob} 1\ttracked\n100644 {blob} 2\ttracked\n'
        self.git('update-index', '--index-info', data=conflict.encode())
        before = self.git('ls-files', '--stage')
        doctor = self.invoke('doctor', '--repo', str(self.root))
        self.assertEqual(doctor['checkout_inspection'], 'git_operation')
        self.assertIsNone(doctor['branch'])
        error = self.invoke('with-lock', *self.args, '--', sys.executable, '-c', 'pass', code=2)
        self.assertIn('unlock-stale', error)
        self.assertTrue(self.owner.exists())
        preview = self.invoke('unlock-stale', *self.args)
        self.assertEqual(preview['checkout_inspection'], 'git_operation')
        self.invoke('unlock-stale', *self.args, '--user-authorized', '--token', preview['token'])
        self.assertTrue(marker.exists())
        self.assertEqual(self.git('ls-files', '--stage'), before)
        self.assertFalse(self.lock.exists())

    def test_unlock_keeps_local_and_driver_checks(self):
        self.fixture()
        self.dead()
        args = ['unlock-stale', *self.args]
        flags = ['--user-authorized', '--token', self.invoke(*args)['token']]
        self.git('config', 'filter.demo.clean', '')
        self.invoke(*args, *flags, code=2)
        self.git('config', '--unset', 'filter.demo.clean')
        (self.root / '.gitignore').write_bytes(b'')
        self.invoke(*args, *flags, code=2)
        (self.root / '.gitignore').write_bytes(b'local/\n')
        (self.local / 'tracked').touch()
        self.git('add', '-f', 'local/tracked')
        self.invoke(*args, *flags, code=2)
        self.assertTrue(self.owner.exists())

    def test_invalid_recovery_files_block_preflight_and_preview_without_changes(self):
        record = self.fixture()
        self.dead()
        args = ['unlock-stale', *self.args]
        flags = ['--user-authorized', '--token', self.invoke(*args)['token']]
        self.recover.write_bytes(b'not empty')
        with mock.patch.object(native.pc, 'open_persistent_lock_file') as create:
            preview = self.invoke(*args)
            self.assertFalse(preview['can_unlock'])
            self.assertIsNone(preview['token'])
            self.invoke(*args, *flags, code=2)
            create.assert_not_called()
        self.assertEqual(self.recover.read_bytes(), b'not empty')
        self.assertEqual(self.owner.read_bytes(), record.owner)
        other = self.recover.with_name('recover-other.lock')
        self.recover.rename(other)
        self.assertFalse(self.invoke(*args)['can_unlock'])
        self.assertFalse(self.recover.exists())
        native._release_lock(self.lock, record)
        self.blocked('recovery')
        self.assertEqual(other.read_bytes(), b'not empty')
        self.assertFalse(self.recover.exists())

    @unittest.skipIf(os.name == 'nt', 'POSIX symlinks and permissions')
    def test_recovery_mode_links_and_symlinks(self):
        self.fixture()
        self.dead()
        args = ['unlock-stale', *self.args]
        flags = ['--user-authorized', '--token', self.invoke(*args)['token']]
        self.recover.chmod(0o400)
        self.assertFalse(self.invoke(*args)['can_unlock'])
        self.assertEqual(stat.S_IMODE(self.recover.stat().st_mode), 0o400)
        self.recover.chmod(0o600)
        other = self.local / 'other'
        os.link(self.recover, other)
        self.assertFalse(self.invoke(*args)['can_unlock'])
        self.recover.unlink()
        self.recover.symlink_to(other)
        self.assertFalse(self.invoke(*args)['can_unlock'])
        self.assertTrue(self.recover.is_symlink())
        moved = self.root / 'moved'
        self.local.rename(moved)
        self.local.symlink_to(moved, target_is_directory=True)
        self.invoke(*args, *flags, code=2)
        self.assertTrue(self.owner.exists())

    def test_doctor_states(self):
        def doctor():
            return json.loads(self.cli('doctor', '--repo', str(self.root)))

        report = doctor()
        self.assertEqual((report['lock_state'], report['checkout_inspection']), ('none', 'clean'))
        self.assertEqual(report['lock'], str(self.lock))
        self.assertFalse(self.local.exists())
        self.tracked.write_bytes(b'changed')
        self.lock.mkdir(parents=True)
        if os.name != 'nt':
            for directory in (self.local, self.lock.parent, self.lock):
                directory.chmod(0o755)
        report = doctor()
        self.assertEqual((report['lock_state'], report['checkout_inspection']), ('malformed', 'dirty'))
        marker = self.root / '.git' / 'MERGE_HEAD'
        marker.touch()
        self.assertEqual(doctor()['checkout_inspection'], 'git_operation')
        marker.unlink()
        self.git('config', 'filter.check.clean', '')
        self.assertEqual(doctor()['checkout_inspection'], 'unverifiable')

    def test_linux_pid_namespace_required_even_across_reboot(self):
        scope = dict(platform='linux', machine_scope='a' * 64, boot_scope='b' * 64, pid_ns='c' * 64)
        old = dict(scope, boot_scope='d' * 64)
        missing = old.copy()
        missing.pop('pid_ns')
        with mock.patch.object(native.pc, 'IS_WINDOWS', False), \
                mock.patch.object(native.si, 'local_execution_scope', return_value=scope), \
                mock.patch.object(native.pc, 'process_identity') as probe:
            for recorded in (missing, dict(old, pid_ns='e' * 64)):
                self.assertEqual(native._tree_state(recorded, {'pid': 123}, None, None), 'unknown')
            self.assertEqual(native._tree_state(old, {'pid': 123}, None, None), 'dead_reapable')
            probe.assert_not_called()

    def test_windows_process_identity_round_trip_and_sid_mismatch(self):
        with mock.patch.object(native.pc, 'IS_WINDOWS', True), \
                mock.patch.object(native.pc, 'process_identity', side_effect=self.identity):
            for role in ('holder', 'cmd'):
                raw = native._encode(native._process_fields(role, 123))
                parsed = native._parse_process(native._decode(raw), role)
                self.assertEqual(parsed, self.identity(123)[1])
                with self.assertRaises(ValueError):
                    native._parse_process(native._decode(raw.replace(b'win:123', b'win:0')), role)
            scope = self.scope()
            with mock.patch.object(native.si, 'local_execution_scope', return_value=scope):
                self.assertEqual(native._tree_state(scope, dict(parsed, uid='S-1-5-18'), None, None), 'unknown')

    def test_windows_scope_must_match_before_job_query(self):
        scope = dict(platform='windows', machine_scope='a' * 64, win_session_id=4)
        holder = dict(pid=123, started='win:123')
        job = native._job_name('a' * 64)
        with mock.patch.object(native.pc, 'IS_WINDOWS', True), \
                mock.patch.object(native.si, 'local_execution_scope', return_value=scope), \
                mock.patch.object(native.pc, 'process_identity', return_value=('dead', None)), \
                mock.patch.object(native.pc, 'query_job_object_pids') as query:
            for different in (dict(scope, win_session_id=5), dict(scope, machine_scope='b' * 64)):
                self.assertEqual(native._tree_state(different, holder, None, job), 'unknown')
            query.assert_not_called()
            for result, state in ((('dead', []), 'dead_reapable'), (('dead', [1]), 'unknown'),
                                  (('alive', [1]), 'live'), (('unknown', []), 'unknown')):
                query.return_value = result
                self.assertEqual(native._tree_state(scope, holder, None, job), state)
                query.assert_called_with(job)

    def test_windows_job_collision_and_suspended_publication_order(self):
        events = []
        proc = mock.Mock(pid=124, returncode=0)
        proc.wait.return_value = 0

        def publish(root, name, data, temp, hold):
            events.append('owner')
            fields = native._decode(data)
            self.assertEqual(fields['win_job_name'], 'Local\\go-work-native-' + fields['owner_token'][:32])
            create.assert_called_with(fields['win_job_name'], kill_on_close=True)
            hold.callback(events.append, 'unpin')
            return [1, 2]

        def child(*args, **kwargs):
            self.assertEqual(kwargs['creationflags'], 0x204)
            events.append('suspended')
            return proc

        def command(lock, record, pid):
            events.append('cmd')
            self.assertEqual(pid, proc.pid)
            return record

        before = (self.root, self.branch, self.head, self.lock, b'index')
        with ExitStack() as mocks:
            def patch(obj, name, **opts):
                return mocks.enter_context(mock.patch.object(obj, name, **opts))

            mocks.enter_context(mock.patch.object(native.pc, 'IS_WINDOWS', True))
            patch(native.pc, 'process_identity', side_effect=self.identity)
            patch(native.si, 'local_execution_scope', return_value=self.scope())
            create = patch(native.pc, 'create_job_object', side_effect=FileExistsError(183, 'job exists'))
            publish_owner = patch(native.pc, 'acquire_landing_lock', side_effect=publish)
            with ExitStack() as hold, self.assertRaises(FileExistsError):
                native.acquire(self.lock, hold)
            publish_owner.assert_not_called()
            create.side_effect = lambda *a, **kw: events.append('job') or 42
            patch(native.pc, 'close_handle', side_effect=lambda h: events.append('close'))
            patch(native, 'checkout', return_value=before[:4])
            patch(native, 'preflight', return_value=before)
            patch(native, 'line', side_effect=[self.ref, self.head])
            patch(native, 'inspect_lock', return_value=('none', None))
            patch(native, '_recovery')
            patch(native, '_owned_lock')
            patch(native, 'windows_executable', return_value='tool.exe')
            patch(subprocess, 'Popen', side_effect=child)
            assign = patch(native.pc, 'assign_process_to_job', side_effect=lambda *a: events.append('assign'))
            patch(native, '_publish_cmd', side_effect=command)
            patch(native.pc, '_resume_primary_thread', side_effect=lambda pid: events.append('resume'))
            patch(native.pc, 'query_job_object_pids', return_value=('dead', []))
            patch(native, '_release_lock', side_effect=lambda *a: events.append('release'))
            self.assertEqual(native.run_locked(self.root, self.branch, ['tool']), 0)
            assign.assert_called_once_with(42, proc)
            self.assertEqual(events, ['job', 'owner', 'suspended', 'assign', 'cmd', 'resume',
                                      'close', 'unpin', 'release'])
            assign.side_effect = OSError('assignment failed')
            proc.returncode = None
            patch(native.pc, 'terminate_job_object')
            proc.wait.reset_mock()
            with ExitStack() as pipes, self.assertRaises(OSError):
                native._spawn_gated(self.root, ['tool'], {}, 42, pipes)
            proc.kill.assert_called_once()
            proc.wait.assert_called_once()


if __name__ == '__main__':
    unittest.main()
