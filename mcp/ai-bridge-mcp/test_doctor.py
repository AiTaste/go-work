"""Read-only state and environment diagnostics on isolated fixtures."""
import sys

sys.dont_write_bytecode = True

import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest import mock

import doctor
import platform_compat as pc
import worktree


SCRIPT = Path(doctor.__file__).resolve()
PRIVATE = 'sensitive-answer-do-not-display'


class LinuxSandboxTests(unittest.TestCase):
    def test_user_namespace_settings(self):
        for clone, apparmor, expected in (
                (b'0\n', b'1\n', 'warning'), (b'1', b'0', 'ok'),
                (PRIVATE.encode(), b'\xff', 'unknown')):
            with self.subTest(expected=expected), mock.patch.object(sys, 'platform', 'linux'), \
                    mock.patch.object(Path, 'open', autospec=True) as opened:
                read = opened.return_value.__enter__.return_value.read
                read.side_effect = [clone, apparmor]
                self.assertEqual(doctor._linux_sandbox(doctor._Scan()), dict(
                    platform='linux', unprivileged_userns_clone=expected,
                    apparmor_restrict_unprivileged_userns=expected))
                self.assertEqual([call.args[0] for call in opened.call_args_list], [
                    Path('/proc/sys/kernel/unprivileged_userns_clone'),
                    Path('/proc/sys/kernel/apparmor_restrict_unprivileged_userns')])
                self.assertEqual(read.call_args_list, [mock.call(64), mock.call(64)])

    def test_unavailable_settings_are_redacted(self):
        with mock.patch.object(sys, 'platform', 'linux'), \
                mock.patch.object(Path, 'open', side_effect=[FileNotFoundError(PRIVATE), PermissionError(PRIVATE)]):
            self.assertEqual(doctor._linux_sandbox(doctor._Scan()), dict(
                platform='linux', unprivileged_userns_clone='not_present',
                apparmor_restrict_unprivileged_userns='unknown'))

    def test_skip_without_reads(self):
        with mock.patch.object(Path, 'open', side_effect=AssertionError):
            for platform in ('darwin', 'win32'):
                with mock.patch.object(sys, 'platform', platform):
                    self.assertIsNone(doctor._linux_sandbox(doctor._Scan()))
            with mock.patch.object(sys, 'platform', 'linux'):
                scan = doctor._Scan()
                scan.deadline = 0
                self.assertIsNone(doctor._linux_sandbox(scan))
                self.assertTrue(scan.partial)


class DoctorTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix='doctor-')
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name).resolve()
        self.state = self.base / 'state' / 'v2'
        self.repo = self.base / 'repo'
        self.repo.mkdir()
        self.git('init', '-q')
        self.git('-c', 'user.name=Fixture', '-c', 'user.email=fixture@example.invalid',
                 'commit', '--allow-empty', '-qm', 'base')
        self.env = dict(worktree.safe_git_env(), AI_BRIDGE_STATE_DIR=str(self.state.parent),
                        PYTHONDONTWRITEBYTECODE='1')

    def git(self, *args):
        return worktree.git(self.repo, *args)

    def cli(self, *args, code=0):
        proc = subprocess.run([sys.executable, str(SCRIPT), *args], env=self.env,
                              capture_output=True, text=True, timeout=60)
        self.assertEqual(proc.returncode, code, (proc.stdout, proc.stderr))
        for hidden in (PRIVATE, str(self.base)):
            self.assertNotIn(hidden, proc.stdout + proc.stderr)
        return json.loads(proc.stdout) if proc.stdout else {}

    def environment(self, *args):
        probe = subprocess.run([sys.executable, '-c',
                                "import doctor,sys; status=doctor.main(sys.argv[1:]); "
                                "assert not set(('runner','worktree','jobs')).intersection(sys.modules); "
                                "sys.exit(status)", '--check-env', *args],
                               cwd=SCRIPT.parent, env=self.env, capture_output=True, text=True, timeout=10)
        self.assertEqual(probe.returncode, 0, probe.stderr)
        self.assertNotIn(PRIVATE, probe.stdout + probe.stderr)
        return json.loads(probe.stdout)

    @unittest.skipIf(pc.IS_WINDOWS, 'POSIX permissions')
    def test_unsafe_bootstrap_and_redaction(self):
        self.state.parent.mkdir()
        for mode in (0o775, 0o500, 0):
            self.state.parent.chmod(mode)
            with self.subTest(mode=mode):
                report = self.environment()
                self.assertEqual(report['state_tree'][0]['outcome'], 'unsafe_permissions')
                self.assertTrue(report['remediation']['targets'])
                self.assertEqual(self.cli(code=1), dict(ok=False, error='state_directory_unsafe',
                                                       hint='Run doctor.py --check-env'))
                self.assertEqual(self.state.parent.stat().st_mode & 0o777, mode)
        self.state.parent.chmod(0o700)
        self.assertFalse(self.state.exists())

    def test_check_env_arguments(self):
        for args in (('--check-env', '--user-authorized'), ('--scratch-root', 'x'),
                     ('--worktree-root', 'x'), ('--check-env', '--recover', 'x'),
                     ('--check-env', '--apply', 'x')):
            self.cli(*args, code=2)

    def test_wait_cli_discovery_is_informational(self):
        command = 'ai-bridge-wait.cmd' if pc.IS_WINDOWS else 'ai-bridge-wait'
        shim = self.base / command
        shim.write_text('@echo ' + PRIVATE if pc.IS_WINDOWS else '#!/bin/sh\necho ' + PRIVATE)
        shim.chmod(0o700)
        self.env['PATH'] = str(self.base)
        report = self.environment()
        self.assertEqual(report['wait_cli'], dict(command=command, found=True, path=str(shim)))

        self.env['AI_BRIDGE_PATH'] = str(self.repo)
        report = self.environment()
        self.assertTrue(report['ok'])
        self.assertFalse(report['wait_cli']['found'])
        self.assertIsNone(report['wait_cli']['path'])
        self.assertTrue(report['wait_cli']['hint'])
        self.assertFalse(self.state.exists())

    def test_bridge_path_is_redacted_and_advisory(self):
        self.env['PATH'] = str(self.repo)
        self.env['AI_BRIDGE_PATH'] = os.pathsep.join((str(self.base / PRIVATE), '', PRIVATE))
        report = self.environment()
        path = report['bridge_path']
        self.assertEqual(path['source'], 'AI_BRIDGE_PATH')
        self.assertEqual((path['valid_dir_count'], path['invalid_entry_count']), (1, 1))
        self.assertFalse(path['would_fail'])
        self.assertNotIn(str(self.base), str(path))
        if sys.platform.startswith('linux'):
            self.assertEqual(report['sandbox']['platform'], 'linux')
        else:
            self.assertIsNone(report['sandbox'])

        self.env['AI_BRIDGE_PATH'] = PRIVATE
        invalid = self.environment()
        self.assertTrue(invalid['bridge_path']['would_fail'])
        self.assertTrue(invalid['ok'])
        self.assertEqual(invalid['remediation'], report['remediation'])
        self.env['AI_BRIDGE_PATH'] = ''
        self.assertEqual(self.environment()['bridge_path']['source'], 'PATH')

    def test_wait_cli_filters_relative_and_unc_entries(self):
        with mock.patch.dict(os.environ, AI_BRIDGE_PATH=os.pathsep.join(
                ('.', '', 'bin', '//server/share/bin', r'\\server\share\bin', '/usr/../bin'))), \
                mock.patch.object(pc, 'default_system_path', return_value=str(self.base)), \
                mock.patch.object(pc, 'find_executable', return_value=None) as find:
            doctor._wait_cli()
            self.assertEqual({call.args[1] for call in find.call_args_list}, {str(self.base)})
        with mock.patch.object(pc, 'IS_WINDOWS', True), \
                mock.patch.object(os, 'pathsep', ';'), \
                mock.patch.dict(os.environ, AI_BRIDGE_PATH=';'.join(
                    (r'\\server\share\bin', '//server/share/bin', r'C:\ok\..\bad', r'C:\valid\bin'))), \
                mock.patch.object(pc, 'find_executable', return_value=None) as find:
            doctor._wait_cli()
            self.assertEqual({call.args[1] for call in find.call_args_list}, {r'C:\valid\bin'})
        with mock.patch.object(pc, 'IS_WINDOWS', True), \
                mock.patch.object(os, 'pathsep', ';'), \
                mock.patch.dict(os.environ, AI_BRIDGE_PATH=r'\\server\share\bin'), \
                mock.patch.object(pc, 'default_system_path', return_value=r'\\fileserver\share\npm;C:\Windows\System32'), \
                mock.patch.object(pc, 'find_executable', return_value=None) as find:
            doctor._wait_cli()
            self.assertEqual({call.args[1] for call in find.call_args_list}, {r'C:\Windows\System32'})

    def test_profile_and_bounded_read_only_scratch(self):
        local = self.repo / 'local'
        local.mkdir(mode=0o700)
        scratch = pc.ensure_private_dir(self.base / 'scratch')
        work = pc.ensure_private_dir(self.base / 'work')
        (scratch / 'diag-demo').mkdir()
        (scratch / 'sample-gocache').mkdir()
        (scratch / 'runs').mkdir()
        (scratch / 'runs' / 'data').write_bytes(PRIVATE.encode())
        profile = local / 'go-work.json'
        pc.atomic_write_bytes(profile, json.dumps(dict(host_profile=dict(
            cache_and_temp_root=str(scratch), worktree_root=str(work)))).encode())
        report = self.environment('--repo', str(self.repo))
        domain = report['worktree_and_scratch']
        self.assertEqual(domain['suspected_flat_residue'], ['diag-demo', 'sample-gocache'])
        self.assertEqual(domain['runs_inventory']['file_count'], 1)
        self.assertEqual(domain['runs_inventory']['bytes'], len(PRIVATE))
        self.assertEqual(domain['worktree_root']['path'], str(work))
        self.assertFalse(self.state.exists())
        self.assertFalse((local / 'locks').exists())
        pc.atomic_write_bytes(profile, b'{"host_profile":{}, "host_profile":{}}')
        report = self.environment('--repo', str(self.repo))
        self.assertIn('config_error', report['worktree_and_scratch'])
        self.assertEqual(report['coverage'], 'partial')
        with mock.patch.object(doctor, 'MAX_PER_DIR', 1), mock.patch.dict(os.environ, self.env):
            report = doctor.check_env(scratch_root=str(scratch))
        self.assertTrue(report['truncated'])
        self.assertEqual(report['coverage'], 'partial')

    def test_windows_profile_and_override_roots_are_local(self):
        with mock.patch.object(pc, 'IS_WINDOWS', True), mock.patch.object(pc, '_create_file', side_effect=AssertionError):
            for path in (r'/\server\share', r'\/server/share', r'D:\work/..\scratch'):
                with self.subTest(path=path):
                    domain = doctor._roots(None, path, path, doctor._Scan())
                    for key in ('worktree_root', 'scratch_root'):
                        self.assertEqual(domain[key]['outcome'], 'unsafe_component')
                    scan = doctor._Scan()
                    config = doctor.encode(dict(host_profile=dict(cache_and_temp_root=path)))
                    with mock.patch.object(scan, 'check', return_value=dict(outcome='ok')), \
                            mock.patch.object(pc, 'open_pinned_dir'), \
                            mock.patch.object(doctor.si, 'read_pinned_file', return_value=config):
                        self.assertEqual(doctor._profile(self.repo, scan, domain), {})
                        self.assertIn('config_error', domain)

    def test_oversized_siblings_share_inventory_budget(self):
        scratch = pc.ensure_private_dir(self.base / 'scratch')
        for name in ('one', 'two', 'three'):
            folder = scratch / 'runs' / name
            folder.mkdir(parents=True)
            for index in range(4):
                (folder / str(index)).touch()
        scan = doctor._Scan()
        with mock.patch.dict(os.environ, self.env, clear=True), \
                mock.patch.object(doctor.si, 'inspect_state_tree', return_value=[]), \
                mock.patch.object(doctor, '_Scan', return_value=scan), \
                mock.patch.object(doctor, 'MAX_ENTRIES', 10), mock.patch.object(doctor, 'MAX_PER_DIR', 3), \
                mock.patch.object(pc.PinnedDir, 'listdir', autospec=True, side_effect=pc.PinnedDir.listdir) as ls:
            report = doctor.check_env(scratch_root=str(scratch))
            self.assertEqual([call.kwargs['max_entries'] for call in ls.call_args_list], [3, 3, 3, 2])
            self.assertEqual(scan.entries, doctor.MAX_ENTRIES)
            self.assertFalse(scan.available(reserved=True))
        self.assertTrue(report['truncated'])
        self.assertEqual(report['coverage'], 'partial')

    def test_deadline_and_windows_tool_inventory(self):
        with mock.patch.object(doctor.time, 'monotonic', side_effect=[1] + [4] * 10), \
                mock.patch.object(pc, 'windows_process_context', side_effect=AssertionError), \
                mock.patch.object(pc, 'find_executable', side_effect=AssertionError):
            report = doctor.check_env(repo=str(self.repo))
            self.assertTrue(report['truncated'])
            self.assertEqual(report['coverage'], 'partial')
            self.assertIsNone(report['wait_cli'])
            self.assertIsNone(report['bridge_path'])
            self.assertIsNone(report['sandbox'])
        env = dict(GOPATH=os.pathsep.join(('first', 'second')), GOMODCACHE='modules')
        with mock.patch.dict(os.environ, env):
            paths = {path.name: kind for path, kind in doctor._tool_paths()}
        self.assertEqual(paths['.gitconfig'], 'file')
        for name in ('first', 'second', 'modules', 'go-work', 'antigravity-cli', 'mcp', 'media_cas'):
            self.assertEqual(paths[name], 'dir')


    def test_state_summary_is_read_only_and_isolated(self):
        old = pc.ensure_private_dir(self.state.parent / 'v1.11')
        (old / 'jobs').write_text(PRIVATE)
        summary = self.cli()
        self.assertEqual(summary['version'], 'v2')
        self.assertNotIn('bridge_path', summary)
        self.assertNotIn('sandbox', summary)
        self.assertFalse(summary['present'])
        self.assertFalse(self.state.exists())
        jobs = pc.ensure_private_dir(self.state / 'jobs')
        receipt = jobs / 'sample.json'
        receipt.write_text(PRIVATE)
        summary = self.cli()
        self.assertTrue(summary['present'])
        self.assertEqual(summary['directories']['jobs'], 'ok')
        self.assertEqual(summary['directories']['approvals'], 'missing')
        self.assertEqual(list(self.state.iterdir()), [jobs])
        self.assertEqual(receipt.read_text(), PRIVATE)
        self.assertEqual((old / 'jobs').read_text(), PRIVATE)
        for option in ('--apply', '--recover', '--user-authorized'):
            self.cli(option, code=2)


if __name__ == '__main__':
    unittest.main()
