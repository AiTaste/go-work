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


if __name__ == "__main__":
    unittest.main()
