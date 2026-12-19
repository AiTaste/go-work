"""Local Git histories and offline Actions responses for the CI fast path."""

import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import Mock, patch

import ci_scope


REPO = "example/project"
BEFORE = "a" * 40
AFTER = "b" * 40
SUCCESS = {"status": "completed", "conclusion": "success"}


def proof(before=BEFORE):
    repository = {"full_name": REPO}
    run = dict(SUCCESS, id=123, run_attempt=2, event="push", head_branch="main",
               head_sha=before, path=".github/workflows/ci.yml", repository=repository,
               head_repository=repository.copy())
    jobs = [dict(SUCCESS, name="scope", run_id=123, head_sha=before)]
    for os_name, python in (("ubuntu-latest", "3.11"), ("macos-15-intel", "3.11"),
                            ("windows-latest", "3.11"), ("ubuntu-24.04", "3.9"),
                            ("windows-latest", "3.9")):
        steps = [dict(SUCCESS, name=name) for name in (
            "Compile sources without writing bytecode",
            "Discover all suites with a clean environment",
            "Check with synthetic heartbeat and pause paths",
        )]
        jobs.append(dict(SUCCESS, name=f"test ({os_name}, {python})",
                         run_id=123, head_sha=before, steps=steps))
    return {"total_count": 1, "workflow_runs": [run]}, {"total_count": len(jobs), "jobs": jobs}


class PushFixture(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.event = dict(before=BEFORE, after=AFTER, ref="refs/heads/main", forced=False,
                          created=False, deleted=False, repository={"full_name": REPO})
        self.env = dict(GITHUB_EVENT_NAME="push", GITHUB_REF=self.event["ref"],
                        GITHUB_EVENT_PATH=str(self.root / "event.json"),
                        GITHUB_REPOSITORY=REPO, GITHUB_SHA=AFTER, GH_TOKEN="fixture")

    def decide(self, request):
        Path(self.env["GITHUB_EVENT_PATH"]).write_text(json.dumps(self.event), encoding="utf-8")
        return ci_scope.docs_only(self.env, self.root, request)


class RangeTests(PushFixture):
    OTHER_PATHS = (".github/workflows/ci.yml", "mcp/ai-bridge-mcp/test_bridge.py",
                   "mcp/ai-bridge-mcp/ci_scope.py", "unknown.md")

    def setUp(self):
        super().setUp()
        self.git("init", "-q")
        self.before = self.revision({"README.md": "release", "README.zh-CN.md": "release",
                                     "mcp/ai-bridge-mcp/README.md": "pin",
                                     "mcp/ai-bridge-mcp/runner.py": "runtime",
                                     **dict.fromkeys(self.OTHER_PATHS, "base")})

    def git(self, *args):
        keys = ("PATH", "SYSTEMROOT", "TEMP", "TMP", "TMPDIR")
        env = {k: os.environ[k] for k in keys if k in os.environ}
        env.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull)
        cmd = ["git", "-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid"]
        return subprocess.check_output([*cmd, *args], cwd=self.root, text=True, env=env).strip()

    def revision(self, files, *parents):
        for name, content in files.items():
            path = self.root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(content, encoding="utf-8")
        self.git("add", "--", *files)
        parent_args = [arg for parent in parents for arg in ("-p", parent)]
        sha = self.git("commit-tree", self.git("write-tree"), *parent_args, "-m", "fixture")
        self.git("update-ref", "HEAD", sha)
        return sha

    def push(self, after):
        self.event.update(before=self.before, after=after)
        self.env["GITHUB_SHA"] = after
        request = Mock(side_effect=proof(self.before))
        result = self.decide(request)
        if not result:
            request.assert_not_called()
        return result

    def test_pin_and_multiple_docs_commits(self):
        pin = self.revision({"README.md": self.before, "README.zh-CN.md": self.before,
                             "mcp/ai-bridge-mcp/README.md": self.before},
                            self.before)
        self.assertTrue(self.push(pin))
        self.assertTrue(self.push(self.revision({"README.md": "docs"}, pin)))

    def test_reverted_runtime_change_with_docs_only_net_diff(self):
        changed = self.revision({"mcp/ai-bridge-mcp/runner.py": "changed"}, self.before)
        head = self.revision({"mcp/ai-bridge-mcp/runner.py": "runtime", "README.md": "pin"}, changed)
        self.assertEqual(self.git("diff", "--name-only", self.before, head), "README.md")
        self.assertFalse(self.push(head))

    def test_mixed_and_unknown_paths(self):
        for path in self.OTHER_PATHS:
            with self.subTest(path=path):
                self.git("read-tree", self.before)
                self.assertFalse(self.push(self.revision({path: "change", "README.md": path}, self.before)))

    def test_empty_commit_and_file_type_change(self):
        self.assertFalse(self.push(self.revision({"README.md": "release"}, self.before)))
        self.git("update-index", "--chmod=+x", "README.md")
        self.assertFalse(self.push(self.revision({"mcp/ai-bridge-mcp/README.md": "docs"}, self.before)))

    def test_merge_and_disconnected_docs(self):
        first = self.revision({"README.md": "first"}, self.before)
        second = self.revision({"README.md": "second"}, self.before)
        self.assertFalse(self.push(self.revision({"README.md": "merge"}, first, second)))
        self.assertFalse(self.push(self.revision({"README.md": "orphan"})))

    def test_invalid_or_incomplete_history(self):
        head = self.revision({"README.md": "pin"}, self.before)
        for bad in ("0" * 40, "", "HEAD~1", head, BEFORE):
            with self.subTest(before=bad):
                self.before = bad
                self.assertFalse(self.push(head))
        self.before = self.git("rev-parse", "HEAD^")
        self.assertFalse(self.push(AFTER))
        (self.root / ".git" / "shallow").write_text(self.before + "\n", encoding="ascii")
        self.assertFalse(self.push(head))


