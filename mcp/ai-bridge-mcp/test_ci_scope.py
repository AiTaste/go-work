"""Local Git histories and offline Actions responses for the CI fast path."""

import json
import os
from pathlib import Path
import re
import subprocess
import tempfile
import unittest
from unittest.mock import Mock

import ci_scope


REPO = "example/project"
BEFORE = "a" * 40
AFTER = "b" * 40
SUCCESS = {"status": "completed", "conclusion": "success"}
WORKFLOW = (Path(__file__).resolve().parents[2] / ".github/workflows/ci.yml").read_text(encoding="utf-8")


def proof(before=BEFORE):
    repository = {"full_name": REPO}
    run = dict(SUCCESS, id=123, run_attempt=2, event="push", head_branch="main",
               head_sha=before, path=".github/workflows/ci.yml", repository=repository,
               head_repository=repository.copy())
    jobs = [dict(SUCCESS, name="scope", run_id=123, head_sha=before)]
    names = re.findall(r"- name: (.+)\n +id: (?:compile|discovery|synthetic)\n", WORKFLOW)
    for row in re.findall(r"(?m)^ +- (\{.+\})$", WORKFLOW):
        steps = [dict(SUCCESS, name=name) for name in names]
        jobs.append(dict(SUCCESS, name="test ({os}, {python})".format(**json.loads(row)),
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
    def setUp(self):
        super().setUp()
        self.git("init", "-q")
        self.before = self.revision({"README.md": "release", "README.zh-CN.md": "release",
                                     "mcp/ai-bridge-mcp/README.md": "pin",
                                     "mcp/ai-bridge-mcp/runner.py": "runtime",
                                     ".github/workflows/ci.yml": WORKFLOW})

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

    def push(self, after, before=None, baseline=None):
        self.event.update(before=before or self.before, after=after)
        self.env["GITHUB_SHA"] = after
        sha = baseline or self.event["before"]
        request = Mock(side_effect=proof(sha))
        result = self.decide(request)
        if result:
            self.assertIn(f"head_sha={sha}&", request.call_args_list[0].args[2])
            self.assertEqual(request.call_args.args[2], "runs/123/attempts/2/jobs?per_page=100")
        else:
            request.assert_not_called()
        return result

    def test_pin_and_multiple_docs_commits(self):
        pin = self.revision({"README.md": self.before, "README.zh-CN.md": self.before,
                             "mcp/ai-bridge-mcp/README.md": self.before},
                            self.before)
        self.assertTrue(self.push(pin))
        self.assertTrue(self.push(self.revision({"README.md": "docs"}, pin)))

    def test_consecutive_pushes_stop_at_code_or_merge(self):
        code = self.revision({"mcp/ai-bridge-mcp/runner.py": "v2"}, self.before)
        first = self.revision({"CHANGELOG.md": "v2"}, code)
        second = self.revision({"CHANGELOG.md": "v2 notes"}, first)
        self.assertTrue(self.push(second, first, code))

        side = self.revision({"README.md": "branch"}, code)
        merge = self.revision({"README.md": "merged"}, second, side)
        first = self.revision({"README.md": "one"}, merge)
        self.assertFalse(self.push(first, second))
        self.assertTrue(self.push(first, merge))
        self.assertTrue(self.push(self.revision({"README.md": "two"}, first), first, merge))

    def test_missing_token_shallow_history_and_total_window(self):
        first = self.revision({"README.md": "one"}, self.before)
        token = self.env.pop("GH_TOKEN")
        self.assertFalse(self.push(first))
        self.env["GH_TOKEN"] = token
        # Alternate two real docs trees without rewriting the index for every commit.
        trees = [self.git("rev-parse", f"{sha}^{{tree}}") for sha in (self.before, first)]
        head = first
        for i in range(2, 66):
            parent = head
            head = self.git("commit-tree", trees[i % 2], "-p", parent, "-m", "docs")
            if i >= 64:
                self.git("update-ref", "HEAD", head)
                self.assertEqual(self.push(head, parent, self.before), i == 64)
        (self.root / ".git/shallow").write_bytes(parent.encode("ascii") + b"\n")
        self.assertEqual(self.git("rev-parse", "--is-shallow-repository"), "true")
        self.assertFalse(self.push(head, parent))

    def test_requires_complete_matrix_and_full_steps_on_one_attempt(self):
        head = self.revision({"README.md": "docs"}, self.before)
        self.assertTrue(self.push(head))
        for missing in ("job", "success", "compile", "discovery", "synthetic", "attempt", "run"):
            with self.subTest(missing=missing):
                runs, result = proof(self.before)
                job = result["jobs"][-1]
                if missing == "job":
                    result["jobs"].pop()
                    result["total_count"] -= 1
                elif missing == "success":
                    job["conclusion"] = "cancelled"
                elif missing == "attempt":
                    job["run_attempt"] = 1
                elif missing == "run":
                    runs["workflow_runs"][0]["conclusion"] = "failure"
                else:
                    index = ("compile", "discovery", "synthetic").index(missing)
                    job["steps"][index]["conclusion"] = "skipped"
                self.assertFalse(self.decide(Mock(side_effect=(runs, result))))

    def test_workflow_rotation_and_unsupported_matrix(self):
        extra = '          - {"os": "macos-next", "python": "3.15"}\n'
        workflow = WORKFLOW.replace("        include:\n", "        include:\n" + extra)
        old_name = proof()[1]["jobs"][1]["steps"][1]["name"]
        workflow = workflow.replace(old_name, "Run the clean suite")
        code = self.revision({".github/workflows/ci.yml": workflow}, self.before)
        head = self.revision({"README.md": "docs"}, code)
        self.event.update(before=code, after=head)
        self.env["GITHUB_SHA"] = head
        runs, result = proof(code)
        for job in result["jobs"][1:]:
            job["steps"][1]["name"] = "Run the clean suite"
        self.assertFalse(self.decide(Mock(side_effect=(runs, result))))
        result["jobs"].append(dict(result["jobs"][1], name="test (macos-next, 3.15)"))
        result["total_count"] += 1
        self.assertTrue(self.decide(Mock(side_effect=(runs, result))))
        invalid = workflow.replace(extra, "          - os: macos-next\n")
        code = self.revision({".github/workflows/ci.yml": invalid}, head)
        self.assertFalse(self.push(self.revision({"README.md": "new"}, code), code))

    def test_reverted_runtime_change_with_docs_only_net_diff(self):
        changed = self.revision({"mcp/ai-bridge-mcp/runner.py": "changed"}, self.before)
        head = self.revision({"mcp/ai-bridge-mcp/runner.py": "runtime", "README.md": "pin"}, changed)
        self.assertEqual(self.git("diff", "--name-only", self.before, head), "README.md")
        self.assertFalse(self.push(head))


if __name__ == "__main__":
    unittest.main()
