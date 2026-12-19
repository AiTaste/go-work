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

    def _worktree_results(self, repo, base):
        candidate = wt.candidate_digest(repo, ref=base)
        self.assertEqual(candidate['content_digest'], wt.content_digest(repo, base))
        manifest = wt._raw_worktree_manifest(repo, base_sha=base)
        with wt._snapshot_tree_env(repo, read_only=True, base_sha=base) as (tree, _):
            return candidate, manifest, tree, wt.changed_files(repo, base)

    def _ignored_dependency(self, repo, pattern, rel, *, native=False, missing=False):
        (repo / '.gitignore').write_bytes(pattern.encode() + b'\n')
        link = repo / rel
        link.parent.mkdir(parents=True, exist_ok=True)
        (link.parent / 'source.txt').write_bytes(b'original\n')
        wt.git(repo, 'add', '.')
        base = advance_head(repo, wt.git(repo, 'rev-parse', 'HEAD'))
        expected = self._worktree_results(repo, base)
        self.assertEqual(wt.ignored_new_entries(repo), [])
        if native:
            target = repo.parent / (repo.name + '-target')
            if not missing:
                target.mkdir()
            subprocess.run([os.environ['COMSPEC'], '/d', '/c', 'mklink', '/J', rel.replace('/', '\\'),
                            os.path.relpath(target, repo)], cwd=repo, check=True, capture_output=True, timeout=10)
            with pc.open_pinned_dir(link.parent) as pin:
                self.assertTrue(pc.inspect_directory_junction(pin, link.name))
        else:
            link.mkdir()
            target = link
        if not missing:
            (target / '.git').mkdir()
            (target / 'outside.txt').write_bytes(b'outside\n')
        self.assertEqual(self._worktree_results(repo, base), expected)
        self.assertEqual(wt.ignored_new_entries(repo), [rel + '/'])

    def test_windows_ignored_junction_invariants(self):
        for i, (pattern, rel) in enumerate((('node_modules/', 'node_modules'),
                                            ('/node_modules/', 'node_modules'),
                                            ('node_modules/', 'frontend/node_modules'))):
            repo = self.root / ('mock' + str(i))
            repo.mkdir()
            wt.git(repo, 'init')
            wt.git(repo, 'config', 'user.name', 'Fixture')
            wt.git(repo, 'config', 'user.email', 'fixture@localhost')
            advance_head(repo)
            with self.subTest(pattern=pattern, rel=rel), self.windows_git() as platform:
                platform.is_reparse_point.side_effect = lambda path: Path(path).name == 'node_modules'
                platform.inspect_directory_junction.return_value = True
                self._ignored_dependency(repo, pattern, rel)
                self.assertEqual(platform.inspect_directory_junction.call_count, 5)

    @unittest.skipUnless(pc.IS_WINDOWS, 'NTFS junctions and Git for Windows')
    def test_ntfs_ignored_junction_invariants(self):
        cases = [('node_modules/', 'node_modules', False), ('/node_modules/', 'node_modules', False),
                 ('node_modules/', 'frontend/node_modules', False), ('node_modules/', 'node_modules', True)]
        for symlinks in ('true', 'false'):
            for i, (pattern, rel, missing) in enumerate(cases):
                with self.subTest(pattern=pattern, rel=rel, missing=missing, symlinks=symlinks):
                    repo = self.root / ('native' + symlinks + str(i))
                    repo.mkdir()
                    wt.git(repo, 'init')
                    wt.git(repo, 'config', 'user.name', 'Fixture')
                    wt.git(repo, 'config', 'user.email', 'fixture@localhost')
                    wt.git(repo, 'config', 'core.symlinks', symlinks)
                    advance_head(repo)
                    self._ignored_dependency(repo, pattern, rel, native=True, missing=missing)

    def _stage_dependency(self, repo, rel):
        oid = wt.git(repo, 'rev-parse', 'HEAD:base.txt')
        wt.git(repo, 'update-index', '--add', '--cacheinfo', '100644,' + oid + ',' + rel)

    def _assert_dependency_refused(self, repo, base):
        def snapshot():
            with wt._snapshot_tree_env(repo, base_sha=base):
                self.fail('unsafe snapshot accepted')

        for operation in (lambda: wt.candidate_digest(repo, ref=base), lambda: wt.content_digest(repo, base),
                          lambda: wt.changed_files(repo, base), lambda: wt._raw_worktree_manifest(repo, base_sha=base),
                          snapshot):
            with self.assertRaisesRegex(wt.BridgeError, 'junction'):
                operation()

    def test_windows_protect_index_head_and_base(self):
        repo = self.repo
        (repo / '.gitignore').write_bytes(b'node_modules/\n')
        (repo / 'node_modules').mkdir()
        with self.windows_git() as platform:
            platform.is_reparse_point.side_effect = lambda path: Path(path).name == 'node_modules'
            platform.inspect_directory_junction.return_value = True
            self._stage_dependency(repo, 'node_modules')
            self._assert_dependency_refused(repo, self.base)  # exact leaf, index only
            wt.git(repo, 'update-index', '--force-remove', 'node_modules')
            self._stage_dependency(repo, 'node_modules/lib/a.txt')
            head = advance_head(repo, self.base)
            wt.git(repo, 'update-index', '--force-remove', 'node_modules/lib/a.txt')
            self._assert_dependency_refused(repo, self.base)  # ancestor, HEAD only
            advance_head(repo, head)
            self._assert_dependency_refused(repo, head)  # ancestor, base only
            platform.inspect_directory_junction.assert_not_called()

    @unittest.skipUnless(pc.IS_WINDOWS, 'NTFS tracked deletion')
    def test_ntfs_junction_replacing_tracked_deletion(self):
        (self.repo / '.gitignore').write_bytes(b'node_modules/\n')
        self._stage_dependency(self.repo, 'node_modules/base.txt')
        head = advance_head(self.repo, self.base)
        wt.git(self.repo, 'update-index', '--force-remove', 'node_modules/base.txt')
        (self.root / 'target').mkdir()
        subprocess.run([os.environ['COMSPEC'], '/d', '/c', 'mklink', '/J', 'node_modules', r'..\target'],
                       cwd=self.repo, check=True, capture_output=True, timeout=10)
        self._assert_dependency_refused(self.repo, self.base)
        advance_head(self.repo, head)
        self._assert_dependency_refused(self.repo, head)

    def _cleanup_fixture(self):
        (self.repo / '.gitignore').write_bytes(b'deps/\ncache/\n')
        wt.git(self.repo, 'add', '.gitignore')
        self.base = advance_head(self.repo, self.base)
        rec = self.create()
        path = Path(rec['worktree_path'])
        digest = wt.candidate_digest(path, ref=self.base)['candidate_digest']
        snap = wt.prepare_resume(str(self.repo), str(path), digest)
        (path / 'deps').mkdir()
        (path / 'cache' / 'deps').mkdir(parents=True)
        return (str(self.repo), str(path), rec['branch_name']), path, wt.manifest_path(path), snap

    def test_cleanup_inventory_and_manifest_fail_before_mutation(self):
        args, path, mp, snap = self._cleanup_fixture()
        before = mp.read_bytes()
        with self.windows_git() as platform, mock.patch.object(wt, '_write_manifest') as write, \
                mock.patch.object(wt, 'remove_snapshot_ref') as delete, \
                mock.patch.object(pc.PinnedDir, 'unbind_directory_junction') as unbind:
            platform.is_reparse_point.side_effect = lambda p: Path(p).name == 'deps'
            platform.inspect_directory_junction.return_value = True
            for limit, value in (('MAX_CLEANUP_ENTRIES', 1), ('MAX_CLEANUP_DEPTH', 1),
                                 ('MAX_CLEANUP_JUNCTIONS', 1), ('MAX_STATE_BYTES', len(before))):
                with self.subTest(limit=limit), mock.patch.object(wt, limit, value), self.assertRaises(wt.BridgeError):
                    wt.cleanup(*args)
            platform.inspect_directory_junction.return_value = False
            with self.assertRaisesRegex(wt.BridgeError, 'unsupported'):
                wt.cleanup(*args)
            platform.inspect_directory_junction.return_value = True
            open_subdir = pc.PinnedDir.open_subdir

            def deny_cache(pin, name):
                if name == 'cache':
                    raise PermissionError
                return open_subdir(pin, name)

            with mock.patch.object(pc.PinnedDir, 'open_subdir', deny_cache), \
                    self.assertRaisesRegex(wt.BridgeError, 'inaccessible'):
                wt.cleanup(*args)
            (path / 'cache' / '.git').mkdir()
            with self.assertRaisesRegex(wt.BridgeError, 'nested'):
                wt.cleanup(*args)
            write.assert_not_called()
            delete.assert_not_called()
            unbind.assert_not_called()
        self.assertEqual(mp.read_bytes(), before)
        self.assertEqual(wt.git(self.repo, 'rev-parse', snap['snapshot_ref']), snap['snapshot_sha'])

    def test_merged_only_cleanup_refuses_hidden_untracked_file_before_mutation(self):
        args, path, mp, snap = self._cleanup_fixture()
        wt.git(path, 'config', 'status.showUntrackedFiles', 'no')
        (path / 'untracked.txt').write_bytes(b'user data')
        self.assertEqual(wt.git(path, 'status', '--porcelain'), '')
        before = mp.read_bytes()
        with self.windows_git() as platform, mock.patch.object(pc.PinnedDir, 'unbind_directory_junction') as unbind:
            platform.is_reparse_point.side_effect = lambda p: Path(p).name == 'deps'
            platform.inspect_directory_junction.return_value = True
            with self.assertRaisesRegex(wt.BridgeError, 'merged_only cleanup requires a clean working tree'):
                wt.cleanup(*args, merged_only=True)
            unbind.assert_not_called()
        self.assertEqual(mp.read_bytes(), before)
        self.assertEqual(wt.git(self.repo, 'rev-parse', snap['snapshot_ref']), snap['snapshot_sha'])

    def test_cleanup_phases_and_retry_keep_merged_only(self):
        args, path, mp, snap = self._cleanup_fixture()
        events = []
        git, write = wt.git, wt._write_manifest

        def observe_write(target, record):
            write(target, record)
            self.assertEqual(record['state'], record['status'])
            events.append(record['state'])

        def observe_git(repo, *cmd):
            self.assertNotIn('--force', cmd)
            self.assertNotIn('-D', cmd)
            if cmd[:2] == ('worktree', 'remove'):
                events.append('remove')
                if events.count('remove') == 1:
                    raise wt.BridgeError('permanent Git error')
            elif cmd[:2] == ('branch', '-d'):
                events.append('branch')
            elif cmd[0] == 'update-ref':
                events.append('snapshot')
            return git(repo, *cmd)

        def unbind(pin, leaf):
            self.assertEqual(wt._read_manifest_file(mp)['state'], 'removing')
            parent = Path(pin.final_path)
            events.append(parent.name)
            (parent / leaf).rmdir()

        with self.windows_git() as platform, mock.patch.object(wt, '_write_manifest', observe_write), \
                mock.patch.object(wt, 'git', observe_git), mock.patch.object(pc.PinnedDir, 'unbind_directory_junction', unbind):
            platform.is_reparse_point.side_effect = lambda p: Path(p).name == 'deps'
            platform.inspect_directory_junction.return_value = True
            with self.assertRaisesRegex(wt.BridgeError, 'permanent'):
                wt.cleanup(*args, merged_only=True)
            self.assertEqual(events, ['removing', 'cache', path.name, 'snapshot', 'remove'])
            self.assertFalse(git(self.repo, 'for-each-ref', snap['snapshot_ref']))
            self.assertTrue(wt.cleanup(*args)['merged_only'])
        self.assertEqual(events[5:], ['removing', 'remove', 'branch', 'removed'])
        self.assertEqual(wt._read_manifest_file(mp)['status'], 'removed')

    def test_cleanup_retry_refuses_reused_branch(self):
        rec = self.create()
        path = Path(rec['worktree_path'])
        args = str(self.repo), str(path), rec['branch_name']
        write = wt._write_manifest

        def fail_final(mp, record):
            if record['state'] == 'removed':
                raise OSError('write interrupted')
            write(mp, record)

        with mock.patch.object(wt, '_write_manifest', fail_final), self.assertRaisesRegex(OSError, 'interrupted'):
            wt.cleanup(*args)
        self.assertFalse(path.exists())
        new_head = advance_head(self.repo, self.base)
        wt.git(self.repo, 'branch', rec['branch_name'], new_head)
        with self.assertRaisesRegex(wt.BridgeError, 'branch changed'):
            wt.cleanup(*args)
        self.assertEqual(wt.git(self.repo, 'rev-parse', rec['branch_name']), new_head)

    def test_cleanup_unbind_failure_retains_snapshot(self):
        args, path, mp, snap = self._cleanup_fixture()
        with self.windows_git() as platform, mock.patch.object(pc.PinnedDir, 'unbind_directory_junction',
                                                               side_effect=PermissionError):
            platform.is_reparse_point.side_effect = lambda p: Path(p).name == 'deps'
            platform.inspect_directory_junction.return_value = True
            with self.assertRaisesRegex(wt.BridgeError, 'unbind'):
                wt.cleanup(*args)
        self.assertEqual(wt._read_manifest_file(mp)['state'], 'removing')
        self.assertTrue(path.exists())
        self.assertEqual(wt.git(self.repo, 'rev-parse', snap['snapshot_ref']), snap['snapshot_sha'])

    def test_cleanup_windows_git_lock_diagnostics(self):
        actual = subprocess.run
        for transient in (False, True):
            rec = self.create()
            path = rec['worktree_path']
            calls = []

            def simulate(cmd, **kwargs):
                if 'remove' in cmd and 'worktree' in cmd:
                    calls.append(cmd)
                    self.assertNotIn('--force', cmd)
                    if len(calls) == 1:
                        error = ("error: failed to delete 'tree': Directory not empty" if transient
                                 else "fatal: 'tree' contains modified or untracked files")
                        return subprocess.CompletedProcess(cmd, 1, '', error)
                return actual(cmd, **kwargs)

            with self.subTest(transient=transient), self.windows_git(), mock.patch.object(wt, 'time', wraps=wt.time) as clock, \
                    mock.patch.object(subprocess, 'run', simulate):
                args = str(self.repo), path, rec['branch_name']
                if transient:
                    self.assertTrue(wt.cleanup(*args, merged_only=True)['cleaned'])
                    clock.sleep.assert_called_once()
                    self.assertEqual(len(calls), 2)
                else:
                    with self.assertRaises(wt.BridgeError):
                        wt.cleanup(*args, merged_only=True)
                    clock.sleep.assert_not_called()
                    self.assertEqual(len(calls), 1)

    def test_partial_add_does_not_claim_checkout_for_removal(self):
        git = wt.git

        def interrupt(repo, *cmd):
            result = git(repo, *cmd)
            if cmd[:2] == ('worktree', 'add'):
                raise wt.BridgeError('add interrupted')
            return result

        with mock.patch.object(wt, 'git', interrupt), self.assertRaisesRegex(wt.BridgeError, 'rollback incomplete'):
            self.create()
        mp, = (self.state / 'worktrees').glob('*.json')
        rec = wt._read_manifest_file(mp)
        self.assertEqual(rec['state'], 'creating')
        wt.verify_registered_branch(self.repo, rec['worktree_path'], rec['branch_name'])

    def test_create_rollback_holds_lease_and_preserves_failed_removal(self):
        git = wt.git

        def interrupt(repo, *cmd):
            if cmd[:2] == ('worktree', 'remove'):
                with self.assertRaisesRegex(wt.BridgeError, 'leased'), wt.hold_lease(cmd[-1], exclusive=True):
                    self.fail('rollback lease missing')
                raise wt.BridgeError('remove interrupted')
            return git(repo, *cmd)

        with self.windows_git(), mock.patch.object(wt, 'git', interrupt), \
                mock.patch.object(wt, '_base_tree_raw_drifts', side_effect=wt.BridgeError('checkout failed')), \
                self.assertRaisesRegex(wt.BridgeError, 'rollback incomplete') as failure:
            self.create()
        self.assertEqual(str(failure.exception.__cause__), 'remove interrupted')
        mp, = (self.state / 'worktrees').glob('*.json')
        rec = wt._read_manifest_file(mp)
        self.assertEqual(rec['state'], 'removing')
        wt.verify_registered_branch(self.repo, rec['worktree_path'], rec['branch_name'])
        self.assertTrue(wt.cleanup(str(self.repo), rec['worktree_path'], rec['branch_name'])['cleaned'])

    def test_create_rollback_unbinds_before_git_and_reports_original_error(self):
        def fail(path, *args, **kwargs):
            (path / '.gitignore').write_bytes(b'deps/\n')
            (path / 'deps').mkdir()
            raise wt.BridgeError('checkout failed')

        with self.windows_git() as platform, mock.patch.object(wt, '_base_tree_raw_drifts', fail), \
                mock.patch.object(pc.PinnedDir, 'unbind_directory_junction', autospec=True,
                                  side_effect=lambda pin, name: (Path(pin.final_path) / name).rmdir()) as unbind:
            platform.is_reparse_point.side_effect = lambda p: Path(p).name == 'deps'
            platform.inspect_directory_junction.return_value = True
            with self.assertRaisesRegex(wt.BridgeError, 'checkout failed'):
                self.create()
            unbind.assert_called_once()
        mp, = (self.state / 'worktrees').glob('*.json')
        rec = wt._read_manifest_file(mp)
        self.assertEqual(rec['state'], 'create_failed')
        self.assertFalse(Path(rec['worktree_path']).exists())
        self.assertFalse(wt.git(self.repo, 'branch', '--list', '--', rec['branch_name']))

    def test_create_rollback_preserves_unsafe_checkout_and_branch(self):
        def fail(path, *args, **kwargs):
            (path / 'unsafe').mkdir()
            raise wt.BridgeError('checkout failed')

        with self.windows_git() as platform, mock.patch.object(wt, '_base_tree_raw_drifts', fail), \
                mock.patch.object(wt, 'git', wraps=wt.git) as git:
            platform.is_reparse_point.side_effect = lambda p: Path(p).name == 'unsafe'
            platform.inspect_directory_junction.return_value = False
            with self.assertRaisesRegex(wt.BridgeError, 'rollback incomplete'):
                self.create()
            self.assertFalse(any(c.args[1:3] in (('worktree', 'remove'), ('branch', '-D')) for c in git.call_args_list))
        mp, = (self.state / 'worktrees').glob('*.json')
        rec = wt._read_manifest_file(mp)
        self.assertEqual(rec['state'], 'creating')
        wt.verify_registered_branch(self.repo, rec['worktree_path'], rec['branch_name'])

    @unittest.skipUnless(pc.IS_WINDOWS, 'NTFS junction cleanup with Git for Windows')
    def test_ntfs_cleanup_keeps_external_target(self):
        (self.repo / '.gitignore').write_bytes(b'deps/\n')
        wt.git(self.repo, 'add', '.gitignore')
        advance_head(self.repo, self.base)
        target = self.root / 'external'
        (target / '.git').mkdir(parents=True)
        (target / '.git' / 'marker').write_bytes(b'intact')
        (target / 'outside').write_bytes(bytes(range(256)))
        for merged in (False, True):
            rec = self.create()
            path = Path(rec['worktree_path'])
            subprocess.run([os.environ['COMSPEC'], '/d', '/c', 'mklink', '/J', 'deps',
                            os.path.relpath(target, path)], cwd=path, check=True, capture_output=True, timeout=10)
            with self.subTest(merged=merged):
                wt.cleanup(str(self.repo), str(path), rec['branch_name'], merged_only=merged)
                self.assertFalse(path.exists())
                self.assertEqual((target / '.git' / 'marker').read_bytes(), b'intact')
                self.assertEqual((target / 'outside').read_bytes(), bytes(range(256)))

    def test_windows_cleanup_protects_base_and_prunes_ignored(self):
        self._stage_dependency(self.repo, 'node_modules/base.txt')
        advance_head(self.repo, self.base)
        rec = self.create()
        path = Path(rec['worktree_path'])
        (path / '.gitignore').write_bytes(b'node_modules/\n')
        wt.git(path, 'update-index', '--force-remove', 'node_modules/base.txt')
        advance_head(path, rec['base_sha'])
        args = str(self.repo), str(path), rec['branch_name']
        with self.windows_git() as platform:
            platform.is_reparse_point.side_effect = lambda p: Path(p).name == 'node_modules'
            platform.inspect_directory_junction.return_value = True
            with self.assertRaisesRegex(wt.BridgeError, 'junction'):
                wt.cleanup(*args)
            platform.inspect_directory_junction.assert_not_called()
            (path / 'other').mkdir()
            (path / '.gitignore').write_bytes(b'other/\n')
            platform.is_reparse_point.side_effect = lambda p: Path(p).name == 'other'
            with mock.patch.object(pc.PinnedDir, 'unbind_directory_junction',
                                   side_effect=lambda name: (path / name).rmdir()) as unbind:
                self.assertTrue(wt.cleanup(*args)['cleaned'])
            unbind.assert_called_once_with('other')
            platform.inspect_directory_junction.assert_called_once()

    def _assert_strict_scans_refuse(self, rec, pattern):
        path = Path(rec['worktree_path'])
        with self.subTest(operation='manifest'), self.assertRaisesRegex(wt.BridgeError, pattern):
            wt._raw_worktree_manifest(path, base_sha=rec['base_sha'])
        with self.subTest(operation='snapshot'), self.assertRaisesRegex(wt.BridgeError, pattern):
            with wt._snapshot_tree_env(path, base_sha=rec['base_sha']):
                self.fail('unsafe snapshot accepted')
        with self.subTest(operation='cleanup'), self.assertRaisesRegex(wt.BridgeError, pattern):
            wt.cleanup(str(self.repo), str(path), rec['branch_name'])

    def test_windows_ignored_directory_with_nested_git(self):
        rec = self.create()
        path = Path(rec['worktree_path'])
        (path / '.gitignore').write_bytes(b'ignored/\n')
        (path / 'ignored' / 'nested' / '.git').mkdir(parents=True)
        with self.windows_git():
            wt._check_digest_paths(path)
            self._assert_strict_scans_refuse(rec, r'nested \.git')

    def test_windows_ignored_directory_with_nested_reparse(self):
        rec = self.create()
        path = Path(rec['worktree_path'])
        (path / '.gitignore').write_bytes(b'node_modules/\n')
        (path / 'node_modules' / 'linked-package').mkdir(parents=True)
        with self.windows_git() as platform:
            platform.is_reparse_point.side_effect = lambda p: Path(p).name == 'linked-package'
            platform.inspect_directory_junction.return_value = False
            wt._check_digest_paths(path)
            platform.inspect_directory_junction.assert_not_called()
            self._assert_strict_scans_refuse(rec, 'unsupported symlink or junction')

    def test_windows_root_git_reparse_refused(self):
        rec = self.create()
        with self.windows_git() as platform:
            platform.is_reparse_point.side_effect = lambda p: Path(p).name == '.git'
            with self.assertRaisesRegex(wt.BridgeError, r'^reparse \.git'):
                wt._check_digest_paths(Path(rec['worktree_path']))
            self._assert_strict_scans_refuse(rec, r'^reparse \.git')
            platform.inspect_directory_junction.assert_not_called()

    def test_windows_digest_order_and_git_listing_reuse(self):
        head = advance_head(self.repo, self.base)
        with self.windows_git(), mock.patch.object(wt, '_git_bytes', wraps=wt._git_bytes) as read, \
                mock.patch.object(wt, 'git', wraps=wt.git) as git, \
                mock.patch.object(wt, '_check_digest_paths', wraps=wt._check_digest_paths) as check:
            calls = mock.Mock()
            calls.attach_mock(git, 'git')
            calls.attach_mock(check, 'check')
            wt.candidate_digest(self.repo, ref=self.base)
            root = str(self.repo).replace('\\', '/')
            self.assertEqual(calls.mock_calls[1:4], [
                mock.call.git(root, 'rev-parse', '--verify', 'HEAD^{commit}'),
                mock.call.git(root, 'rev-parse', '--verify', '--end-of-options', self.base + '^{commit}'),
                mock.call.check(root, base_sha=self.base, head_sha=head)])
            commands = [call.args[1] for call in read.call_args_list]
            for args in (['ls-files', '-v', '-z'], ['ls-files', '--stage', '-z'],
                         ['ls-tree', '-r', '-z', head], ['ls-tree', '-r', '-z', self.base]):
                self.assertEqual(commands.count(args), 1)
            read.reset_mock()
            wt.candidate_digest(self.repo, target='uncommitted')
            self.assertEqual(sum(c.args[1][0] == 'ls-tree' for c in read.call_args_list), 1)

    def test_windows_digest_rejects_reparse_before_descent(self):
        (self.repo / 'junction').mkdir()
        with self.windows_git() as platform:
            platform.is_reparse_point.side_effect = lambda p: Path(p).name == 'junction'
            platform.inspect_directory_junction.return_value = True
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
    def test_windows_normalized_protection_and_nested_reparse(self):
        root = Path('C:/Work')
        pin = mock.MagicMock(final_path=str(root))
        pin.__enter__.return_value = pin
        pin.listdir.return_value = ['Frontend']
        child = pin.open_subdir.return_value.__enter__.return_value
        child.final_path = str(root / 'Frontend')
        child.listdir.return_value = ['NODE_MODULES']
        pin.lstat.return_value.st_mode = child.lstat.return_value.st_mode = stat.S_IFDIR
        pin.lstat.return_value.st_file_attributes = 0x10
        with mock.patch.object(pc, 'IS_WINDOWS', True), mock.patch.object(pc, 'open_pinned_dir', return_value=pin), \
                mock.patch.object(pc, 'is_reparse_point', side_effect=lambda p: p.name == 'NODE_MODULES'), \
                mock.patch.object(pc, 'inspect_directory_junction') as inspect, \
                mock.patch.object(wt, '_git_binary', return_value='git'), mock.patch.object(wt, 'safe_git_env'), \
                mock.patch.object(subprocess, 'run') as run:
            protected = wt._protected_tracked_paths(
                root, index_raw=b'H Src\\lib/name\t.txt\0', refs=(),
                extra_tree_raws=(b'100644 blob oid\tfrontend/node_modules\0',))
            self.assertEqual(protected, {'src', r'src\lib', 'src\\lib\\name\t.txt',
                                         'frontend', r'frontend\node_modules'})
            run.return_value.returncode = 0
            with self.assertRaisesRegex(wt.BridgeError, 'junction'):
                wt._check_worktree_dirs(root, protected_paths=protected)
            run.assert_not_called()
            inspect.assert_not_called()
            inspect.return_value = False
            run.return_value.returncode = 1
            with self.assertRaisesRegex(wt.BridgeError, 'junction'):
                wt._check_worktree_dirs(root, protected_paths=set())
            inspect.assert_called_once_with(child, 'NODE_MODULES')
            run.assert_not_called()
            inspect.return_value = True
            run.return_value.returncode = 0
            wt._check_worktree_dirs(root, protected_paths=set())
            self.assertEqual(run.call_args.args[0][-1], 'Frontend/NODE_MODULES')
            child.open_subdir.assert_not_called()
            child.listdir.return_value = ['.GiT']
            with self.assertRaisesRegex(wt.BridgeError, 'nested'):
                wt._check_worktree_dirs(root, protected_paths=set())

    def test_windows_prune_requires_successful_ignore_and_supported_type(self):
        root = Path('C:/Work')
        pin = mock.MagicMock(final_path=str(root))
        pin.__enter__.return_value = pin
        pin.listdir.return_value = ['deps']
        pin.lstat.return_value.st_mode = stat.S_IFDIR
        pin.lstat.return_value.st_file_attributes = 0x10
        with mock.patch.object(pc, 'IS_WINDOWS', True), mock.patch.object(pc, 'open_pinned_dir', return_value=pin), \
                mock.patch.object(pc, 'is_reparse_point') as reparse, \
                mock.patch.object(pc, 'inspect_directory_junction') as inspect, \
                mock.patch.object(wt, '_git_binary', return_value='git'), mock.patch.object(wt, 'safe_git_env'), \
                mock.patch.object(subprocess, 'run') as run:
            inspect.return_value = True
            for is_link in (True, False):
                reparse.return_value = is_link
                run.return_value.returncode = 128
                with self.assertRaisesRegex(wt.BridgeError, 'verify ignored'):
                    wt._check_worktree_dirs(root, protected_paths=set(), prune_ignored_dirs=True)
                run.return_value.returncode = 0
                wt._check_worktree_dirs(root, protected_paths=set(), prune_ignored_dirs=True)
                self.assertEqual(run.call_args.args[0][-4:], ['check-ignore', '-q', '--', 'deps'])
            reparse.return_value = True
            inspect.return_value = False  # e.g. volume mount point or directory symlink
            run.reset_mock()
            with self.assertRaisesRegex(wt.BridgeError, 'junction'):
                wt._check_worktree_dirs(root, protected_paths=set())
            run.assert_not_called()
            reparse.return_value = False
            pin.lstat.return_value.st_file_attributes = 0x410
            with self.assertRaisesRegex(wt.BridgeError, 'entry changed'):
                wt._check_worktree_dirs(root, protected_paths=set())
            run.assert_not_called()
            pin.lstat.return_value.st_file_attributes = 0x10
            reparse.side_effect = [False, True]
            with self.assertRaisesRegex(wt.BridgeError, 'directory changed'):
                wt._check_worktree_dirs(root, protected_paths=set(), prune_ignored_dirs=True)
            pin.open_subdir.assert_not_called()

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
            advance_head(repo)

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