class BaselineTests(PushFixture):
    def setUp(self):
        super().setUp()
        history = patch.object(ci_scope, "docs_range", return_value=True)
        self.history = history.start()
        self.addCleanup(history.stop)

    def test_exact_push_and_attempt_endpoints(self):
        request = Mock(side_effect=proof())
        self.assertTrue(self.decide(request))
        self.history.assert_called_once_with(self.root, BEFORE, AFTER)
        self.assertEqual([call.args for call in request.call_args_list], [
            (REPO, "fixture", f"workflows/ci.yml/runs?event=push&branch=main&head_sha={BEFORE}&per_page=1"),
            (REPO, "fixture", "runs/123/attempts/2/jobs?per_page=100"),
        ])

    def test_pr_non_main_and_untrusted_payloads_never_query_actions(self):
        request = Mock()
        for changes in ({"GITHUB_EVENT_NAME": "pull_request"}, {"GITHUB_REF": "refs/heads/topic"},
                        {"GITHUB_SHA": BEFORE}, {"GITHUB_REPOSITORY": "other/project"}):
            with self.subTest(changes=changes), patch.dict(self.env, changes):
                self.assertFalse(self.decide(request))
        for key in ("forced", "created", "deleted"):
            with self.subTest(key=key), patch.dict(self.event, {key: True}):
                self.assertFalse(self.decide(request))
        del self.event["before"]
        self.assertFalse(self.decide(request))
        self.history.assert_not_called()
        request.assert_not_called()

    def test_missing_proof_and_api_failures(self):
        for responses in ([TimeoutError()], [{}], [{"total_count": 0, "workflow_runs": []}],
                          [proof()[0], ValueError()], [proof()[0], {}]):
            with self.subTest(responses=responses):
                self.assertFalse(self.decide(Mock(side_effect=responses)))
        del self.env["GH_TOKEN"]
        request = Mock()
        self.assertFalse(self.decide(request))
        request.assert_not_called()

    def test_wrong_run(self):
        for key, value in (("head_sha", AFTER), ("event", "pull_request"), ("head_branch", "topic"),
                           ("status", "in_progress"), ("conclusion", "failure"), ("run_attempt", 0),
                           ("path", ".github/workflows/other.yml"), ("head_repository", {"full_name": "a/b"})):
            with self.subTest(key=key):
                runs, jobs = proof()
                runs["workflow_runs"][0][key] = value
                self.assertFalse(self.decide(Mock(side_effect=[runs, jobs])))

    def test_missing_duplicate_or_unrelated_matrix_job(self):
        for changes in ({"name": "test (ubuntu-latest, 3.11)"}, {"head_sha": AFTER},
                        {"run_id": 999}, {"run_attempt": 1}, {"conclusion": "skipped"}):
            with self.subTest(changes=changes):
                runs, jobs = proof()
                jobs["jobs"][-1].update(changes)
                self.assertFalse(self.decide(Mock(side_effect=[runs, jobs])))
        runs, jobs = proof()
        jobs["jobs"].pop()
        self.assertFalse(self.decide(Mock(side_effect=[runs, jobs])))
        jobs["total_count"] -= 1
        self.assertFalse(self.decide(Mock(side_effect=[runs, jobs])))

    def test_green_docs_only_or_partially_skipped_never_proves_full(self):
        runs, jobs = proof()
        for job in jobs["jobs"][1:]:
            for step in job["steps"][1:]:
                step["conclusion"] = "skipped"
        self.assertFalse(self.decide(Mock(side_effect=[runs, jobs])))
        for index in range(3):
            with self.subTest(index=index):
                runs, jobs = proof()
                jobs["jobs"][-1]["steps"][index]["conclusion"] = "skipped"
                self.assertFalse(self.decide(Mock(side_effect=[runs, jobs])))
        runs, jobs = proof()
        jobs["jobs"][-1]["steps"].pop()
        self.assertFalse(self.decide(Mock(side_effect=[runs, jobs])))

    def test_http_error_never_follows_redirect(self):
        with patch.object(ci_scope.http.client, "HTTPSConnection") as connect:
            conn = connect.return_value
            conn.getresponse.return_value.status = 302
            self.assertFalse(self.decide(ci_scope.actions_get))
            connect.assert_called_once_with("api.github.com", timeout=10)
            conn.request.assert_called_once()
            self.assertEqual(conn.request.call_args.args[0], "GET")
            conn.close.assert_called_once()


