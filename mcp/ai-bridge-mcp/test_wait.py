"""Local, stdlib-only tests; process liveness probes are always mocked."""
import sys

sys.dont_write_bytecode = True

import ast
import contextlib
import io
import itertools
import json
import os
from pathlib import Path
import select
import signal
import stat
import subprocess
import tempfile
import threading
import time
import unittest
from unittest import mock

import platform_compat as pc
import wait


SCRIPT = Path(__file__).resolve().with_name('wait.py')
REPO = SCRIPT.parents[2]
JID = 'a' * 32
OTHER = 'b' * 32
SECRET = 'PRIVATE-PROMPT-secret-token-/sensitive/worktree'
OUTPUT_KEYS = {'ok', 'timed_out', 'mode', 'completed_job_ids',
               'running_job_ids', 'statuses', 'elapsed_sec'}


def link_directory(link, target):
    if pc.IS_WINDOWS:
        subprocess.run([os.environ['COMSPEC'], '/d', '/c', 'mklink', '/J', link.name,
                        os.path.relpath(target, link.parent)], cwd=link.parent, capture_output=True, check=True)
        if not pc.is_reparse_point(link):
            raise AssertionError('expected junction')
    else:
        link.symlink_to(target, target_is_directory=True)


@contextlib.contextmanager
def windows_snapshot(row):
    """Keep the real bounded PinnedDir reader and substitute Win32 file handles."""
    name = row['job_id'] + '.json'
    raw = json.dumps(row).encode()
    directory = pc.PinnedDir(handle=41)
    info = mock.Mock(size_high=0, size_low=len(raw))
    st = mock.Mock(st_mode=stat.S_IFREG, st_file_attributes=0)
    with mock.patch.object(pc, 'IS_WINDOWS', True), \
            mock.patch.object(pc, 'open_pinned_dir', return_value=directory) as pin, \
            mock.patch.object(directory, 'listdir', return_value=[name]), \
            mock.patch.object(directory, 'lstat', return_value=st), \
            mock.patch.object(directory, '_open_child', return_value=(42, info, name)) as child, \
            mock.patch.object(pc, '_read_windows', return_value=raw) as read, \
            mock.patch.object(pc, 'close_handle') as close, \
            mock.patch.object(pc, 'ensure_private_dir', side_effect=AssertionError), \
            mock.patch.object(pc, 'lock_file', side_effect=AssertionError):
        yield pin
        child.assert_called_once_with(name, pc._READ, False)
        read.assert_called_once_with(42, wait.MAX_RECEIPT_BYTES)
        close.assert_has_calls([mock.call(42), mock.call(41)])
        if close.call_count != 2:
            raise AssertionError('unexpected handle closure')


class WaitTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='ai-bridge-wait-tests-')
        self.addCleanup(self.temp.cleanup)
        self.root = Path(os.path.realpath(self.temp.name))
        self.state = self.root / 'state' / 'v1.11'
        self.receipts = self.state / 'jobs'
        self.receipts.mkdir(parents=True)
        self.addCleanup(mock.patch.stopall)
        mock.patch.object(wait.runner, 'STATE', self.state).start()
        self.worker = mock.patch.object(wait.jobs, 'worker_state', return_value='alive').start()
        self.worker_group = mock.patch.object(
            wait.jobs, 'worker_group_state', return_value='unknown').start()
        self.cli_group = mock.patch.object(
            wait.jobs, 'cli_group_state', return_value='unknown').start()

    def row(self, job_id=JID, status='running', **extra):
        row = dict(job_id=job_id, status=status, worktree_path=SECRET,
                   worker_pid=12345, worker_identity='test-identity', recent_events=[])
        row.update(extra)
        return row

    def receipt(self, job_id=JID, status='running', **extra):
        path = self.receipts / (job_id + '.json')
        path.write_text(json.dumps(self.row(job_id, status, **extra)), encoding='utf-8')
        return path

    def args(self, *extra):
        return wait.parse_args(['--job-id', JID, *extra])

    def invoke(self, argv):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = wait.main(argv)
        return code, out.getvalue(), err.getvalue()

    def status(self, job_id=JID):
        with wait.open_jobs_dir() as directory:
            return wait.read_status(directory, job_id)

    def child_env(self, state=None):
        # Do not pass ambient credentials or unrelated service settings to children.
        essential = {key: os.environ[key] for key in ('SYSTEMROOT', 'WINDIR', 'TEMP', 'TMP')
                     if pc.IS_WINDOWS and key in os.environ}
        if pc.IS_WINDOWS:
            essential['USERPROFILE'] = str(self.root)
        return {**essential, 'PATH': str(Path(sys.executable).parent) + os.pathsep + os.defpath,
                'AI_BRIDGE_STATE_DIR': str(state or self.state.parent), 'LC_ALL': 'C'}

    def child(self, *argv, state=None):
        return subprocess.run([*([sys.executable] if pc.IS_WINDOWS else []), str(SCRIPT), *argv], cwd=str(self.root),
                              env=self.child_env(state), capture_output=True,
                              text=True, timeout=5)


    def test_any_and_all_and_timeout_contract(self):
        self.receipt(status='done')
        self.receipt(OTHER)
        for mode, expected in (('any', 0), ('all', 124)):
            with self.subTest(mode=mode):
                code, out, err = self.invoke(['--job-id', JID, OTHER, '--mode', mode,
                                              '--timeout-sec', '0.07'])
                result = json.loads(out)
                self.assertEqual((code, err), (expected, ''))
                self.assertEqual(set(result), OUTPUT_KEYS)
                self.assertEqual(result['mode'], mode)
                self.assertEqual(result['completed_job_ids'], [JID])
                self.assertEqual(result['running_job_ids'], [OTHER])
                self.assertEqual(result['ok'], mode == 'any')
                self.assertEqual(result['timed_out'], mode == 'all')
                self.assertEqual(out, json.dumps(result, separators=(',', ':'), allow_nan=False) + '\n')


    @staticmethod
    def inventory(root):
        entries = {}
        for parent, directories, files in os.walk(root, followlinks=False):
            directories[:] = [name for name in directories
                              if name not in ('.git', '.aws', '.agents', '.codex')]
            for name in directories + files:
                path = Path(parent) / name
                info = path.lstat()
                entries[str(path.relative_to(root))] = (
                    info.st_mode, info.st_size, info.st_mtime_ns, info.st_ctime_ns)
        return entries

    def test_subprocess_direct_invocation_zero_mutation_and_executable_mode(self):
        self.receipt(status='done', prompt=SECRET)
        worktree = self.root / 'worktree'
        worktree.mkdir()
        (worktree / 'sentinel').write_text('untouched', encoding='utf-8')
        before_repo = self.inventory(REPO)
        before_fixtures = self.inventory(self.root)
        result = self.child('--job-id', JID)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stderr, '')
        self.assertEqual(json.loads(result.stdout)['statuses'], {JID: 'done'})
        self.assertEqual(self.inventory(REPO), before_repo)
        self.assertEqual(self.inventory(self.root), before_fixtures)
        if not pc.IS_WINDOWS:
            self.assertTrue(os.access(SCRIPT, os.X_OK))
            self.assertEqual(stat.S_IMODE(SCRIPT.stat().st_mode) & stat.S_IXUSR, stat.S_IXUSR)
        if (REPO / '.git').exists() and not pc.IS_WINDOWS:
            staged = subprocess.run(
                ['git', 'ls-files', '--stage', '--', 'mcp/ai-bridge-mcp/wait.py'],
                cwd=str(REPO), env=self.child_env(), capture_output=True,
                text=True, timeout=5, check=True)
            entries = staged.stdout.splitlines()
            self.assertEqual(len(entries), 1, staged.stdout)
            metadata, path = entries[0].split('\t', 1)
            self.assertEqual(metadata.split()[0], '100755')
            self.assertEqual(path, 'mcp/ai-bridge-mcp/wait.py')
        self.assertEqual(SCRIPT.read_bytes().splitlines()[0], b'#!/usr/bin/env python3')


    def assert_closed(self, opened):
        self.assertTrue(opened)
        for directory, fd in opened:
            self.assertIsNone(directory.fd)
            self.assertIsNone(directory.handle)
            if fd is not None:
                with self.assertRaises(OSError):
                    os.fstat(fd)


if __name__ == '__main__':
    unittest.main()
