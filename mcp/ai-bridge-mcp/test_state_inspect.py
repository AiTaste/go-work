"""Local, read-only inspection fixtures. No runtime state imports."""
import ctypes as ct
import hashlib
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest import mock

import platform_compat as pc
import state_inspect as si


class Policies(unittest.TestCase):
    @unittest.skipIf(pc.IS_WINDOWS, 'POSIX metadata')
    def test_policies_and_ancestor_failures(self):
        with tempfile.TemporaryDirectory() as temp:
            base = Path(temp).resolve()
            leaf = base / 'leaf'
            leaf.mkdir(mode=0o700)
            private = leaf / 'entry'
            private.write_bytes(b'not JSON')
            private.chmod(0o600)

            def check(path, policy='bridge_private_dir', outcome='ok', **kwargs):
                result = si.inspect_path(path, policy=policy, **kwargs)
                self.assertEqual(result['outcome'], outcome, result)
                return result

            check(leaf)
            with mock.patch.object(pc.PinnedDir, 'read_regular_file', side_effect=AssertionError):
                check(private, 'bridge_private_file')
                check(private, 'tool_state', expected_type='file')
                check(private, 'tool_state', 'wrong_type')
            os.link(private, leaf / 'alias')
            check(private, 'bridge_private_file', 'unsafe_permissions')
            check(private / 'child', outcome='wrong_type')
            link = base / 'link'
            link.symlink_to(leaf)
            check(link / 'absent', outcome='unsafe_component')
            check(leaf / '..' / 'other', outcome='unsafe_component')
            check(leaf / 'absent/child', outcome='missing')
            leaf.chmod(0o755)
            check(leaf, 'ordinary_repo')
            check(leaf, 'state_base_parent')
            self.assertEqual(check(leaf, 'private_scratch_root')['warnings'], ['broad_read_acl'])
            check(leaf, outcome='unsafe_permissions')
            leaf.chmod(0o500)
            check(leaf, 'state_base_parent', 'unsafe_permissions')
            check(leaf / 'absent', outcome='unsafe_permissions')
            with mock.patch.object(os, 'getuid', return_value=os.getuid() + 1):
                check(leaf, outcome='owner_mismatch')
            for exc, outcome in ((PermissionError, 'access_denied'), (OSError, 'unknown')):
                with mock.patch.object(os, 'open', side_effect=exc):
                    check(leaf, outcome=outcome)

    @unittest.skipIf(pc.IS_WINDOWS, 'POSIX metadata')
    def test_missing_private_leaf_checks_all_ancestors(self):
        with tempfile.TemporaryDirectory() as temp:
            ancestor = Path(temp).resolve()
            parent = ancestor / 'parent'
            parent.mkdir(mode=0o700)
            leaf = parent / 'missing'
            ancestor.chmod(0o775)
            for policy in ('state_base_parent', 'bridge_private_dir', 'bridge_private_file',
                           'private_scratch_root'):
                with self.subTest(policy=policy):
                    row = si.inspect_path(leaf, policy=policy)
                    self.assertEqual(row['outcome'], 'unsafe_permissions')
                    self.assertEqual(row['failed_component'], str(ancestor))
                    self.assertEqual((row['mode'], row['actual_owner']), ('0o775', f'uid:{os.getuid()}'))
            ancestor.chmod(0o1777)
            parent.chmod(0o755)
            self.assertEqual(si.inspect_path(leaf, policy='bridge_private_dir')['outcome'], 'missing')

    @unittest.skipIf(pc.IS_WINDOWS, 'POSIX metadata')
    def test_collect_all_fixed_and_extra_paths(self):
        with tempfile.TemporaryDirectory() as temp:
            state = Path(temp).resolve() / 'v2'
            state.mkdir(mode=0o700)
            (state / 'jobs').touch()
            (state / 'logs').symlink_to(state)
            (state / 'extra').mkdir(mode=0o700)
            rows = si.inspect_state_tree(state, include_by_repo=True, extra_dirs=['extra'],
                                         relevant_files=[state / 'approvals' / ('a' * 64 + '.json')])
            self.assertEqual(len(rows), 12)
            self.assertEqual(rows[-1]['policy'], 'bridge_private_file')
            results = {r['path']: r['outcome'] for r in rows}
            self.assertEqual(results[str(state / 'jobs/by-repo')], 'wrong_type')
            self.assertEqual(results[str(state / 'extra')], 'ok')
            self.assertEqual(results[str(state / 'logs')], 'unsafe_component')
            self.assertFalse((state / 'runtime').exists())

    def test_scratch_acl_checks_all_grants(self):
        acl = (ct.c_uint16 * 4)(0, 0, 2, 0)
        owner, authenticated_users = (ct.c_uint32 * 4)(), (ct.c_uint32 * 4)()
        entries = [ct.addressof(owner), ct.addressof(authenticated_users)]
        owner[1] = 0x1f01ff

        def get_ace(_, index, ptr):
            ptr._obj.value = entries[index]
            return 1

        def security_info(handle, kind, request, owner_ptr, group, acl_ptr, sacl, sd):
            owner_ptr._obj.value = entries[0] + 8
            acl_ptr._obj.value = ct.addressof(acl)
            return 0

        with mock.patch.object(pc, 'IS_WINDOWS', True), mock.patch.object(pc, '_kernel'), \
                mock.patch.object(pc, '_security') as security, mock.patch.object(pc, '_create_file'), \
                mock.patch.object(pc, '_file_info', return_value=pc._FileInfo(attributes=pc._DIRECTORY)), \
                mock.patch.object(pc, '_sid_text', return_value='S-1-5-21-42'), \
                mock.patch.object(pc, 'current_user_id', return_value='S-1-5-21-42'):
            security.GetSecurityInfo.side_effect = security_info
            security.GetAce.side_effect = get_ace
            security.EqualSid.side_effect = lambda a, b: a == b
            security.IsWellKnownSid.return_value = False
            for flags in (0, 8):
                with self.subTest(flags=flags):
                    authenticated_users[0] = flags << 8
                    authenticated_users[1] = 0x1301bf  # Modify
                    row = si.inspect_path(r'D:\scratch', policy='private_scratch_root')
                    self.assertEqual(row['outcome'], 'unsafe_permissions')
                    authenticated_users[1] = 0x120089
                    row = si.inspect_path(r'D:\scratch', policy='private_scratch_root')
                    self.assertEqual(row['outcome'], 'ok')
                    self.assertEqual(row['warnings'], ['broad_read_acl'])

    def test_windows_rejects_unc_and_parent_segments_before_open(self):
        with mock.patch.object(pc, 'IS_WINDOWS', True), mock.patch.object(pc, '_create_file') as create:
            for path in (r'/\server\share', r'\/server/share', r'\\server\share', '//server/share',
                         r'\\?\UNC\server\share', '//?/UNC/server/share', r'D:\root/..\leaf', r'D:/root\../leaf'):
                with self.subTest(path=path):
                    with self.assertRaises(ValueError):
                        pc._windows_path(path)
                    self.assertEqual(si.inspect_path(path, policy='ordinary_repo')['outcome'], 'unsafe_component')
            create.assert_not_called()

    def test_windows_effective_access_and_metadata_only_tools(self):
        path = r'D:\workspace\demo-repo'
        sid = 'S-1-5-21-42'
        calls = []

        def create(name, access, **options):
            calls.append((str(name), access, options))
            return str(name)

        def info(handle, *args, **kwargs):
            value = pc._FileInfo()
            value.attributes = pc._DIRECTORY if handle != path or directory else 0
            value.links = 1
            return value

        def security_info(handle, kind, request, owner, *args):
            owner._obj.value = 8
            return 0

        with mock.patch.object(pc, 'IS_WINDOWS', True), mock.patch.object(pc, '_kernel'), \
                mock.patch.object(pc, '_security') as security, mock.patch.object(pc, '_create_file', create), \
                mock.patch.object(pc, '_file_info', info), mock.patch.object(pc, '_verify_handle') as verify, \
                mock.patch.object(pc, '_sid_text', return_value=sid), \
                mock.patch.object(pc, 'current_user_id', return_value=sid), \
                mock.patch.object(pc, '_read_windows', side_effect=AssertionError):
            security.GetSecurityInfo.side_effect = security_info
            for policy in ('state_base_parent', 'bridge_private_dir', 'bridge_private_file'):
                directory = policy != 'bridge_private_file'
                self.assertEqual(si.inspect_path(path, policy=policy)['outcome'], 'ok')
                verify.assert_called_with(path, directory, state_base=True)
                access = (7 if directory else pc._READ | pc._WRITE) | pc._ATTR | pc._READ_CONTROL
                self.assertEqual(calls[-1], (path, access, dict(share=pc._SHARE_ALL,
                                 disposition=pc._OPEN_EXISTING, flags=pc._BACKUP | pc._NOFOLLOW)))
            calls.clear()
            self.assertEqual(si.inspect_path(path, policy='tool_state', expected_type='file')['outcome'], 'ok')
            self.assertTrue(all(not access & (pc._READ | pc._WRITE) for _, access, _ in calls))
            directory = True
            security.reset_mock()
            self.assertEqual(si.inspect_path(path, policy='ordinary_repo')['outcome'], 'ok')
            security.GetSecurityInfo.assert_not_called()

    def test_execution_scope_validates_before_comparison(self):
        a, b = 'a' * 64, 'b' * 64
        linux = dict(platform='linux', machine_scope=a, pid_ns=a, boot_scope=a)
        windows = dict(platform='windows', machine_scope=a, win_session_id=0)
        mac = dict(platform='darwin', machine_scope=a, boot_scope=a)
        for recorded, current, verdict in (
                (linux, linux, 'match'), (linux, dict(linux, pid_ns=b, boot_scope=b), 'mismatch'),
                (linux, dict(linux, boot_scope=b), 'rebooted'), (mac, dict(mac, boot_scope=b), 'rebooted'),
                (windows, dict(windows, win_session_id=1), 'mismatch'), (windows, windows, 'match'),
                (windows, dict(windows, win_session_id=False), 'unknown'), (mac, windows, 'mismatch'),
                (linux, dict(linux, boot_scope='broken'), 'unknown'), (None, linux, 'unknown')):
            self.assertEqual(si.execution_scope_matches(recorded, current), verdict)
        with mock.patch.object(si.sys, 'platform', 'linux'), mock.patch.object(pc, 'IS_WINDOWS', False), \
                mock.patch.object(Path, 'read_text', side_effect=[OSError(), 'machine\n', 'boot\n']), \
                mock.patch.object(os, 'readlink', return_value='ns'):
            scope = si.local_execution_scope()
            self.assertEqual(scope['machine_scope'], hashlib.sha256(b'machine').hexdigest())
            self.assertEqual(si.execution_scope_matches(scope, scope), 'match')
        with mock.patch.object(si.sys, 'platform', 'darwin'), mock.patch.object(pc, 'IS_WINDOWS', False), \
                mock.patch.object(subprocess, 'run', side_effect=OSError):
            self.assertIsNone(si.local_execution_scope())

    def test_git_deadline_never_rounds_up(self):
        with mock.patch.object(si.time, 'monotonic', return_value=1), \
                mock.patch.object(subprocess, 'run') as run, \
                mock.patch.object(pc, 'find_executable', return_value='git.exe'):
            report = si.inspect_repo_and_locks('unused', 'unused', deadline=1)
            run.assert_not_called()
            self.assertEqual((report['coverage'], report['truncated']), ('partial', True))
            run.return_value = subprocess.CompletedProcess([], 0, b'ok', b'')
            si._git('.', 1.01, 'version')
            self.assertLess(run.call_args.kwargs['timeout'], 0.011)


