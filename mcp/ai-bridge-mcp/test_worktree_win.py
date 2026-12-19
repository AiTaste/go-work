"""Local Git fixtures for worktree portability. No CLI workers or network services."""
import ast
import contextlib
from concurrent.futures import ThreadPoolExecutor
import hashlib
import os
from pathlib import Path
import stat
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest import mock

import jobs
import platform_compat as pc
import runner
import server
import worktree as wt


def advance_head(repo, parent=None):
    """Create a real fixture commit directly from the staged tree."""
    tree = wt.git(repo, 'write-tree')
    parents = ['-p', parent] if parent else []
    oid = wt.git(repo, 'commit-tree', tree, *parents, '-m', 'fixture')
    wt.git(repo, 'update-ref', 'HEAD', oid, parent or '0' * 40)
    return oid


class WorktreeTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix='wt-')
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.state = self.root / 'state'
        for patch in (mock.patch.dict(os.environ, AI_BRIDGE_DEPTH='0'),
                      mock.patch.object(wt, 'STATE', self.state),
                      mock.patch.object(runner, 'STATE', self.state),
                      mock.patch.object(tempfile, 'tempdir', str(self.root))):
            patch.start()
            self.addCleanup(patch.stop)
        self.repo = self.root / 'repo'
        self.repo.mkdir()
        wt.git(self.repo, 'init')
        wt.git(self.repo, 'config', 'user.name', 'Bridge Fixture')
        wt.git(self.repo, 'config', 'user.email', 'fixture@localhost')
        wt.git(self.repo, 'config', 'core.autocrlf', 'true')
        (self.repo / 'base.txt').write_bytes(b'base\n')
        wt.git(self.repo, 'add', '.')
        self.base = advance_head(self.repo)

    def create(self):
        return wt.create(str(self.repo), worktree_root=str(wt.uid_tmp_root() / 'trees'),
                         allowed_paths=['base.txt', 'src'])

    def test_git_with_blocked_stdin(self):
        child = """
import sys
import threading
import worktree as wt

reading = threading.Event()

def read_stdin():
    reading.set()
    sys.stdin.buffer.readline()

reader = threading.Thread(target=read_stdin)
reader.start()
reading.wait()
wt._ensure_min_git_version()
# An inherited pipe would also block this command on POSIX.
oid = wt.git(sys.argv[1], 'hash-object', '--stdin')
if not reader.is_alive():
    raise RuntimeError('stdin closed before Git finished')
print(oid, flush=True)
reader.join()
"""
        # Keep stdin open until Git reports success, then release the reader.
        with ThreadPoolExecutor(max_workers=1) as executor, subprocess.Popen(
                [sys.executable, '-B', '-c', child, str(self.repo)],
                cwd=Path(__file__).resolve().parent, env=wt.safe_git_env(),
                stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True) as proc:
            try:
                result = executor.submit(proc.stdout.readline).result(timeout=20)
                proc.stdin.close()
                self.assertEqual(proc.wait(timeout=5), 0)
                self.assertEqual(result.strip(), hashlib.sha1(b'blob 0\0').hexdigest())
            finally:
                if proc.poll() is None:
                    proc.kill()

    def test_lease_resume_and_merged_cleanup(self):
        record = self.create()
        path = Path(record['worktree_path'])
        self.assertIn(pc.normalize_path_key(path), wt.registered_worktrees(self.repo))
        child = """
from pathlib import Path
import sys
import worktree as wt
wt.STATE = Path(sys.argv[1])
with wt.hold_lease(sys.argv[2], readonly=True, nonblocking=True):
    pass
try:
    with wt.hold_lease(sys.argv[2], exclusive=True):
        pass
except wt.BridgeError as exc:
    if 'leased' in str(exc):
        sys.exit(0)
    raise
sys.exit(1)
"""
        with wt.hold_lease(path), wt.hold_lease(path, readonly=True, nonblocking=True):
            with self.assertRaisesRegex(wt.BridgeError, 'leased'):
                with wt.hold_lease(path, exclusive=True):
                    self.fail('exclusive lease acquired over shared lease')
            subprocess.run([sys.executable, '-B', '-c', child, str(self.state), str(path)],
                           cwd=Path(__file__).resolve().parent, env=wt.safe_git_env(),
                           check=True, timeout=20)
        with wt.hold_lease(path, exclusive=True):
            with self.assertRaisesRegex(wt.BridgeError, 'leased'):
                with wt.hold_lease(path, readonly=True, nonblocking=True):
                    self.fail('shared lease acquired over exclusive lease')

        (path / 'base.txt').write_bytes(b'staged\n')
        wt.git(path, 'add', 'base.txt')
        (path / 'base.txt').write_bytes(b'dirty\r\n')
        (path / 'src').mkdir()
        (path / 'src' / 'new.txt').write_bytes(b'new\r\n')
        stats = wt.stats(record)
        self.assertEqual(stats['changed_files'], ['base.txt', 'src/new.txt'])
        self.assertTrue(stats['scope_ok'])
        before = wt.candidate_digest(path, 'base', self.base)
        self.assertEqual(stats['candidate_digest'], before['candidate_digest'])
        self.assertEqual(stats['content_digest'], wt.content_digest(path, self.base))
        index = Path(wt.git(path, 'rev-parse', '--git-path', 'index'))
        saved = index.read_bytes()
        snap = wt.prepare_resume(str(self.repo), str(path), before['candidate_digest'], ['src'])
        ref = snap['snapshot_ref']
        self.assertEqual(wt.verify_snapshot_history(path, snap)['refs'], [ref])
        for name in ('base.txt', 'src/new.txt'):
            self.assertEqual(wt._git_bytes(path, ['show', ref + ':' + name]), (path / name).read_bytes())
        self.assertEqual(wt._git_bytes(path, ['show', ref + '^1:base.txt']), b'staged\n')
        self.assertEqual(wt.delta_files(path, ref)['delta_files_count'], 0)
        self.assertEqual(index.read_bytes(), saved)
        self.assertEqual(before, wt.candidate_digest(path, 'base', self.base))
        self.assertFalse(list(self.root.glob('ai-bridge-idx-*')))
        self.assertFalse(list(self.root.glob('ai-bridge-index-*')))

        args = str(self.repo), str(path), record['branch_name']
        # The separate jobs track still imports fcntl on the Wave 2 baseline.
        # Supply only its idle lookup when that module is unavailable on Windows.
        try:
            import jobs
        except ModuleNotFoundError as exc:
            if not pc.IS_WINDOWS or exc.name != 'fcntl':
                raise
            jobs = mock.Mock(spec=['active_job_for_worktree'])
            jobs.active_job_for_worktree.return_value = None
        with mock.patch.dict(sys.modules, jobs=jobs):
            with self.assertRaisesRegex(wt.BridgeError, 'clean working tree'):
                wt.cleanup(*args, merged_only=True)
            wt.git(path, 'add', '.')
            wt.git(path, 'reset', '--hard', 'HEAD')
            result = wt.cleanup(*args, merged_only=True)
        self.assertEqual(result['removed_snapshot_refs'], [ref])
        self.assertFalse(path.exists())
        self.assertFalse(wt.git(self.repo, 'for-each-ref', ref))
        self.assertFalse(wt.git(self.repo, 'branch', '--list', record['branch_name']))

    def test_content_digest_lf_crlf_stage_and_commit(self):
        self.assertEqual(wt.git(self.repo, 'config', '--local', 'core.autocrlf'), 'true')
        files = {'base.txt': b'changed\r\n', 'crlf.txt': b'a\r\nb\r\n', 'lf.txt': b'a\nb\n'}
        for name, data in files.items():
            (self.repo / name).write_bytes(data)
        before = wt.content_digest(self.repo, self.base)
        wt.git(self.repo, 'add', '.')
        self.assertEqual(wt.content_digest(self.repo, self.base), before)
        advance_head(self.repo, self.base)
        self.assertEqual(wt.content_digest(self.repo, self.base), before)
        for name, data in files.items():
            self.assertEqual(wt._git_bytes(self.repo, ['show', 'HEAD:' + name]), data)
        (self.repo / 'crlf.txt').write_bytes(files['lf.txt'])
        self.assertNotEqual(wt.content_digest(self.repo, self.base), before)

    def test_executable_mode_in_snapshot_and_digest(self):
        path = self.repo / 'base.txt'
        before = wt.content_digest(self.repo, self.base)
        if not pc.IS_WINDOWS:
            path.chmod(0o755)
        wt.git(self.repo, 'update-index', '--chmod=+x', 'base.txt')
        after = wt.content_digest(self.repo, self.base)
        self.assertNotEqual(after, before)
        with wt._snapshot_tree_env(self.repo, read_only=True) as (tree, env):
            entry = wt._git_bytes(self.repo, ['ls-tree', tree, 'base.txt'], env=env)
            self.assertTrue(entry.startswith(b'100755 '))
            temp_index = Path(env['GIT_INDEX_FILE'])
            self.assertTrue(temp_index.is_file())
        self.assertFalse(temp_index.exists())
        self.assertTrue(wt._raw_worktree_manifest(self.repo)[b'base.txt'].startswith('file:1:'))
        advance_head(self.repo, self.base)
        self.assertEqual(wt.content_digest(self.repo, self.base), after)

    def test_readonly_state_and_lock(self):
        with wt.hold_lease(self.repo, readonly=True):
            self.assertFalse(self.state.exists())
        mp = wt.manifest_path(self.repo)
        wt._write_manifest(mp, {'value': 1})
        expected = {p: (p.stat().st_mtime_ns, p.read_bytes()) for p in mp.parent.iterdir()}
        with pc.open_pinned_dir(mp.parent) as pin, wt.hold_lease(self.repo, readonly=True):
            for base in [pin, mp.parent, str(mp.parent)] + ([] if pc.IS_WINDOWS else [pin.fd]):
                self.assertEqual(wt.read_state_json(mp.name, dir_fd=base), {'value': 1})
            self.assertEqual(wt.read_state_json(mp), {'value': 1})
            with mock.patch.object(wt, 'MAX_STATE_BYTES', 1), self.assertRaises(OSError):
                wt.read_state_json(mp)
        self.assertEqual(expected, {p: (p.stat().st_mtime_ns, p.read_bytes()) for p in mp.parent.iterdir()})

    def test_digest_byte_format(self):
        payload = b'abc\r\n\x00\xff'
        new = self.repo / 'new'
        new.write_bytes(payload)
        if not pc.IS_WINDOWS:
            new.chmod(0o644)

        def record(tag, value):
            return b'\0'.join((tag, str(len(value)).encode('ascii'), value, b''))

        base = self.base.encode('ascii')
        body = b'content\0' + payload + b'\0len=7\0'
        content = (b'ai-bridge-content-v1\0' + record(b'base', base) + record(b'path', b'new')
                   + record(b'kind', b'file') + record(b'executable', b'0') + body)
        expected = 'sha256:' + hashlib.sha256(content).hexdigest()
        candidate = (b'ai-bridge-candidate-v1\0' + record(b'mode', b'worktree')
                     + record(b'base', base) + record(b'head', base)
                     + b'diff-wt\0\0len=0\0diff-idx\0\0len=0\0'
                     + record(b'untracked-file', b'new') + record(b'mode', b'0o644') + body
                     + record(b'raw-content', expected.encode('ascii')))
        actual = wt.candidate_digest(self.repo, ref=self.base)
        self.assertEqual(actual['content_digest'], expected)
        self.assertEqual(actual['candidate_digest'], 'sha256:' + hashlib.sha256(candidate).hexdigest())

    @contextlib.contextmanager
    def windows_git(self):
        # Exercise the Windows Git path on POSIX too, with real pinned file reads.
        binary = wt._git_binary()
        platform = mock.Mock(wraps=pc, IS_WINDOWS=True, DEVNULL_PATH=pc.DEVNULL_PATH)
        if not pc.IS_WINDOWS:
            def set_path(pin, path):
                pin.final_path = str(path)
                open_child = pin.open_subdir
                pin.open_subdir = lambda name: set_path(open_child(name), Path(path) / name)
                return pin

            def open_pin(path, **kwargs):
                return set_path(pc.open_pinned_dir(path, **kwargs), path)

            platform.open_pinned_dir.side_effect = open_pin

        with mock.patch.object(wt, 'pc', platform), mock.patch.object(wt, '_git_binary', return_value=binary), \
                mock.patch.object(wt, '_FILE_MODE', 'core.fileMode=false'):
            yield platform

    def test_ignored_owned_worktree_does_not_change_main_review(self):
        repo = str(self.repo)
        (self.repo / '.gitignore').write_bytes(b'local/\ncache/\n')
        wt.git(repo, 'add', '.gitignore')
        base = advance_head(repo, self.base)

        def digests():
            return (wt.candidate_digest(repo, target='base', ref=base),
                    wt.candidate_digest(repo, target='uncommitted'))

        expected = digests()
        root = self.repo / 'local/worktrees.noindex'
        candidate = wt.create(repo, worktree_root=str(root))
        self.assertTrue((Path(candidate['worktree_path']) / '.git').is_file())
        cache = self.repo / 'cache'
        cache.mkdir()
        wt.git(cache, 'init')
        self.assertEqual(digests(), expected)
        with self.windows_git():
            self.assertEqual(digests(), expected)
            self.assertEqual(wt.changed_files(repo, base), [])
        nested = self.repo / 'nested'
        nested.mkdir()
        wt.git(nested, 'init')
        (nested / 'file').write_bytes(b'x')
        for context in (contextlib.nullcontext(), self.windows_git()):
            with context:
                for target in ('base', 'uncommitted'):
                    with self.assertRaises(wt.BridgeError):
                        wt.candidate_digest(repo, target=target, ref=base)

    def test_windows_digest_rejects_reparse_before_descent(self):
        (self.repo / 'junction').mkdir()
        with self.windows_git() as platform:
            platform.is_reparse_point.side_effect = lambda p: Path(p).name == 'junction'
            with self.assertRaisesRegex(wt.BridgeError, 'junction'):
                wt.candidate_digest(str(self.repo), ref=self.base)

    def test_windows_detached_task_preserves_job_and_identity_on_interruption(self):
        identity = dict(pid=81, pgid=81, uid='S-1-5-21-12', started='win:100')
        observed = []

        def interrupt(engine, prompt, cwd, timeout, *, on_spawn, job_name, **kwargs):
            mp = wt.manifest_path(cwd)
            observed.append(wt._read_manifest_file(mp))
            on_spawn(81, identity)
            observed.append(wt._read_manifest_file(mp))
            raise KeyboardInterrupt

        with mock.patch.object(jobs, '_launch_worker') as launch:
            started = server.execute('codex_write', dict(repo_path=str(self.repo), prompt='fixture',
                                                         worktree_root=str(wt.uid_tmp_root() / 'trees')))
        launch.assert_called_once()
        jid, data, payload, engine = launch.call_args.args
        self.assertEqual((started['job_id'], started['mode'], engine), (jid, 'task', 'codex'))
        jobs.atomic(jobs.job_path(jid), dict(data, worker_pid=80, worker_identity='fixture'))
        name = pc.job_object_name(jid)

        def checkout(argv, cwd, *args, job_name, **kwargs):
            self.assertEqual(job_name, name)
            self.assertEqual(wt._read_manifest_file(wt.manifest_path(cwd))['unsettled_job_name'], name)
            wt.git(cwd, 'reset', '--hard', 'HEAD')
            return {'ok': True}, {}

        win = mock.Mock(wraps=pc, IS_WINDOWS=True)
        win.query_job_object_pids.return_value = 'alive', [81]
        win.process_identity.return_value = 'alive', identity
        with mock.patch.dict(os.environ), mock.patch.object(jobs, 'pc', win), \
                mock.patch.object(runner, '_execute', side_effect=checkout), \
                mock.patch.object(runner, 'run_engine', side_effect=interrupt) as run:
            with self.assertRaises(KeyboardInterrupt):
                jobs.worker(jid, payload, threading.Event())
        self.assertEqual(run.call_args.kwargs['job_name'], name)
        receipt = jobs.load(jid)
        self.assertEqual(receipt['status'], 'unsettled')
        self.assertEqual((receipt['cli_pid'], receipt['cli_identity']), (81, jobs._win_birth(identity)))
        before, spawned = observed
        self.assertEqual(before['state'], 'in_use')
        self.assertEqual(before['unsettled_job_name'], name)
        path = before['worktree_path']
        interrupted = wt._read_manifest_file(wt.manifest_path(path))
        self.assertEqual(interrupted['state'], 'unsettled')
        for record in (spawned, interrupted):
            self.assertEqual(record['unsettled_pgid'], 81)
            self.assertEqual(record['unsettled_job_name'], name)
            self.assertEqual(record['unsettled_identity'], identity)
        with self.windows_git() as platform, mock.patch.object(jobs, 'pc', win):
            platform.query_job_object_pids.return_value = 'alive', [81]
            with self.assertRaisesRegex(wt.BridgeError, 'unsettled subprocess group'):
                wt.cleanup(str(self.repo), path, before['branch_name'])
            platform.query_job_object_pids.reset_mock()
            win.query_job_object_pids.return_value = platform.query_job_object_pids.return_value = 'dead', []
            win.process_identity.return_value = platform.process_identity.return_value = 'dead', None
            args = dict(repo_path=str(self.repo), worktree_path=path, branch_name=before['branch_name'])
            with self.assertRaisesRegex(wt.BridgeError, 'recovery pending'):
                server.execute('worktree_cleanup', args)
            platform.query_job_object_pids.assert_called_once_with(name)
            self.assertEqual(wt._read_manifest_file(wt.manifest_path(path)), interrupted)
            self.assertEqual(jobs.reconcile(jid)['status'], 'failed')
            self.assertTrue(server.execute('worktree_cleanup', args)['cleaned'])

    def test_windows_cleanup_requires_dead_job_and_settled_leader(self):
        rec = self.create()
        path = rec['worktree_path']
        args = str(self.repo), path, rec['branch_name']
        mp = wt.manifest_path(path)
        name = pc.job_object_name('a' * 32)
        identity = dict(pid=81, pgid=81, uid='S-1-5-21-12', started='win:100')
        with self.windows_git() as platform:
            group = platform.query_job_object_pids
            process = platform.process_identity
            for invalid in (None, 'invalid'):
                wt.begin_run(path, job_name=invalid)
                with self.assertRaisesRegex(wt.BridgeError, 'unsettled'):
                    wt.cleanup(*args)
            group.assert_not_called()
            wt.begin_run(path, job_name=name)
            self.assertEqual(wt._read_manifest_file(mp)['unsettled_job_name'], name)
            wt.record_run_pgid(path, 81, identity=identity)
            wt.mark_unsettled(path, pgid=81)
            saved = wt._read_manifest_file(mp)
            self.assertEqual(saved['unsettled_identity'], identity)
            for state in ('alive', 'unknown'):
                group.return_value = state, [81] if state == 'alive' else []
                with self.assertRaisesRegex(wt.BridgeError, 'unsettled subprocess group'):
                    wt.cleanup(*args)
                group.assert_called_with(name)
            process.assert_not_called()
            group.return_value = 'dead', []
            for probe in (('unknown', None), ('alive', None), ('alive', identity)):
                process.return_value = probe
                with self.assertRaisesRegex(wt.BridgeError, 'unsettled subprocess group'):
                    wt.cleanup(*args)
                process.assert_called_with(81)
                self.assertEqual(wt._read_manifest_file(mp), saved)
            process.return_value = 'dead', None
            self.assertTrue(wt.cleanup(*args)['cleaned'])
            self.assertFalse(any(k.startswith('unsettled_') for k in wt._read_manifest_file(mp)))

    def test_windows_in_use_cleanup_after_pid_reuse_or_missing_spawn_write(self):
        for pid in (None, 81):
            rec = self.create()
            path = rec['worktree_path']
            name = pc.job_object_name('b' * 32)
            wt.begin_run(path, job_name=name)
            if pid:
                wt.record_run_pgid(path, pid, identity=dict(pid=pid, started='win:100'))
            with self.subTest(pid=pid), self.windows_git() as platform:
                platform.query_job_object_pids.return_value = 'dead', []
                platform.process_identity.return_value = 'alive', dict(pid=pid, started='win:101')
                self.assertTrue(wt.cleanup(str(self.repo), path, rec['branch_name'])['cleaned'])
                platform.query_job_object_pids.assert_called_once_with(name)
                self.assertEqual(platform.process_identity.call_count, int(pid is not None))

    def test_windows_index_snapshot_with_pinned_reads(self):
        (self.repo / 'base.txt').write_bytes(b'changed\r\n')
        wt.git(self.repo, 'update-index', '--chmod=+x', 'base.txt')
        (self.repo / 'new').write_bytes(b'new\r\n')
        with self.windows_git():
            raw = wt._raw_worktree_manifest(self.repo)
            self.assertTrue(raw[b'base.txt'].startswith('file:1:'))
            self.assertTrue(raw[b'new'].startswith('file:0:'))
            digest = wt.content_digest(self.repo, self.base)
            with wt._snapshot_tree(self.repo) as tree:
                self.assertTrue(wt.git(self.repo, 'ls-tree', tree, 'base.txt').startswith('100755 '))
                self.assertEqual(wt._git_bytes(self.repo, ['show', tree + ':new']), b'new\r\n')
            wt.git(self.repo, '-c', 'core.fileMode=false', 'add', '.')
            self.assertEqual(digest, wt.content_digest(self.repo, self.base))

    def test_bounded_binary_git_stream(self):
        data = bytes(range(256)) * 1024
        (self.repo / 'binary').write_bytes(data)
        wt.git(self.repo, 'add', 'binary')
        args = ['show', ':binary']
        digest, budget = hashlib.sha256(), [7]
        wt._stream_git_into_hash(self.repo, args, b'raw', digest, budget)
        self.assertEqual(budget[0], len(data) + 7)
        self.assertEqual(digest.digest(), hashlib.sha256(b'raw\0' + data + b'\0len=262144\0').digest())
        with mock.patch.object(wt, 'MAX_DIGEST_BYTES', 100), self.assertRaisesRegex(wt.BridgeError, 'limit'):
            wt._stream_git_into_hash(self.repo, args, b'raw', hashlib.sha256(), [0])
        spawn = pc.spawn_isolated_popen

        def sleeping_child(argv, **kwargs):
            return spawn([sys.executable, '-c', 'import time; time.sleep(20)'], **kwargs)

        with mock.patch.object(pc, 'spawn_isolated_popen', sleeping_child), self.assertRaisesRegex(wt.BridgeError, 'timed out'):
            wt._stream_git_into_hash(self.repo, args, b'raw', hashlib.sha256(), [0], timeout=0.1)
        self.assertFalse(any(t.name == 'git-digest' for t in threading.enumerate()))

    def test_nested_repository_refused(self):
        nested = self.repo / 'child'
        nested.mkdir()
        wt.git(nested, 'init')
        (nested / 'file').write_bytes(b'x')
        with self.assertRaises(wt.BridgeError):
            wt._hash_untracked_entry(self.repo, b'child/file', hashlib.sha256(), [0])
        with self.assertRaises(wt.BridgeError):
            wt._raw_worktree_manifest(self.repo)


