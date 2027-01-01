"""Local Git fixtures for worktree portability. No CLI workers or network services."""
import ast
import contextlib
from concurrent.futures import ThreadPoolExecutor
import hashlib
import ntpath
import os
from pathlib import Path
import stat
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest import mock

# Support unittest file paths from the repository root as well as discovery.
if __package__ and str(Path(__file__).resolve().parent) not in sys.path:
    sys.path.insert(0, str(Path(__file__).resolve().parent))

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


    def test_windows_review_scope_and_modes(self):
        folder = self.repo / 'Src'
        folder.mkdir()
        script = folder / 'run'
        script.write_bytes(b'first\n')
        wt.git(self.repo, 'add', '--chmod=+x', 'Src/run')
        script.write_bytes(b'next\n')
        (folder / 'new').write_bytes(b'new\n')
        with self.windows_git():
            result = wt.build_review_evidence(folder, 'uncommitted')
            self.assertEqual(result['cwd_rel'], 'Src')
            self.assertEqual(result['changed_paths'], ['Src/new', 'Src/run'])
            live = result['evidence_text'].split('LAYER working-tree')[1]
            self.assertIn('100755 -> 100755', live)
            self.assertIn('000000 -> 100644', live)
            wt._review_scope('src', [b'SRC/run'])
            (self.repo / 'outside').write_bytes(b'blocked')
            with self.assertRaisesRegex(wt.ReviewEvidenceError, 'outside cwd'):
                wt.build_review_evidence(folder, 'uncommitted')

    def test_windows_review_rejects_reparse_entries(self):
        (self.repo / 'junction').mkdir()
        (self.repo / 'junction' / 'file').write_bytes(b'outside')
        for leaf in ('base.txt', 'junction'):
            with self.subTest(leaf=leaf), self.windows_git() as platform:
                platform.is_reparse_point.side_effect = lambda path: Path(path).name == leaf
                platform.inspect_directory_junction.return_value = True
                with self.assertRaises(wt.ReviewEvidenceError):
                    wt.build_review_evidence(self.repo, 'base', value=self.base)

    def test_line_metrics_across_platforms(self):
        (self.repo / 'base.txt').write_bytes(b'a\nb\n')
        extra = self.repo / 'new'
        extra.mkdir()
        target = extra / 'text'
        target.write_bytes(b'first\nlast')
        for platform in (contextlib.nullcontext(), self.windows_git()):
            with platform:
                self.assertEqual(wt.delta_lines_changed(self.repo, self.base), (5, False))
                with mock.patch.object(wt, 'max_digest_bytes', return_value=2):
                    self.assertEqual(wt.delta_lines_changed(self.repo, self.base), (None, True))
        target.write_bytes(b'bin\0data')
        self.assertEqual(wt.delta_lines_changed(self.repo, self.base), (None, True))
        wt.git(self.repo, 'add', 'new')
        self.assertEqual(wt.delta_lines_changed(self.repo, self.base), (None, True))
        self.assertEqual(wt.delta_lines_changed(self.repo, 'missing-ref'), (None, True))

    def test_detached_read_preserves_named_job(self):
        jid = 'f' * 32
        ctx = dict(cwd=str(self.repo), engine='codex', timeout_sec=20, model='fixture', effort='high',
                   target='uncommitted', value=None, extra={}, instructions='')
        with mock.patch.object(pc, 'IS_WINDOWS', True), mock.patch.object(runner, 'run_engine',
                return_value=dict(ok=True, answer='ok')) as engine:
            jobs._run_read_engine('review', ctx, '', None, mock.Mock(), None, jid, None, None, None)
            self.assertEqual(engine.call_args.kwargs['job_name'], pc.job_object_name(jid))

    def test_streamed_candidate_and_raw_fingerprints(self):
        files = {b'empty': b'', b'large': bytes(range(256)) * 513 + b'\x1a\r\n'}
        for name, data in files.items():
            (self.repo / name.decode()).write_bytes(data)

        # Reconstruct the original v1 framing with whole payloads independently.
        for platform in (contextlib.nullcontext(), self.windows_git()):
            with platform:
                candidate = hashlib.sha256(b'ai-bridge-candidate-v1\0')
                content = hashlib.sha256(b'ai-bridge-content-v1\0')
                wt._hash_record(candidate, b'mode', b'worktree')
                for digest in (candidate, content):
                    wt._hash_record(digest, b'base', self.base.encode())
                wt._hash_record(candidate, b'head', self.base.encode())
                candidate.update(b'diff-wt\0\0len=0\0diff-idx\0\0len=0\0')
                for name, data in files.items():
                    mode = 0o644 if wt.pc.IS_WINDOWS else (self.repo / name.decode()).stat().st_mode & 0o777
                    wt._hash_record(candidate, b'untracked-file', name)
                    wt._hash_record(candidate, b'mode', oct(mode).encode())
                    wt._hash_record(content, b'path', name)
                    wt._hash_record(content, b'kind', b'file')
                    wt._hash_record(content, b'executable', b'0')
                    for digest in (candidate, content):
                        digest.update(b'content\0' + data + b'\0len=%d\0' % len(data))
                raw = 'sha256:' + content.hexdigest()
                wt._hash_record(candidate, b'raw-content', raw.encode())
                result = wt.candidate_digest(self.repo, ref=self.base)
                self.assertEqual(result['content_digest'], raw)
                self.assertEqual(result['candidate_digest'], 'sha256:' + candidate.hexdigest())

        data = files[b'large']
        (self.repo / 'base.txt').write_bytes(data)
        fp = '0:' + hashlib.sha256(data).hexdigest()
        with self.windows_git(), mock.patch.object(pc.PinnedDir, 'read_regular_file', side_effect=AssertionError):
            tree = wt._git_bytes(self.repo, ['ls-tree', '-r', '-z', self.base])
            with mock.patch.object(os, 'read', wraps=os.read) as read:
                captured = wt._base_tree_raw_drifts(self.repo, self.base, tree, capture_digests=True, index_modes={})
            self.assertEqual(captured, {'base.txt': fp})
            self.assertGreaterEqual(read.call_count, 3)
            self.assertTrue(all(0 < call.args[1] <= 65536 for call in read.call_args_list))
            manifest = wt._raw_worktree_manifest(self.repo)
            self.assertEqual(set(manifest), {b'base.txt', *files})
            self.assertEqual(manifest[b'large'], 'file:' + fp)
            self.assertEqual(manifest[b'base.txt'], 'file:' + fp)

    def test_windows_pin_prefix_reuse_and_guards(self):
        deep = self.repo / 'src' / 'deep' / 'first'
        deep.mkdir(parents=True)
        for i in range(12):
            (deep / str(i)).write_bytes(bytes([i]))
        (deep.parent / 'next').mkdir()
        (deep.parent / 'nested' / '.git').mkdir(parents=True)
        pins = []
        open_subdir = pc.PinnedDir.open_subdir

        def remember(pin, name):
            child = open_subdir(pin, name)
            pins.append(child)
            return child

        def closed(pin):
            return pin.fd is None and pin.handle is None

        with self.windows_git() as platform, mock.patch.object(pc.PinnedDir, 'open_subdir', remember):
            with wt._WindowsDirCache(self.repo) as dirs:
                root = dirs.root
                for i in range(12):
                    with dirs.entry(['src', 'deep', 'first', str(i)]) as (kind, fd, size):
                        self.assertEqual((kind, size, os.read(fd, 1)), ('file', 1, bytes([i])))
                    with self.assertRaises(OSError):
                        os.fstat(fd)
                platform.open_pinned_dir.assert_called_once_with(self.repo)
                self.assertEqual(len(pins), 3)
                with dirs.entry(['src', 'deep', 'next', 'absent']) as entry:
                    self.assertEqual(entry, ('missing', None, 0))
                    self.assertTrue(closed(pins[2]))
                    self.assertFalse(closed(pins[1]))
                with self.assertRaisesRegex(wt.BridgeError, 'nested git'), \
                        dirs.entry(['src', 'deep', 'nested', 'file']):
                    self.fail('accepted a nested repository')
                platform.is_reparse_point.side_effect = lambda path: Path(path).name == 'next'
                with self.assertRaisesRegex(wt.BridgeError, 'traverses symlink or junction'), \
                        dirs.entry(['src', 'deep', 'next', 'file']):
                    self.fail('accepted a reparse parent')
                with mock.patch.object(os, 'fstat', return_value=mock.Mock(st_mode=stat.S_IFREG, st_size=2)), \
                        self.assertRaisesRegex(wt.BridgeError, 'file changed'), \
                        dirs.entry(['src', 'deep', 'first', '0']):
                    self.fail('accepted a size change')
            self.assertTrue(all(closed(pin) for pin in [root, *pins]))

    def test_windows_batched_ignore_prunes_except_cleanup(self):
        rec = self.create()
        path = Path(rec['worktree_path'])
        (path / '.gitignore').write_bytes(b'cache*/\n')
        for name in ('cache one', 'cache-two'):
            (path / name / 'deep' / 'nested' / '.git').mkdir(parents=True)
        (path / 'visible').mkdir()
        real_run = subprocess.run
        with self.windows_git() as platform, mock.patch.object(subprocess, 'run', wraps=real_run) as run:
            wt._check_worktree_dirs(path, protected_paths=set(), prune_ignored_dirs=True)
            queries = [call for call in run.call_args_list if 'check-ignore' in call.args[0]]
            self.assertEqual(len(queries), 1)
            self.assertEqual(queries[0].args[0][-3:], ['check-ignore', '--stdin', '-z'])
            self.assertCountEqual(queries[0].kwargs['input'].split(b'\0'),
                                  [b'cache one', b'cache-two', b'visible', b''])
            manifest = wt._raw_worktree_manifest(path, base_sha=self.base)
            self.assertEqual(set(manifest), {b'base.txt', b'.gitignore'})
            with wt._snapshot_tree_env(path, read_only=True, base_sha=self.base) as (tree, _):
                self.assertTrue(tree)
            with self.assertRaisesRegex(wt.BridgeError, r'nested \.git'):
                wt._check_worktree_dirs(path, protected_paths=set(), cleanup=True)

            def replace_after_check(*args, **kwargs):
                result = real_run(*args, **kwargs)
                platform.is_reparse_point.side_effect = lambda p: Path(p).name == 'cache-two'
                return result

            run.side_effect = replace_after_check
            with self.assertRaisesRegex(wt.BridgeError, 'ignored directory changed'):
                wt._check_worktree_dirs(path, protected_paths=set(), prune_ignored_dirs=True)

    def test_windows_batched_ignore_preserves_sibling_case(self):
        # Simulate a case-sensitive directory even on case-insensitive hosts.
        with self.windows_git() as platform, mock.patch.object(subprocess, 'run') as run:
            platform.normalize_path_key.side_effect = ntpath.normcase
            pin = mock.Mock(final_path=str(self.repo))
            platform.open_pinned_dir.side_effect = None
            platform.open_pinned_dir.return_value = contextlib.nullcontext(pin)
            pin.listdir.return_value = ['Build', 'build']
            pin.lstat.return_value = mock.Mock(st_mode=stat.S_IFDIR, st_file_attributes=0)
            child = mock.Mock()
            child.listdir.return_value = []
            pin.open_subdir.return_value = contextlib.nullcontext(child)
            run.return_value = mock.Mock(returncode=0, stdout=b'build\0')
            platform.is_reparse_point.return_value = False
            wt._check_worktree_dirs(self.repo, protected_paths=set(), prune_ignored_dirs=True)
            self.assertEqual(run.call_args.kwargs['input'], b'Build\0build\0')
            with self.subTest(kind='ordinary'):
                pin.open_subdir.assert_called_once_with('Build')

            platform.is_reparse_point.side_effect = lambda p: p.name == 'Build'
            platform.inspect_directory_junction.return_value = True
            with self.assertRaisesRegex(wt.BridgeError, 'unsupported symlink or junction'):
                wt._check_worktree_dirs(self.repo, protected_paths=set(), prune_ignored_dirs=True)

    def test_observation_shares_raw_scan_and_resets(self):
        rec = self.create()
        path = Path(rec['worktree_path'])
        before = wt.candidate_digest(path, ref=self.base)
        snap = wt.prepare_resume(str(self.repo), str(path), before['candidate_digest'])
        (path / 'base.txt').write_bytes(b'changed\n')
        (path / 'src').mkdir()
        (path / 'src' / 'new').write_bytes(b'\x00untracked')
        with self.windows_git():
            candidate = wt.candidate_digest(path, ref=self.base)
            content = wt.content_digest(path, self.base)
            files = wt.changed_files(path, self.base)
            manifest = wt._raw_worktree_manifest(path, base_sha=self.base)
            delta = wt._live_delta_bytes(path, snap['snapshot_ref'])
            with mock.patch.object(wt, 'git_config_args', wraps=wt.git_config_args) as probe, \
                    mock.patch.object(wt, '_TrackedState', wraps=wt._TrackedState) as listings, \
                    mock.patch.object(wt, '_hash_file', wraps=wt._hash_file) as hashed, \
                    wt.observe_worktree(path, self.base):
                self.assertEqual(wt.candidate_digest(path, ref=self.base), candidate)
                self.assertEqual(wt.content_digest(path, self.base), content)
                self.assertEqual(wt.changed_files(path, self.base), files)
                before_plumbing = probe.call_count
                self.assertEqual(wt._raw_worktree_manifest(path, base_sha=self.base), manifest)
                self.assertEqual(wt._live_delta_bytes(path, snap['snapshot_ref']), delta)
                self.assertEqual(probe.call_count, before_plumbing)
                self.assertEqual(wt.stats(rec, verify_after=False)['changed_files'], files)
                raw = [c for c in hashed.call_args_list if c.args[4] == 'RAW_MANIFEST_BYTES']
                self.assertEqual(len(raw), 2)
                self.assertEqual([h.name for h in raw[0].args[5:]], ['sha1', 'sha256'])
                listings.assert_called_once()
                self.assertGreater(probe.call_count, before_plumbing)
            (path / 'base.txt').write_bytes(b'another\n')
            self.assertNotEqual(wt._raw_worktree_manifest(path), manifest)
            self.assertNotEqual(wt.candidate_digest(path, ref=self.base), candidate)

    def test_scoped_git_config_reprobes_filter_capable_commands(self):
        rec = self.create()
        path = Path(rec['worktree_path'])
        marker = self.root / 'filter-ran'
        py = Path(sys.executable).as_posix()
        sentinel = (f'"{py}" -c "import pathlib,sys; '
                    f'pathlib.Path(sys.argv[1]).write_text(\'ran\'); sys.exit(1)" "{marker.as_posix()}"')
        (path / '.gitattributes').write_bytes(b'base.txt filter=late diff=late\n')
        (path / 'base.txt').write_bytes(b'modified\n')
        with wt.observe_worktree(path, self.base):
            self.assertTrue(wt._raw_worktree_manifest(path, base_sha=self.base))
            config_file = Path(wt.git(self.repo, 'rev-parse', '--git-common-dir'))
            if not config_file.is_absolute():
                config_file = (self.repo / config_file).resolve()
            with (config_file / 'config').open('a', encoding='utf-8') as handle:
                handle.write(f'\n[filter "late"]\n\tclean = {sentinel}\n\trequired = true\n'
                             f'[diff "late"]\n\ttextconv = {sentinel}\n')
            self.assertTrue(wt.git(path, 'status', '--short'))
            self.assertTrue(wt.git(path, 'diff', '--no-ext-diff', '--no-textconv', self.base, '--'))
            self.assertTrue(wt.candidate_digest(path, ref=self.base)['candidate_digest'])
            with wt._snapshot_tree_env(path, read_only=True, base_sha=self.base) as (tree, _):
                self.assertTrue(tree)
        self.assertFalse(marker.exists())

    def test_observation_separate_base_and_manifest_limits(self):
        (self.repo / '.gitignore').write_bytes(b'base.txt\n')
        wt.git(self.repo, 'add', '.gitignore')
        base = advance_head(self.repo, self.base)
        wt.git(self.repo, 'update-index', '--force-remove', 'base.txt')
        (self.repo / 'other').write_bytes(b'other')
        with self.windows_git(), mock.patch.object(wt, 'max_raw_manifest_files', return_value=2), \
                mock.patch.object(wt, 'max_raw_manifest_bytes', return_value=14):
            # base.txt is still on disk, ignored and staged for deletion. Only the base pays for it.
            expected = wt._raw_worktree_manifest(self.repo, base_sha=base)
            self.assertEqual(set(expected), {b'.gitignore', b'other'})
            with wt.observe_worktree(self.repo, base):
                wt.candidate_digest(self.repo, ref=base)
                self.assertEqual(wt._raw_worktree_manifest(self.repo, base_sha=base), expected)

    def test_candidate_defers_live_manifest_limits_and_reuses_base_reads(self):
        payloads = {b'base\n'}
        for i in range(99):
            data = f'tracked-{i}'.encode()
            (self.repo / f'file-{i}').write_bytes(data)
            payloads.add(data)
        wt.git(self.repo, 'add', '.')
        base = advance_head(self.repo, self.base)
        # Charge the untracked file first so the last cached entry crosses the byte limit.
        (self.repo / 'aaa').write_bytes(b'x' * (1048577 - sum(map(len, payloads))))
        for files, size, error in [('100', '1048577', 'RAW_MANIFEST_FILES'),
                                   ('101', '1048576', 'RAW_MANIFEST_BYTES')]:
            with self.subTest(error=error), self.windows_git(), mock.patch.dict(
                    os.environ, AI_BRIDGE_MAX_RAW_MANIFEST_FILES=files, AI_BRIDGE_MAX_RAW_MANIFEST_BYTES=size), \
                    wt.observe_worktree(self.repo, base):
                wt.candidate_digest(self.repo, ref=base)
                with self.assertRaisesRegex(wt.BridgeError, error):
                    wt._raw_worktree_manifest(self.repo, base_sha=base)

        reads = []
        read = os.read

        def count_payloads(fd, size):
            chunk = read(fd, size)
            if chunk in payloads:
                reads.append(chunk)
            return chunk

        with self.windows_git(), mock.patch.dict(os.environ, AI_BRIDGE_MAX_RAW_MANIFEST_FILES='101',
                                                  AI_BRIDGE_MAX_RAW_MANIFEST_BYTES='1048577'), \
                mock.patch.object(os, 'read', count_payloads), wt.observe_worktree(self.repo, base):
            wt.candidate_digest(self.repo, ref=base)
            self.assertEqual(len(wt._raw_worktree_manifest(self.repo, base_sha=base)), 101)
            self.assertCountEqual(reads, payloads)

    def test_snapshot_rechecks_dirs_and_config_inside_observation(self):
        real_run = subprocess.run

        def mutate_after_update_index(*args, **kwargs):
            result = real_run(*args, **kwargs)
            cmd = args[0] if args else ()
            if 'update-index' in cmd:
                real_run([wt._git_binary(), '-C', str(self.repo), 'config', 'filter.mid.required', 'true'],
                         check=True, env=wt.safe_git_env(), stdin=subprocess.DEVNULL,
                         stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=10)
            return result

        with self.windows_git(), wt.observe_worktree(self.repo, self.base) as obs:
            wt.candidate_digest(self.repo, ref=self.base)
            wt._raw_worktree_manifest(self.repo, base_sha=self.base)
            wt.git(self.repo, 'config', 'filter.late.required', 'true')
            with mock.patch.object(wt, '_check_worktree_dirs', wraps=wt._check_worktree_dirs) as walk, \
                    mock.patch.object(wt, 'git_config_args', wraps=wt.git_config_args) as probe, \
                    mock.patch.object(subprocess, 'run', side_effect=mutate_after_update_index) as run, \
                    wt._snapshot_tree_env(self.repo, read_only=True, base_sha=self.base):
                with self.subTest(check='directories'):
                    walk.assert_called_once_with(self.repo, protected_paths=obs.state.protected_paths(self.repo),
                                                 prune_ignored_dirs=True)
                self.assertEqual(probe.call_count, 2)
                staging = [c.args[0] for c in run.call_args_list if 'GIT_INDEX_FILE' in c.kwargs['env']]
                self.assertTrue(staging)
                for command in staging:
                    self.assertIn('filter.late.required=false', command)
                add_cmds = [command for command in staging if 'add' in command]
                self.assertEqual(len(add_cmds), 1)
                self.assertIn('filter.mid.required=false', add_cmds[0])

    def test_stats_and_resume_recheck_after_observation(self):
        rec = self.create()
        path = Path(rec['worktree_path'])
        tracked = path / 'base.txt'
        original = tracked.read_bytes()
        (path / '.gitattributes').write_bytes(b'*.txt text eol=lf\n')
        capture = wt.capture_snapshot

        def mutate(*args, **kwargs):
            # Git normalizes this edit away. Only a new raw scan can see it.
            tracked.write_bytes(b'base\r\n')
            self.assertEqual(wt.git(path, 'diff', '--name-only', self.base, '--'), '')
            return []

        def mutate_after_snapshot(*args, **kwargs):
            result = capture(*args, **kwargs)
            mutate()
            return result

        with self.windows_git(), wt.observe_worktree(path, self.base):
            with mock.patch.object(wt, 'ignored_new_entries', side_effect=mutate), \
                    self.assertRaisesRegex(wt.BridgeError, 'worktree mutated while computing stats'):
                wt.stats(rec)
            tracked.write_bytes(original)
            digest = wt.candidate_digest(path, ref=self.base)['candidate_digest']
            with mock.patch.object(wt, 'capture_snapshot', side_effect=mutate_after_snapshot), \
                    self.assertRaisesRegex(wt.BridgeError, 'candidate mutated while preparing resume'):
                wt.prepare_resume(str(self.repo), str(path), digest)

    def test_observation_detects_mid_scan_drift_between_base_and_content_digest(self):
        rec = self.create()
        path = Path(rec['worktree_path'])
        tracked = path / 'base.txt'
        tracked.write_bytes(b'modified\n')
        real_drifts = wt._base_tree_raw_drifts

        def mutate_after_base_scan(*args, **kwargs):
            result = real_drifts(*args, **kwargs)
            tracked.write_bytes(b'modified\r\n')
            return result

        with mock.patch.object(wt, '_base_tree_raw_drifts', side_effect=mutate_after_base_scan), \
                wt.observe_worktree(path, self.base), \
                self.assertRaisesRegex(wt.BridgeError, 'worktree mutated during observation'):
            wt.candidate_digest(path, ref=self.base)
            self.assertFalse(wt.git(path, 'for-each-ref', wt.SNAPSHOT_REF_PREFIX))

    def test_scale_errors_report_budget_and_need(self):
        with mock.patch.dict(os.environ, AI_BRIDGE_MAX_DIGEST_BYTES='1048576',
                             AI_BRIDGE_MAX_RAW_MANIFEST_BYTES='1048576', AI_BRIDGE_MAX_RAW_MANIFEST_FILES='100',
                             AI_BRIDGE_MAX_CHECKOUT_SIDECAR_BYTES='65536'):
            (self.repo / 'large').write_bytes(b'x' * 1048577)
            with self.assertRaisesRegex(wt.BridgeError, '1048576.*1048577.*AI_BRIDGE_MAX_DIGEST_BYTES'):
                wt.candidate_digest(self.repo, ref=self.base)
            with self.windows_git(), self.assertRaisesRegex(
                    wt.BridgeError, '1048576.*1048582.*AI_BRIDGE_MAX_RAW_MANIFEST_BYTES'):
                wt._raw_worktree_manifest(self.repo)
            many = self.repo / 'many'
            many.mkdir()
            for i in range(99):
                (many / str(i)).touch()
            with self.assertRaisesRegex(wt.BridgeError, '100.*101.*AI_BRIDGE_MAX_RAW_MANIFEST_FILES'):
                wt._raw_worktree_manifest(self.repo)
            mp = wt.manifest_path(self.repo)
            pc.atomic_write_bytes(mp, b'{}')
            oversized = {'base.txt': 'x' * 65536}
            with self.assertRaisesRegex(wt.BridgeError, '65536.*need.*AI_BRIDGE_MAX_CHECKOUT_SIDECAR_BYTES'):
                wt._write_checkout_sidecar(mp, self.base, oversized)
            with mock.patch.dict(os.environ, AI_BRIDGE_MAX_CHECKOUT_SIDECAR_BYTES='131072'):
                wt._write_checkout_sidecar(mp, self.base, oversized)
            with self.assertRaisesRegex(wt.BridgeError, '65536.*need.*AI_BRIDGE_MAX_CHECKOUT_SIDECAR_BYTES'):
                wt._load_checkout_raw_digests(self.repo, self.base)

        with self.windows_git() as platform, mock.patch.dict(os.environ, AI_BRIDGE_MAX_CLEANUP_ENTRIES='100',
                                                             AI_BRIDGE_MAX_CLEANUP_DEPTH='4',
                                                             AI_BRIDGE_MAX_CLEANUP_JUNCTIONS='1'):
            root = self.root / 'inventory'
            (root / '1/2/3/4/5').mkdir(parents=True)
            with self.assertRaisesRegex(wt.BridgeError, '4.*5.*AI_BRIDGE_MAX_CLEANUP_DEPTH'):
                wt._check_worktree_dirs(root, cleanup=True)
            (many / '100').touch()
            (many / '101').touch()
            with self.assertRaisesRegex(wt.BridgeError, '100.*101.*AI_BRIDGE_MAX_CLEANUP_ENTRIES'):
                wt._check_worktree_dirs(many, cleanup=True)
            platform.is_reparse_point.side_effect = lambda p: Path(p).name in ('1', 'other')
            platform.inspect_directory_junction.return_value = True
            (root / 'other').mkdir()
            with mock.patch.object(subprocess, 'run', return_value=mock.Mock(returncode=0)), \
                    self.assertRaisesRegex(wt.BridgeError, '1.*2.*AI_BRIDGE_MAX_CLEANUP_JUNCTIONS'):
                wt._check_worktree_dirs(root, protected_paths=set(), cleanup=True)

    def test_convergence_window_and_snapshot_reuse(self):
        refs = list('abcdef')
        meta = dict(refs=refs, oids={ref: ref for ref in refs}, heads=dict.fromkeys(refs, self.base))
        for count, broken, streak, capped in ((5, None, 5, False), (6, None, 5, True),
                                             (6, 'b', 4, False), (6, 'e', 1, False)):
            def diff(repo, left, right):
                if left not in refs:
                    return b''
                return b'other\0' if left == broken else b'hot\0'

            with self.subTest(count=count, broken=broken), \
                    mock.patch.object(wt, 'git_config_args', wraps=wt.git_config_args) as probe, \
                    mock.patch.object(wt, '_snapshot_index_parent', return_value=self.base) as parent, \
                    mock.patch.object(wt, '_snapshot_raw_state', return_value=({}, self.base)) as raw, \
                    mock.patch.object(wt, '_committed_delta_bytes', side_effect=diff):
                row = wt.rework_convergence(self.repo, {}, meta=dict(meta, refs=refs[:count]),
                                            latest_raw_delta=[b'hot'])
                self.assertEqual(row['consecutive_same_file_resumes'], streak)
                self.assertIs(row['consecutive_same_file_resumes_capped'], capped)
                self.assertEqual(row['rework_hotspot_files'], ['hot'] if streak >= 2 else [])
                if capped:
                    self.assertIn('5+', row['rework_pingpong_warning'])
                probe.assert_called_once_with(self.repo)
                for reader in (raw, parent):
                    self.assertCountEqual([call.args[1] for call in reader.call_args_list],
                                          refs[:count][-(2 if streak == 1 else 5):])

    @unittest.skipIf(pc.IS_WINDOWS, 'raw POSIX path bytes')
    def test_convergence_raw_paths_and_hotspot_limit(self):
        # Inject raw Git records even on filesystems that cannot store invalid UTF-8.
        paths = [b'\xff', b'non-utf8:hex:ff', b'line\nbreak', b'z']
        refs = list('abc')
        meta = dict(refs=refs, oids={ref: ref for ref in refs}, heads=dict.fromkeys(refs, self.base))
        for filenames in (paths, paths + [b'x%d' % i for i in range(22)]):
            with mock.patch.object(wt, 'delta_between_snapshots_bytes', return_value=filenames):
                row = wt.rework_convergence(self.repo, {}, meta=meta, latest_raw_delta=filenames + [b'only'])
            self.assertEqual(row['rework_hotspot_files'], [wt.encode_path_json(p) for p in sorted(filenames)[:20]])
            self.assertIs(row.get('rework_hotspot_files_truncated', False), len(filenames) > 20)
            self.assertEqual(row['previous_delta_files_count'], len(filenames))
            self.assertIn(str(len(filenames)), row['rework_pingpong_warning'])
            self.assertNotIn('line', row['rework_pingpong_warning'])
            self.assertNotIn('non-utf8', row['rework_pingpong_warning'])

    def test_soft_and_configured_rework_caps_preserve_chain(self):
        rec = self.create()
        path = rec['worktree_path']
        args = (str(self.repo), path, wt.candidate_digest(path, ref=self.base)['candidate_digest'])
        with mock.patch.dict(os.environ):
            os.environ.pop('AI_BRIDGE_REWORK_CAP', None)
            for invalid in (dict(allow_extra_rework=1), dict(extra_rework_reason='unexpected'),
                            dict(allow_extra_rework=True, extra_rework_reason='x' * 501)):
                with self.assertRaises(wt.BridgeError):
                    wt.prepare_resume(*args, **invalid)
            first = wt.prepare_resume(*args)
            self.assertNotIn('rework_cap_warning', first)
            second = wt.prepare_resume(*args)
            self.assertIn('rework_cap_warning', second)
            with mock.patch.dict(os.environ, AI_BRIDGE_REWORK_CAP='2'):
                with self.assertRaisesRegex(wt.BridgeError, 'hard cap=2'):
                    wt.prepare_resume(*args)
                with self.assertRaisesRegex(wt.BridgeError, 'extra_rework_reason'):
                    wt.prepare_resume(*args, allow_extra_rework=True, extra_rework_reason=' ')
            third = wt.prepare_resume(*args)
            self.assertIn('rework_cap_warning', third)
            self.assertNotIn('extra_rework_override', third)
            os.environ['AI_BRIDGE_REWORK_CAP'] = '4'
            self.assertIsNone(wt.rework_cap_warning(3))
            self.assertIn('hard cap=4', wt.rework_cap_warning(4))
            os.environ['AI_BRIDGE_REWORK_CAP'] = '2'
            fourth = wt.prepare_resume(*args, allow_extra_rework=True, extra_rework_reason='verify follow-up')
            self.assertTrue(fourth['extra_rework_override'])
            self.assertIn('rework_cap_warning', fourth)
        record = wt.owned_manifest(str(self.repo), path)
        refs = [step['snapshot_ref'] for step in (first, second, third, fourth)]
        self.assertEqual(record['resume_count'], 4)
        self.assertEqual(record['latest_snapshot_ref'], refs[-1])
        self.assertEqual(wt.verify_snapshot_history(self.repo, record)['refs'], refs)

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

    @unittest.skipUnless(pc.IS_WINDOWS, 'NTFS junctions and Git for Windows')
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

    def test_windows_root_git_and_nonignored_dir_reparse_refused(self):
        rec = self.create()
        with self.windows_git() as platform:
            platform.is_reparse_point.side_effect = lambda p: Path(p).name == '.git'
            with self.assertRaisesRegex(wt.BridgeError, r'^reparse \.git'):
                wt._check_digest_paths(Path(rec['worktree_path']))
            self._assert_strict_scans_refuse(rec, r'^reparse \.git')
            platform.inspect_directory_junction.assert_not_called()
        (self.repo / 'junction').mkdir()
        with self.windows_git() as platform:
            platform.is_reparse_point.side_effect = lambda p: Path(p).name == 'junction'
            platform.inspect_directory_junction.return_value = True
            with self.assertRaisesRegex(wt.BridgeError, 'junction'):
                wt.candidate_digest(str(self.repo), ref=self.base)

    def test_cleanup_inventory_and_unbind_failure_retain_snapshot(self):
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
            (path / 'cache' / '.git').rmdir()
            write.assert_not_called()
            delete.assert_not_called()
            unbind.assert_not_called()
        self.assertEqual(mp.read_bytes(), before)
        self.assertEqual(wt.git(self.repo, 'rev-parse', snap['snapshot_ref']), snap['snapshot_sha'])
        # Unbind failure during phase 2 leaves manifest in removing state and retains worktree and snapshot ref.
        with self.windows_git() as platform, mock.patch.object(pc.PinnedDir, 'unbind_directory_junction',
                                                               side_effect=PermissionError):
            platform.is_reparse_point.side_effect = lambda p: Path(p).name == 'deps'
            platform.inspect_directory_junction.return_value = True
            with self.assertRaisesRegex(wt.BridgeError, 'unbind'):
                wt.cleanup(*args)
        self.assertEqual(wt._read_manifest_file(mp)['state'], 'removing')
        self.assertTrue(path.exists())
        self.assertEqual(wt.git(self.repo, 'rev-parse', snap['snapshot_ref']), snap['snapshot_sha'])

    def test_registration_repo_validates_origin_before_matches_repo(self):
        rec = self.create()
        path = Path(rec['worktree_path'])
        origin = self.root / 'linked-origin'
        origin.mkdir()
        record = dict(rec, repo_path=str(origin), git_common_dir=str(wt.git_common_dir(self.repo)))
        seen_matches = []
        real_matches = wt._matches_repo

        def record_matches(r, candidate_repo):
            seen_matches.append(str(candidate_repo))
            return real_matches(r, candidate_repo)

        with mock.patch.object(wt, 'repository', side_effect=wt.BridgeError('unsafe junction')) as repo_check, \
                mock.patch.object(wt, '_matches_repo', side_effect=record_matches):
            resolved = wt._registration_repo(record, path)
        self.assertEqual(resolved, str(path))
        repo_check.assert_called_once_with(str(origin))
        self.assertEqual(seen_matches, [str(path)])


if __name__ == '__main__':
    unittest.main()