class Checkout(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name).resolve()
        self.repo = self.base / 'main'
        self.repo.mkdir(mode=0o700)
        self.state = self.base / 'state/v2'
        for args in (('init', '-q', '-b', 'main'), ('-c', 'user.name=Fixture', '-c',
                     'user.email=fixture@example.invalid', 'commit', '--allow-empty', '-qm', 'base')):
            si._git(self.repo, None, *args)

    def test_linked_exact_branch_and_external_owner(self):
        linked = self.base / 'linked'
        branch = 'refs/heads/feature'
        si._git(self.repo, None, 'worktree', 'add', '-q', '-b', branch, str(linked))
        result = si.inspect_repo_and_locks(linked, self.state)
        self.assertEqual(result['lock_state'], 'none', result)
        self.assertEqual((result['main_root'], result['branch'], result['linked']), (str(self.repo), branch, True))
        name = 'landing-' + hashlib.sha256(branch.encode()).hexdigest() + '.lock'
        pc.acquire_landing_lock(self.repo, name, b'abc\n', '.tmp')
        self.assertEqual(si.inspect_repo_and_locks(linked, self.state)['lock_state'], 'external_valid')
        (self.repo / 'local/locks' / name / 'owner').write_bytes(b'abc\ndef\n')
        self.assertEqual(si.inspect_repo_and_locks(linked, self.state)['lock_state'], 'malformed')

    def test_legacy_git_uses_newline_worktree_inventory(self):
        run = subprocess.run
        listings = []

        def legacy_git(args, **kwargs):
            if args[-1] == 'version':
                return subprocess.CompletedProcess(args, 0, b'git version 2.35.4\n', b'')
            if 'worktree' in args:
                listings.append(args[args.index('worktree'):])
            return run(args, **kwargs)

        with mock.patch.object(subprocess, 'run', side_effect=legacy_git):
            report = si.inspect_repo_and_locks(self.repo, self.state)
        self.assertEqual(listings, [['worktree', 'list', '--porcelain']])
        self.assertEqual(report['lock_state'], 'none', report)

    def test_managed_claim_and_tamper_precedence(self):
        jid, owner = '1' * 32, '2' * 64
        name = 'landing-' + hashlib.sha256(b'main').hexdigest() + '.lock'
        raw = f'managed_by=ai-bridge-mcp\njob_id={jid}\nowner_token={owner}\n'.encode()
        identity = pc.acquire_landing_lock(self.repo, name, raw, '.tmp')

        def check(expected):
            report = si.inspect_repo_and_locks(self.repo, self.state)
            self.assertNotIn(owner, json.dumps(report))
            self.assertEqual(report['lock_state'], expected, report)
            return report

        for error, expected, coverage in ((FileNotFoundError(), 'none', 'complete'),
                                          (OSError('busy'), 'unknown', 'partial'),
                                          (PermissionError('landing lock replaced'), 'tampered', 'complete')):
            with self.subTest(error=error), mock.patch.object(pc, 'verify_landing_lock', side_effect=error):
                self.assertEqual(check(expected)['coverage'], coverage)
        report = check('uncorrelated_bridge_claim')
        self.assertEqual(report['coverage'], 'partial')
        jobs = pc.ensure_private_dir(self.state / 'jobs')
        scope = dict(platform='darwin', machine_scope='3' * 64, boot_scope='4' * 64)
        row = dict(job_id=jid, branch_name='main', git_common_dir=report['git_common_dir'],
                   landing_lock_managed=True, landing_lock_token=owner, landing_lock_identity=identity,
                   landing_lock_state='held', status='running', mode='verify', engine='codex',
                   worker_pid=os.getpid(), worker_identity='fixture', execution_scope=scope)
        path = jobs / (jid + '.json')

        def write(**patch):
            pc.atomic_write_bytes(path, json.dumps(dict(row, **patch)).encode())

        import runner
        self.assertEqual(si._HOST_ENGINES, runner.FULL_ACCESS_ENGINES)
        for bad_engine in ('other', 'deepseek'):
            with self.subTest(bad_engine=bad_engine):
                write(engine=bad_engine)
                check('uncorrelated_bridge_claim')
        with mock.patch.object(si, 'local_execution_scope', return_value=scope) as current:
            for host_engine in runner.FULL_ACCESS_ENGINES:
                with self.subTest(host_engine=host_engine):
                    write(engine=host_engine, launch_pending=True)
                    check('unknown')
            write(unsettled_reason='spawning_handoff_interrupted')
            check('unknown')
            if not pc.IS_WINDOWS:
                birth = '501 123 Fri May 1 00:00:00 2026'
                run = subprocess.run

                def process_probe(args, **kwargs):
                    if args[0] == '/bin/ps':
                        return subprocess.CompletedProcess(args, 0, 'S ' + birth)
                    return run(args, **kwargs)

                with mock.patch.object(subprocess, 'run', side_effect=process_probe):
                    for host_engine in runner.FULL_ACCESS_ENGINES:
                        with self.subTest(live_engine=host_engine):
                            write(engine=host_engine, worker_identity=birth)
                            check('live')
            current.return_value = dict(scope, boot_scope='5' * 64)
            write(landing_lock_identity=[0, 0])
            check('tampered')
            for host_engine in runner.FULL_ACCESS_ENGINES:
                with self.subTest(reap_engine=host_engine):
                    write(engine=host_engine, landing_lock_state='release_pending',
                          landing_lock_release_pending=True, status='failed')
                    check('dead_reapable')
            write()
            check('dead_reapable')
            pc.atomic_write_bytes(path.with_suffix('.result.json'), b'{"landing_lock_tampered":true}')
            check('tampered')


if __name__ == '__main__':
    unittest.main()
