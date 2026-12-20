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


    def _assert_strict_scans_refuse(self, rec, pattern):
        path = Path(rec['worktree_path'])
        with self.subTest(operation='manifest'), self.assertRaisesRegex(wt.BridgeError, pattern):
            wt._raw_worktree_manifest(path, base_sha=rec['base_sha'])
        with self.subTest(operation='snapshot'), self.assertRaisesRegex(wt.BridgeError, pattern):
            with wt._snapshot_tree_env(path, base_sha=rec['base_sha']):
                self.fail('unsafe snapshot accepted')
        with self.subTest(operation='cleanup'), self.assertRaisesRegex(wt.BridgeError, pattern):
            wt.cleanup(str(self.repo), str(path), rec['branch_name'])


if __name__ == '__main__':
    unittest.main()