class PathTests(unittest.TestCase):
    def test_git_longpaths_only_on_windows(self):
        for windows in (False, True):
            with self.subTest(windows=windows), mock.patch.object(pc, 'IS_WINDOWS', windows), \
                    mock.patch.object(wt, '_git_binary', return_value='git'), \
                    mock.patch.object(wt, 'safe_git_env', return_value={}), \
                    mock.patch.object(subprocess, 'run', return_value=mock.Mock(returncode=0, stdout='')) as run:
                wt.git('repo', 'status')
                self.assertEqual(run.call_count, 2)
                for call in run.call_args_list:
                    argv = call.args[0]
                    self.assertEqual(argv[1:argv.index('-C')], list(wt._safe_git_config()))
                    self.assertEqual(argv.count('core.longpaths=true'), int(windows))
                    if windows:
                        self.assertEqual(argv[argv.index('core.longpaths=true') - 1], '-c')
                    self.assertNotIn('core.symlinks=false', argv)

    def test_git_subprocesses_isolate_stdin(self):
        tree = ast.parse(Path(wt.__file__).read_text(encoding='utf-8'))
        calls = [node for node in ast.walk(tree) if isinstance(node, ast.Call)
                 and isinstance(node.func, ast.Attribute) and node.func.attr == 'run'
                 and isinstance(node.func.value, ast.Name) and node.func.value.id == 'subprocess']
        self.assertTrue(calls)
        for call in calls:
            with self.subTest(line=call.lineno):
                self.assertTrue({'stdin', 'input'} & {kw.arg for kw in call.keywords},
                                'subprocess.run must not inherit the MCP stdin pipe')

    def test_allowed_paths_colons(self):
        for windows in (False, True):
            with self.subTest(windows=windows), mock.patch.object(pc, 'IS_WINDOWS', windows):
                for value in ('C:/foo', 'C:', 'c:/bar'):
                    with self.assertRaises(wt.BridgeError):
                        wt.normalize_allowed_paths([value])
                if windows:
                    with self.assertRaises(wt.BridgeError):
                        wt.normalize_allowed_paths(['a:notes'])
                else:
                    self.assertEqual(wt.normalize_allowed_paths(['a:notes']), ['a:notes'])

    def test_reparse_point_refused_before_descent(self):
        root = Path('C:/Work')
        with mock.patch.object(pc, 'IS_WINDOWS', True), \
                mock.patch.object(pc, 'is_reparse_point', side_effect=lambda p: p.name == 'junction'):
            with self.assertRaisesRegex(wt.BridgeError, 'junction'):
                wt._reject_symlink_components(root / 'junction' / 'child')
            pin = mock.MagicMock(final_path=str(root))
            pin.__enter__.return_value = pin
            pin.listdir.return_value = ['junction']
            with mock.patch.object(pc, 'open_pinned_dir', return_value=pin):
                with self.assertRaisesRegex(wt.BridgeError, 'junction'):
                    wt._check_worktree_dirs(root)
                pin.open_subdir.assert_not_called()
                pin.__exit__.assert_called_once()

    def test_windows_git_identity(self):
        repo = r'C:\Work\Repo'
        path = r'C:\Work\Tree'
        listing = 'worktree c:/work/REPO\nHEAD abc\n\nworktree C:/WORK/tree\nbranch refs/heads/ai-bridge/test'
        with mock.patch.object(pc, 'IS_WINDOWS', True), mock.patch.object(wt, 'cwd_path', return_value=repo), \
                mock.patch.object(pc, 'is_reparse_point', return_value=False), \
                mock.patch.object(wt, 'git', side_effect=['c:/work/Repo', listing, listing,
                                                        'C:/WORK/Tree', 'refs/heads/ai-bridge/test']):
            self.assertEqual(wt.repository(repo), repo)
            self.assertIn(pc.normalize_path_key(path), wt.registered_worktrees(repo))
            wt.verify_registered_branch(repo, path, 'ai-bridge/test')
            with mock.patch.object(wt, '_existing_worktrees_dir', return_value=Path('state')):
                self.assertEqual(wt.manifest_path(path, create=False), wt.manifest_path('c:/work/TREE', create=False))

    def test_windows_config_and_environment(self):
        essentials = {key: r'C:\Work' for key in ('SYSTEMROOT', 'WINDIR', 'COMSPEC', 'USERPROFILE',
                                                 'LOCALAPPDATA', 'APPDATA', 'TEMP', 'TMP')}
        fallback = r'C:\Windows\System32;C:\Program Files\Git\cmd'
        with mock.patch.dict(os.environ, essentials, PATH='', GIT_DIR='forbidden'), \
                mock.patch.object(pc, 'IS_WINDOWS', True), mock.patch.object(pc, 'DEVNULL_PATH', 'nul'), \
                mock.patch.object(pc, 'default_system_path', return_value=fallback):
            env = wt.safe_git_env()
            self.assertEqual(env['GIT_CONFIG_GLOBAL'], 'nul')
            self.assertNotIn('GIT_DIR', env)
            self.assertEqual(env['PATH'], fallback)
            for key, value in essentials.items():
                self.assertEqual(env[key], value)
            for setting in ('core.hooksPath=nul', 'core.attributesFile=nul', 'core.sshCommand=false',
                            'core.askPass=false', 'core.autocrlf=false'):
                self.assertIn(setting, wt._safe_git_config())
        self.assertEqual(wt.SAFE_GIT_CONFIG, wt._safe_git_config())

    def test_scope_and_raw_path_encoding(self):
        for value in ('/root', r'\root', 'D:/work', r'D:\work', r'\\share\dir', '../bad', 'src/../bad'):
            with self.assertRaises(wt.BridgeError):
                wt.normalize_allowed_paths([value])
        with mock.patch.object(pc, 'IS_WINDOWS', True):
            rules = wt.normalize_allowed_paths([r'.\Src\Pkg'])
            self.assertEqual(rules, ['Src/Pkg'])
            self.assertTrue(wt.path_in_allowed_bytes(rb'src\pkg\file', rules))
            self.assertTrue(wt.path_in_allowed('src/PKG/file', rules))
            self.assertFalse(wt.path_in_allowed('src/pkg2/file', rules))
            with self.assertRaises(wt.BridgeError):
                wt.normalize_allowed_paths([r'src\..\bad'])
        if not pc.IS_WINDOWS:
            raw = b'src/\xff'
            encoded = wt.encode_path_json(raw)
            self.assertEqual(encoded, 'non-utf8:hex:7372632fff')
            self.assertNotEqual(wt.encode_path_json(encoded.encode()), encoded)
            self.assertFalse(wt.path_in_allowed_bytes(raw, [encoded]))
            self.assertFalse(wt.path_in_allowed_bytes(raw, ['src/\ufffd']))
            self.assertFalse(wt.path_in_allowed_bytes(b'Src/file', ['src']))
            with self.assertRaises(wt.BridgeError):
                wt.normalize_allowed_paths([r'src\file'])

    def test_operator_external_worktree_root_validation(self):
        with tempfile.TemporaryDirectory(prefix='wt-op-root-') as td:
            root = Path(td).resolve()
            repo = root / 'repo'
            repo.mkdir()
            git_env = wt.safe_git_env()
            def run_git(*args, cwd=repo):
                subprocess.run([wt._git_binary(), *wt.SAFE_GIT_CONFIG, *args], cwd=cwd, env=git_env,
                               stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=True)
            run_git('init')
            run_git('config', 'user.name', 'Test')
            run_git('config', 'user.email', 'test@example.invalid')
            (repo / 'README.md').write_text('hello\n', encoding='utf-8')
            run_git('add', '.')
            run_git('-c', 'commit.gpgsign=false', 'commit', '-m', 'init')

            other_repo = root / 'other-repo'
            other_repo.mkdir()
            (other_repo / '.git').mkdir()

            bare_repo = root / 'bare.git'
            bare_repo.mkdir()
            run_git('init', '--bare', cwd=bare_repo)

            op_root = root / 'dedicated-worktrees'
            fake_tmp = root / 'isolated-tmp'
            fake_tmp.mkdir()
            state = root / 'state'

            import runner as runner_mod
            with mock.patch.dict(os.environ, {'AI_BRIDGE_DEPTH': '0'}), \
                 mock.patch.object(wt, 'STATE', state), \
                 mock.patch.object(runner_mod, 'STATE', state), \
                 mock.patch.object(wt, 'uid_tmp_root', return_value=fake_tmp):
                # Without AI_BRIDGE_WORKTREE_ROOT, arbitrary external worktree_root is rejected.
                with mock.patch.dict(os.environ, {'AI_BRIDGE_WORKTREE_ROOT': ''}):
                    with self.assertRaisesRegex(wt.BridgeError, 'external worktrees must be under'):
                        wt.create(str(repo), worktree_root=str(op_root))

                # With operator AI_BRIDGE_WORKTREE_ROOT set, default root and subdirs under it succeed.
                with mock.patch.dict(os.environ, {'AI_BRIDGE_WORKTREE_ROOT': str(op_root)}):
                    rec1 = wt.create(str(repo))
                    try:
                        self.assertTrue(wt._is_same_or_under(Path(rec1['worktree_path']).resolve(), op_root))
                        self.assertTrue(Path(rec1['worktree_path']).is_dir())

                        sub = op_root / 'nested-team' / 'slice'
                        rec2 = wt.create(str(repo), worktree_root=str(sub))
                        try:
                            self.assertTrue(wt._is_same_or_under(Path(rec2['worktree_path']).resolve(), sub))

                            # Tool-supplied worktree_root outside both uid_tmp_root and AI_BRIDGE_WORKTREE_ROOT is still refused.
                            outside = root / 'untrusted-outside'
                            with self.assertRaisesRegex(wt.BridgeError, 'AI_BRIDGE_WORKTREE_ROOT'):
                                wt.create(str(repo), worktree_root=str(outside))
                        finally:
                            self.assertTrue(wt.cleanup(str(repo), rec2['worktree_path'], rec2['branch_name'])['cleaned'])
                    finally:
                        self.assertTrue(wt.cleanup(str(repo), rec1['worktree_path'], rec1['branch_name'])['cleaned'])

                # Forbidden operator roots fail closed: relative, control chars, filesystem root, repo parent,
                # temp root, regular/bare git repo, .git subdir, and overlapping tmp_root containing a bare repo.
                tmp_bare = fake_tmp / 'tmp-bare.git'
                tmp_bare.mkdir()
                run_git('init', '--bare', cwd=tmp_bare)
                for bad in ('relative/path', str(op_root) + '\n', str(root.anchor), str(root),
                            str(Path(tempfile.gettempdir()).resolve()), str(other_repo / 'sub'),
                            str(bare_repo / 'sub'), str(tmp_bare / 'sub'), str(op_root / '.git' / 'wt')):
                    with mock.patch.dict(os.environ, {'AI_BRIDGE_WORKTREE_ROOT': bad}):
                        with self.assertRaises(wt.BridgeError, msg=bad):
                            wt.create(str(repo))

                # Inside-repo AI_BRIDGE_WORKTREE_ROOT still enforces gitignore.
                with mock.patch.dict(os.environ, {'AI_BRIDGE_WORKTREE_ROOT': str(repo / 'unignored-wt')}):
                    with self.assertRaisesRegex(wt.BridgeError, 'ignored'):
                        wt.create(str(repo))

                # On POSIX, shared/sticky/world-writable roots and standard shared temp roots (/var/tmp, /tmp)
                # are rejected without modifying existing permissions, and downstream validation failures
                # (such as a corrupt ancestor manifest) leave op_root permissions untouched.
                if not pc.IS_WINDOWS:
                    shared_dir = root / 'shared-sticky-tmp'
                    shared_dir.mkdir()
                    os.chmod(str(shared_dir), 0o1777)
                    before_mode = stat.S_IMODE(os.lstat(str(shared_dir)).st_mode)
                    for bad_shared in ('/var/tmp', '/tmp', str(shared_dir)):
                        with mock.patch.dict(os.environ, {'AI_BRIDGE_WORKTREE_ROOT': bad_shared}):
                            with self.assertRaises(wt.BridgeError, msg=bad_shared):
                                wt.create(str(repo))
                    self.assertEqual(stat.S_IMODE(os.lstat(str(shared_dir)).st_mode), before_mode)

                    preexisting_op = root / 'untouched-op-root'
                    preexisting_op.mkdir()
                    os.chmod(str(preexisting_op), 0o755)
                    before_op_mode = stat.S_IMODE(os.lstat(str(preexisting_op)).st_mode)
                    corrupt_mp = wt.manifest_path(preexisting_op)
                    corrupt_mp.parent.mkdir(parents=True, exist_ok=True)
                    corrupt_mp.write_text('{not-json', encoding='utf-8')
                    try:
                        with mock.patch.dict(os.environ, {'AI_BRIDGE_WORKTREE_ROOT': str(preexisting_op)}):
                            with self.assertRaisesRegex(wt.BridgeError, 'corrupt ancestor ownership manifest'):
                                wt.create(str(repo), worktree_root=str(preexisting_op / 'never-created'))
                        self.assertEqual(stat.S_IMODE(os.lstat(str(preexisting_op)).st_mode), before_op_mode)
                        self.assertFalse((preexisting_op / 'never-created').exists())
                    finally:
                        corrupt_mp.unlink(missing_ok=True)

                # Windows system directory rejection (mocked cross-platform).
                with mock.patch.object(pc, 'IS_WINDOWS', True), \
                     mock.patch.object(pc, 'is_reparse_point', return_value=False), \
                     mock.patch.dict(os.environ, {
                         'SYSTEMROOT': r'C:\Windows',
                         'AI_BRIDGE_WORKTREE_ROOT': r'C:\Windows\Temp\wt',
                     }):
                    with self.assertRaisesRegex(wt.BridgeError, 'system directory'):
                        wt._operator_worktree_root()


if __name__ == '__main__':
    unittest.main()
