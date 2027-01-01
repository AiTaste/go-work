"""Detached read fixtures. No real engine, host process probes, or user state."""
import contextlib
import json
import os
from pathlib import Path
import subprocess
import tempfile
import threading
import time
import unittest
from unittest import mock

import jobs
import platform_compat as pc
import runner
import server
import worktree


class ReadJobs(unittest.TestCase):
    def setUp(self):
        stack = contextlib.ExitStack()
        self.addCleanup(stack.close)
        self.root = Path(stack.enter_context(tempfile.TemporaryDirectory())).resolve()
        self.cwd = self.root / 'plain'
        self.cwd.mkdir()
        state = self.root / 'state'
        env = {key: os.environ[key] for key in ('PATH', 'SYSTEMROOT', 'WINDIR', 'TEMP', 'TMP', 'TMPDIR',
                                                'COMSPEC', 'PATHEXT') if key in os.environ}
        env.update(HOME=str(self.root), USERPROFILE=str(self.root))
        env.update(AI_BRIDGE_STATE_DIR=str(state), AI_BRIDGE_DEPTH='0')
        stack.enter_context(mock.patch.dict(os.environ, env, clear=True))
        for module in (runner, worktree):
            stack.enter_context(mock.patch.object(module, 'STATE', state))
        self.real_launch = jobs._launch_worker
        self.launch = stack.enter_context(mock.patch.object(jobs, '_launch_worker', side_effect=self.capture))
        self.worker_state = stack.enter_context(mock.patch.object(jobs, 'worker_state', return_value='alive'))
        self.cli = stack.enter_context(mock.patch.object(jobs, 'cli_group_state', return_value='dead'))
        stack.enter_context(mock.patch.object(jobs, 'worker_group_state', return_value='dead'))
        stack.enter_context(mock.patch.object(jobs, 'pid_alive', return_value=True))
        self.run = stack.enter_context(mock.patch.object(runner, 'run_engine'))
        self.real_digest = worktree.candidate_digest
        self.digest = stack.enter_context(mock.patch.object(worktree, 'candidate_digest', return_value={
            'candidate_digest': 'sha256:' + '1' * 64, 'content_digest': 'sha256:' + '2' * 64}))
        self.payloads = {}

    def capture(self, jid, data, payload, engine):
        jobs.atomic(jobs.job_path(jid), dict(data, worker_pid=12345, worker_identity='fixture'))
        jobs.record_recent(jid)
        self.payloads[jid] = payload

    def ask(self, **fields):
        args = dict(cwd=str(self.cwd), prompt='private-question')
        args.update(fields)
        return jobs.start_ask('codex', args, 'read only')

    def finish(self, jid):
        jobs.worker(jid, self.payloads[jid], threading.Event())
        return jobs.view(jobs.load(jid))

    def workspace(self, path):
        with mock.patch.object(worktree, 'repository', return_value=str(path)), \
                mock.patch.object(jobs, '_exact_bare_branch', return_value='main'), \
                mock.patch.object(jobs, '_landing_lock_status', return_value=(False, False)):
            return jobs.workspace_status(dict(repo_path=str(path)))

    def test_root_ask_concurrent_with_nested_running_worker_blocked_by_unsettled(self):
        repo = str(self.cwd)
        worktree.git(repo, 'init')
        worktree.git(repo, 'config', 'user.name', 'Fixture')
        worktree.git(repo, 'config', 'user.email', 'fixture@localhost')
        (self.cwd / '.gitignore').write_text('local/\n')
        worktree.git(repo, 'add', '.gitignore')
        tree = worktree.git(repo, 'write-tree')
        worktree.git(repo, 'update-ref', 'HEAD', worktree.git(repo, 'commit-tree', tree, '-m', 'base'))
        task = jobs.start('codex', dict(repo_path=repo, prompt='write'), '')
        path = Path(task['worktree_path'])
        self.assertEqual(path.parent, self.cwd / 'local' / 'worktrees.noindex')
        worktree.begin_run(path)
        self.run.return_value = dict(ok=True, answer='read')
        self.assertEqual(self.finish(self.ask()['job_id'])['answer'], 'read')
        jid = task['job_id']
        with self.assertRaisesRegex(runner.BridgeError, jid):
            self.ask(cwd=str(path.parent))
        jobs.update(jid, status='unsettled')
        with self.assertRaisesRegex(runner.BridgeError, jid):
            self.ask()
        worktree.end_run(path)
        jobs.update(jid, status='done')
        jobs.atomic(jobs.job_path(jid).with_suffix('.result.json'), dict(ok=True, terminal_status='done'))
        for mode in ('land', 'verify'):
            host = 'c' * 32
            self.capture(host, dict(job_id=host, mode=mode, repo_path=repo, worktree_path=repo,
                                    status='running', recent_events=[]), {}, 'codex')
            with self.subTest(mode=mode), self.assertRaisesRegex(runner.BridgeError, host):
                self.ask()

    def test_pending_host_recovery_blocks_read_without_release(self):
        host = 'd' * 32
        self.capture(host, dict(job_id=host, mode='verify', repo_path=str(self.cwd),
                                worktree_path=str(self.cwd), status='failed', recent_events=[],
                                landing_lock_release_pending=True), {}, 'codex')
        with mock.patch.object(pc, 'release_landing_lock') as release:
            self.assertEqual(jobs.running_count(), 0)
            with self.assertRaisesRegex(runner.BridgeError, host):
                self.ask()
            self.assertEqual(self.workspace(self.cwd)['state'], 'busy')
            release.assert_not_called()

    def test_read_limits_precede_launch(self):
        with mock.patch.dict(os.environ, AI_BRIDGE_MAX_DIAG_BYTES='0'):
            with self.assertRaisesRegex(runner.BridgeError, 'AI_BRIDGE_MAX_DIAG_BYTES'):
                self.ask()
        self.launch.assert_not_called()

    def test_standalone_verdict_and_final_truncation(self):
        for text, verdict in (('GATE: GO', 'GO'), ('## **GATE: NO-GO**', 'NO-GO'),
                              ('**GATE: GO**', 'GO'), ('GATE: _GO_.', 'GO'),
                              ('   ### GATE: GO', 'GO'), ('\tGATE: GO', 'unknown'),
                              ('P1 remains unresolved. Expected output after remediation:\n\n    GATE: GO', 'unknown'),
                              ('GATE: **NO-GO**', 'NO-GO'), ('**GATE**: NO-GO', 'NO-GO'),
                              ('**GATE:** `NO-GO`.', 'NO-GO'), ('**GATE**: `NO-GO`', 'unknown'),
                              ('GATE: GO\n\nCorrection...\n\nGATE: **NO-GO**', 'unknown'),
                              ('GATE: GO\n**GATE**: `NO-GO`', 'unknown'),
                              ('Earlier GATE: **NO-GO**.\nGATE: GO', 'unknown'),
                              ('GATE: GO\nor GATE: NO-GO', 'unknown'), ('GATE: GO\nor NO-GO', 'unknown'),
                              ('GATE: GO\nCorrection pending', 'unknown'),
                              ('```\nGATE: **NO-GO**\n```\nGATE: GO', 'GO'),
                              ('> GATE: NO-GO\n`GATE: GO`', 'GO'),
                              ('GATE: GO\nGATE: NO-GO', 'unknown'), ('No verdict', 'unknown'),
                              ('> GATE: GO', 'unknown'), ('Example GATE: GO', 'unknown'),
                              ('~~~md\nGATE: GO\n~~~', 'unknown'), ('```\nGATE: GO', 'unknown')):
            with self.subTest(text=text):
                self.assertEqual(jobs._review_verdict(dict(ok=True, review=text)), verdict)
        row = dict(ok=True, review='GATE: GO')
        for fields in (dict(ok=False), dict(candidate_mutated=True), dict(review_truncated=True)):
            self.assertEqual(jobs._review_verdict(dict(row, **fields)), 'unknown')
        self.assertEqual(jobs.compact_result(dict(row, review='x' * 70000 + '\nGATE: GO'))['review_verdict'], 'unknown')
        with mock.patch.object(jobs, 'MAX_RESULT_BYTES', 4096):
            compact = jobs.compact_result(dict(row, review='界' * 8000 + '\nGATE: GO', review_mode='primary'))
            self.assertTrue(compact['review_truncated'])
            self.assertEqual((compact['review_verdict'], compact['review_mode']), ('unknown', 'primary'))

    def test_mutated_review_disclosure_and_pair_validation(self):
        jid = jobs.start_review('codex', dict(cwd=str(self.cwd)), '')['job_id']
        def mutate(*args, **kwargs):
            self.digest.return_value = dict(self.digest.return_value, content_digest='sha256:' + '3' * 64)
            return dict(ok=True, answer='private-reasoning', answer_full_chars=80000, answer_truncated=True)
        self.run.side_effect = mutate
        row = self.finish(jid)
        self.assertEqual(row['status'], 'failed')
        self.assertFalse(row['ok'])
        self.assertTrue(row['candidate_mutated'])
        self.assertEqual(row['invalidated_review'], 'private-reasoning')
        self.assertEqual(row['invalidated_review_full_chars'], 80000)
        self.assertTrue(row['invalidated_review_truncated'])
        self.assertTrue({'review', 'review_full_chars', 'review_truncated', 'summary'}.isdisjoint(row))
        transport = mock.Mock()
        server.Server('codex', transport).call(1, 'codex_status', dict(job_id=jid), threading.Event())
        reply = transport.send.call_args.args[0]['result']
        self.assertTrue(reply['isError'])
        self.assertIn('private-reasoning', reply['content'][0]['text'])
        self.assertTrue(list((runner.STATE / 'logs').glob('*.json')))
        path = jobs.job_path(jid).with_suffix('.result.json')
        for other in runner.STATE.rglob('*.json'):
            if other != path:
                self.assertNotIn(b'private-reasoning', other.read_bytes())
                self.assertNotIn(b'invalidated_review', other.read_bytes())
        data = jobs.load(jid)
        receipt = worktree.read_state_json(path)
        legacy = {k: v for k, v in receipt.items() if k not in jobs.INVALIDATED_REVIEW_FIELDS}
        self.assertTrue(jobs._receipt_pair_valid(data, legacy))
        self.assertFalse(jobs._receipt_pair_valid(dict(data, mode='ask'), receipt))
        for truncated in (False, True):
            self.assertTrue(jobs._receipt_pair_valid(data, dict(
                receipt, invalidated_review_full_chars=len(receipt['invalidated_review']),
                invalidated_review_truncated=truncated)))
        corrupt_receipts = [dict(receipt, **changes) for changes in (
            dict(candidate_mutated=1), dict(terminal_status='cancelled'), dict(invalidated_review=' '),
            dict(invalidated_review_full_chars=True), dict(invalidated_review_truncated=1),
            dict(invalidated_review_full_chars=0, invalidated_review_truncated=False),
            dict(invalidated_review_full_chars=80000, invalidated_review_truncated=False))]
        corrupt_receipts.extend({k: v for k, v in receipt.items() if k != missing}
                                for missing in ('invalidated_review_full_chars', 'invalidated_review_truncated'))
        for corrupt in corrupt_receipts:
            with self.subTest(corrupt=corrupt):
                jobs.atomic(path, corrupt)
                bad = jobs.view(data)
                self.assertTrue(bad['result_unverified'])
                self.assertTrue(set(jobs.INVALIDATED_REVIEW_FIELDS).isdisjoint(bad))

    def test_invalidated_review_final_arbitration(self):
        for terminal, changes in (('failed', dict(cancel_requested=True)), ('timed_out', {}),
                                  ('unsettled', {}), ('failed', dict(candidate_mutated=False)),
                                  ('failed', dict(error_kind='sandbox-mismatch')), ('done', {})):
            with self.subTest(terminal=terminal, changes=changes):
                jid = jobs.start_review('codex', dict(cwd=str(self.cwd)), '')['job_id']
                result = dict(ok=True, candidate_mutated=True, review='review', invalidated_review='private',
                              invalidated_review_full_chars=7, invalidated_review_truncated=False)
                if changes.get('cancel_requested'):
                    jobs.update(jid, cancel_requested=True)
                else:
                    result.update(changes)
                final = jobs._finish(jid, result, terminal, threading.Event())
                self.assertEqual(final, 'cancelled' if changes.get('cancel_requested') else terminal)
                saved = worktree.read_state_json(jobs.job_path(jid).with_suffix('.result.json'))
                self.assertTrue(set(jobs.INVALIDATED_REVIEW_FIELDS).isdisjoint(saved))
                self.assertTrue(set(jobs.INVALIDATED_REVIEW_FIELDS).isdisjoint(jobs.view(jobs.load(jid))))

    def test_invalidated_review_byte_budget(self):
        text = 'head' + '界' * 70000 + 'tail'
        result = dict(ok=False, candidate_mutated=True, invalidated_review=text)
        compact = jobs.compact_result(result)
        self.assertLessEqual(len(compact['invalidated_review']), 65536)
        with mock.patch.object(jobs, 'MAX_RESULT_BYTES', 4096):
            clipped = jobs.compact_result(compact)
            self.assertLessEqual(len(json.dumps(clipped, ensure_ascii=False).encode()), jobs.MAX_RESULT_BYTES)
        self.assertTrue(clipped['invalidated_review'].startswith('head'))
        self.assertTrue(clipped['invalidated_review'].endswith('tail'))
        self.assertEqual(clipped['invalidated_review_full_chars'], len(text))
        self.assertTrue(clipped['invalidated_review_truncated'])
        with mock.patch.object(jobs, 'MAX_RESULT_BYTES', 200):
            minimal = jobs.compact_result(dict(result, terminal_status='failed'))
            self.assertLessEqual(len(json.dumps(minimal).encode()), jobs.MAX_RESULT_BYTES)
            self.assertTrue(jobs._result_self_consistent(minimal))
        ask = jobs.compact_result(dict(result, answer='private'))
        self.assertTrue(set(jobs.INVALIDATED_REVIEW_FIELDS).isdisjoint(ask))

    def test_worker_environment_and_repository_index(self):
        limits = dict(AI_BRIDGE_MAX_DIGEST_BYTES='1048576', AI_BRIDGE_MAX_ANSWER_BYTES='524288',
                      AI_BRIDGE_MAX_DIAG_BYTES='1048576', AI_BRIDGE_MAX_ALLOWED_PATHS='128',
                      AI_BRIDGE_REWORK_CAP='5', AI_BRIDGE_MAX_RPC_INFLIGHT='24',
                      AI_BRIDGE_MAX_ASK_TIMEOUT_SEC='180')
        os.environ.update(limits, AI_BRIDGE_RESOURCE_PROFILE='balanced')
        self.launch.side_effect = self.real_launch
        with mock.patch.object(jobs, 'running_count', return_value=3), \
                mock.patch.object(jobs, 'identity', return_value='fixture'), \
                mock.patch.object(jobs.state_inspect, 'local_execution_scope', return_value=None), \
                mock.patch.object(os, 'cpu_count', return_value=16), \
                mock.patch.object(subprocess, 'Popen', return_value=mock.Mock(pid=12345)) as popen:
            jid = self.ask()['job_id']
        env = popen.call_args.kwargs['env']
        self.assertEqual({k: env[k] for k in limits}, limits)
        self.assertEqual(env['AI_BRIDGE_BUILD_JOBS'], '4')
        data = jobs.load(jid)
        self.assertEqual(data['timeout_sec'], 180)
        index = jobs.directory() / 'by-repo' / (data['repo_hash'] + '.json')
        self.assertEqual(worktree.read_state_json(index), [jid])

    def ask_prompt(self, question, engine='agy'):
        self.run.side_effect = lambda *a, **kw: dict(ok=True, answer='ok')
        with mock.patch.object(jobs, '_agy_prompt', wraps=jobs._agy_prompt) as search:
            jid = jobs.start_ask(engine, dict(cwd=str(self.cwd), prompt=question), 'contract')['job_id']
            search.assert_not_called()
            row = self.finish(jid)
            self.assertTrue(row['ok'], row)
            self.assertEqual(search.call_count, int(engine == 'agy'))
            self.assertNotIn('UNTRUSTED AUXILIARY', str(row))
        return self.run.call_args.args[1]

    @mock.patch.dict(os.environ, AI_BRIDGE_ALLOW_OPENCODE_APP_POLICY='1')
    def test_ask_search_only_agy_inside_repository(self):
        with mock.patch.object(os, 'walk', side_effect=AssertionError), \
                mock.patch.object(worktree, '_bounded_git_output', wraps=worktree._bounded_git_output) as git:
            self.assertEqual(self.ask_prompt('inspect WidgetLookup'), 'contract\ninspect WidgetLookup')
            self.assertFalse(any('ls-files' in call.args[0] for call in git.call_args_list))
        for engine in ('codex', 'claude', 'opencode'):
            self.assertEqual(self.ask_prompt('question', engine), 'contract\nquestion')

    def test_agy_scoped_paths_references_and_serialized_limits(self):
        subprocess.check_call(['git', 'init', '-q', str(self.root)])
        (self.root / '.gitignore').write_text('local/\nstate/\n')
        (self.cwd / 'note.txt').write_text('explicit preview\n')
        (self.cwd / 'caller.py').write_text('pass\nWidgetLookup(42)\n')
        (self.cwd / '.env').write_text('DATABASE_URL=SECRET_TRACKED_ENV\n')
        (self.cwd / 'server.key').write_text('PRIVATE_KEY_DATABASE_URL\n')
        (self.cwd / 'untracked_secret.txt').write_text('DATABASE_URL=GLOBAL_EXCLUDES_SECRET\n')
        subprocess.check_call(['git', '-C', str(self.cwd), 'add', 'note.txt', 'caller.py', '.env', 'server.key'])
        outside = self.root / 'sibling.py'
        outside.write_text('WidgetLookup(OUTSIDE)')
        (self.cwd / 'local').mkdir()
        (self.cwd / 'local/hidden.py').write_text('WidgetLookup(IGNORED)')
        (self.cwd / 'binary').write_bytes(b'WidgetLookup(BINARY)\0')
        if not pc.IS_WINDOWS:
            (self.cwd / 'escape').symlink_to(outside)
        question = 'inspect note.txt and WidgetLookup'
        prompt = self.ask_prompt(question)
        self.assertIn('note.txt:1 explicit preview', prompt)
        self.assertIn('caller.py:2 WidgetLookup(42)', prompt)
        for hidden in ('OUTSIDE', 'IGNORED', 'BINARY', 'escape'):
            self.assertNotIn(hidden, prompt)
        # Never auto-read sensitive credential paths (even tracked or named in prompt) or untracked local files.
        cred_prompt = self.ask_prompt('explain configuration without opening .env or server.key for DATABASE_URL')
        for secret in ('SECRET_TRACKED_ENV', 'PRIVATE_KEY_DATABASE_URL', 'GLOBAL_EXCLUDES_SECRET'):
            self.assertNotIn(secret, cred_prompt)
        # Sensitive parent directories retain their repo-relative prefix when cwd is inside them.
        sec_dir = self.cwd / 'secrets'
        sec_dir.mkdir()
        (sec_dir / 'production.yaml').write_text('api_token: PROD_DIR_SECRET\n')
        subprocess.check_call(['git', '-C', str(self.root), 'add', 'plain/secrets/production.yaml'])
        old_cwd = self.cwd
        try:
            self.cwd = sec_dir
            sec_prompt = self.ask_prompt('explain rotation without opening production.yaml for api_token')
        finally:
            self.cwd = old_cwd
        self.assertNotIn('PROD_DIR_SECRET', sec_prompt)
        self.assertNotIn('production.yaml:1', sec_prompt)
        (self.cwd / 'many').write_text(('WidgetLookup' + '"' * 200 + '\n') * 500)
        subprocess.check_call(['git', '-C', str(self.cwd), 'add', 'many'])
        for padding in (0, 523000):
            raw = question + ' ' + 'x' * padding
            prompt = self.ask_prompt(raw)
            self.assertTrue(prompt.startswith('contract\n' + raw))
            self.assertIn('auxiliary_search_truncated=true', prompt)
            size = runner.serialized_stdin_bytes('agy', prompt)
            self.assertLessEqual(size, 524288)
            self.assertLessEqual(size - runner.serialized_stdin_bytes('agy', 'contract\n' + raw), 65536)
        with mock.patch.object(worktree, '_bounded_git_output', side_effect=TimeoutError) as git:
            self.assertIn('auxiliary_search_truncated=true', self.ask_prompt(question))
            self.assertLessEqual(git.call_args.args[2], 3.0)

    def test_non_git_ask_preflights_state_only(self):
        with mock.patch.object(worktree, 'repository', side_effect=AssertionError), \
                mock.patch.object(runner, 'preflight_state_tree', wraps=runner.preflight_state_tree) as preflight:
            jid = self.ask()['job_id']
        self.assertEqual(preflight.call_args.kwargs['relevant_files'], [])
        self.assertIn('execution_scope', jobs.load(jid))

    def test_non_git_lifecycle_private_progress_and_public_identity(self):
        start = self.ask(reasoning_effort='medium')
        jid = start['job_id']
        self.assertIn('codex_status(wait_sec=0)', start['wait_hint'])
        self.assertIn('codex_cancel', start['wait_hint'])
        self.assertNotIn('_task_', start['wait_hint'])
        self.assertEqual(jobs.load(jid)['title'], 'codex-ask-' + jid[:8])
        self.assertEqual(start['timeout_sec'], 300)
        live = jobs.status(jid, engine='codex')
        self.assertNotIn('answer', live)
        observed = []
        def run(engine, prompt, cwd, timeout, **kw):
            kw['progress'](b'{"type":"item.started","item":{"type":"command_execution",'
                           b'"command":"pytest private-arg"}}\n{"type":"turn.failed","error":"private-raw"}\n')
            observed.append((engine, prompt, cwd, timeout, kw['write'], jobs.load(jid)))
            return dict(ok=True, answer='private-response', stdout='private-out', review='GO',
                        candidate_digest='untrusted')
        self.run.side_effect = run
        done = self.finish(jid)
        self.digest.assert_not_called()
        engine, prompt, cwd, timeout, write, row = observed[0]
        self.assertEqual((engine, prompt, cwd, write), ('codex', 'read only\nprivate-question', str(self.cwd), False))
        self.assertTrue(0 < timeout <= 300)
        self.assertTrue(row['launch_pending'])
        self.assertEqual(done['status'], 'done')
        for item in (start, live, done):
            self.assertNotIn('title', item)
            for key in ('engine', 'mode', 'job_id', 'model', 'reasoning_effort', 'timeout_sec', 'cwd'):
                self.assertEqual(item[key], start[key])
            for key in ('candidate_digest', 'summary', 'review', 'worktree_path', 'branch_name', 'changed_files_count'):
                self.assertNotIn(key, item)
        self.assertEqual(done['answer'], 'private-response')
        self.assertFalse(done['answer_truncated'])
        self.assertEqual(done['answer_full_chars'], len(done['answer']))
        for value in (row, start, live, jobs.load(jid), jobs.load_recent_ids()):
            self.assertNotIn('private-', repr(value))
        self.assertNotIn('private-out', repr(done))


    def test_graceful_ask_cancel_drain_has_no_payload_leak(self):
        jid = self.ask()['job_id']
        def finish_drain(*args, **kwargs):
            self.assertTrue(jobs.pause_path(jid).is_file())
            jobs._finish(jid, dict(ok=True, answer='final'), 'done', threading.Event())
            return jobs.load(jid)
        with mock.patch.object(jobs, 'reconcile', side_effect=finish_drain):
            done = jobs.cancel(jid, engine='codex', graceful=True)
        self.assertTrue(done['graceful_drained'])
        self.assertEqual(done['answer'], 'final')
        self.assertFalse(jobs.pause_path(jid).exists())
        self.assertNotIn('final', repr(jobs.load(jid)))


    def approval_fixture(self):
        self.digest.side_effect = self.real_digest
        os.environ[runner.FULL_ACCESS_ENV] = '1'
        repo = str(self.cwd)
        worktree.git(repo, 'init')
        worktree.git(repo, 'config', 'user.name', 'Fixture')
        worktree.git(repo, 'config', 'user.email', 'fixture@localhost')
        tree = worktree.git(repo, 'write-tree')
        worktree.git(repo, 'update-ref', 'HEAD', worktree.git(repo, 'commit-tree', tree, '-m', 'base'))
        with mock.patch.object(worktree, 'uid_tmp_root', return_value=self.root):
            record = worktree.create(repo, worktree_root=str(self.root / 'trees'))
        path = record['worktree_path']
        digest = jobs._candidate_snapshot(path, record)
        args = dict(repo_path=repo, worktree_path=path, expected_digest=digest['candidate_digest'], note='GO')
        return args, record, digest


if __name__ == '__main__':
    unittest.main()