class WorkflowTests(unittest.TestCase):
    def test_only_explicit_scope_success_can_skip_discovery(self):
        path = Path(__file__).resolve().parents[2] / ".github/workflows/ci.yml"
        workflow = path.read_text(encoding="utf-8")
        scope, matrix = workflow.split("\n  test:\n")
        self.assertIn("if: github.event_name == 'push' && github.ref == 'refs/heads/main'", scope)
        self.assertIn("fetch-depth: 0", scope)
        self.assertIn("actions: read", scope)
        self.assertIn("steps.classify.outcome == 'success' && steps.classify.outputs.docs_only == 'true'", scope)
        self.assertNotIn("actions: read", matrix)
        self.assertNotIn("github.token", matrix)
        self.assertIn("needs: scope\n    if: ${{ !cancelled() }}", matrix)
        self.assertIn("needs.scope.result == 'success' && needs.scope.outputs.docs_only == 'true'", matrix)
        self.assertIn("name: test (${{ matrix.os }}, ${{ matrix.python }})", matrix)
        self.assertIn("- name: Compile sources without writing bytecode\n        shell: python", matrix)
        self.assertIn("- name: Check Skill and release contracts\n        if: env.DOCS_ONLY == 'true'", matrix)
        for name in ("Discover all suites with a clean environment",
                     "Check with synthetic heartbeat and pause paths"):
            self.assertIn(f"- name: {name}\n        if: env.DOCS_ONLY != 'true'", matrix)


if __name__ == "__main__":
    unittest.main()
