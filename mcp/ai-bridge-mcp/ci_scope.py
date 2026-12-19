"""Opt into the docs matrix only with complete Git and Actions evidence."""

import http.client
import json
import os
from pathlib import Path
import re
import subprocess


DOCS = {
    b"README.md", b"README.zh-CN.md", b"mcp/ai-bridge-mcp/README.md", b"AGENTS.md",
    b"skills/go-work/SKILL.md",
}
MATRIX = {
    "test (ubuntu-latest, 3.11)", "test (macos-15-intel, 3.11)",
    "test (windows-latest, 3.11)", "test (ubuntu-24.04, 3.9)",
    "test (windows-latest, 3.9)",
}
FULL_STEPS = {
    "Compile sources without writing bytecode",
    "Discover all suites with a clean environment",
    "Check with synthetic heartbeat and pause paths",
}


def git(root, *args):
    # Don't pass the Actions token or inherited Git overrides to subprocesses.
    keys = ("PATH", "SYSTEMROOT", "TEMP", "TMP", "TMPDIR")
    return subprocess.check_output(
        ["git", "--no-replace-objects", *args], cwd=root, timeout=15,
        env={k: os.environ[k] for k in keys if k in os.environ}, stderr=subprocess.PIPE,
    )


def docs_range(root, before, after):
    """Require an unbroken, nonempty linear push. Never use just the net diff."""
    if not all(re.fullmatch("[0-9a-f]{40}", sha) and sha != "0" * 40
               for sha in (before, after)) or before == after:
        return False
    if git(root, "rev-parse", "--is-shallow-repository").strip() != b"false":
        return False
    if git(root, "rev-parse", "HEAD").strip() != after.encode():
        return False

    # A merge, unrelated history or a truncated walk cannot prove the whole range.
    commits = git(root, "rev-list", "--parents", "--max-count=64", f"{before}..{after}")
    expected = after
    for line in commits.decode("ascii").splitlines():
        fields = line.split()
        if len(fields) != 2 or fields[0] != expected:
            return False
        commit, expected = fields
        changes = git(root, "diff-tree", "--no-commit-id", "--raw", "--no-abbrev", "-r", "-z",
                      "--no-renames", "--ignore-submodules=none", commit)
        # Only modifications to ordinary documentation files. Refuse mode changes,
        # renames, empty commits and malformed records (including truncated paths).
        records = changes.split(b"\0")
        if not changes or records.pop() or len(records) % 2:
            return False
        for meta, path in zip(records[::2], records[1::2]):
            if not re.fullmatch(rb":100644 100644 [0-9a-f]{40} [0-9a-f]{40} M", meta):
                return False
            if path not in DOCS and not re.fullmatch(rb"skills/go-work/references/[a-z0-9-]+\.md", path):
                return False
    return expected == before


def succeeded(item):
    return item["status"] == "completed" and item["conclusion"] == "success"


def full_baseline(get, repo, before):
    """Check one exact main push and its own attempt, never aggregate retries."""
    runs = get(f"workflows/ci.yml/runs?event=push&branch=main&head_sha={before}&per_page=1")
    if runs["total_count"] != 1 or len(runs["workflow_runs"]) != 1:
        return False
    run = runs["workflow_runs"][0]
    if not (succeeded(run) and run["event"] == "push" and run["head_branch"] == "main"
            and run["head_sha"] == before and run["path"] == ".github/workflows/ci.yml"
            and run["repository"]["full_name"] == run["head_repository"]["full_name"] == repo):
        return False
    run_id, attempt = run["id"], run["run_attempt"]
    if not all(type(n) is int and n > 0 for n in (run_id, attempt)):
        return False

    result = get(f"runs/{run_id}/attempts/{attempt}/jobs?per_page=100")
    jobs = result["jobs"]
    if result["total_count"] != len(jobs) or len(jobs) not in (len(MATRIX), len(MATRIX) + 1):
        return False
    remaining = MATRIX.copy()
    for job in jobs:
        if not (succeeded(job) and job["run_id"] == run_id and job["head_sha"] == before
                and job.get("run_attempt", attempt) == attempt):
            return False
        if job["name"] == "scope":
            continue
        if job["name"] not in remaining:
            return False
        remaining.remove(job["name"])
        # A green docs run has skipped discovery and synthetic steps.
        checks = [step for step in job["steps"] if step["name"] in FULL_STEPS]
        if (len(checks) != len(FULL_STEPS) or {step["name"] for step in checks} != FULL_STEPS
                or not all(map(succeeded, checks))):
            return False
    return not remaining


def actions_get(repo, token, path):
    # Fixed origin, GET only, no redirects or credentials in command arguments.
    conn = http.client.HTTPSConnection("api.github.com", timeout=10)
    try:
        conn.request("GET", f"/repos/{repo}/actions/{path}", headers={
            "Authorization": f"Bearer {token}",
            "Accept": "application/vnd.github+json",
            "User-Agent": "go-work-ci-scope",
        })
        response = conn.getresponse()
        if response.status != 200:
            raise ValueError("Actions lookup failed")
        return json.load(response)
    finally:
        conn.close()


def docs_only(env, root, request=actions_get):
    try:
        if env["GITHUB_EVENT_NAME"] != "push" or env["GITHUB_REF"] != "refs/heads/main":
            return False
        event = json.loads(Path(env["GITHUB_EVENT_PATH"]).read_text(encoding="utf-8"))
        repo, after = env["GITHUB_REPOSITORY"], env["GITHUB_SHA"]
        if (event["ref"] != env["GITHUB_REF"] or event["after"] != after
                or event["repository"]["full_name"] != repo
                or any(event[key] is not False for key in ("forced", "created", "deleted"))):
            return False
        before = event["before"]
        if not docs_range(root, before, after) or not env.get("GH_TOKEN"):
            return False
        return full_baseline(lambda path: request(repo, env["GH_TOKEN"], path), repo, before)
    except (KeyError, TypeError, ValueError, OSError, http.client.HTTPException,
            subprocess.SubprocessError) as exc:
        # Never log response bodies, paths from the diff, or authentication data.
        print(f"Using full CI ({type(exc).__name__})")
        return False


if __name__ == "__main__":
    scope = docs_only(os.environ, Path.cwd())
    print("Running Skill and release contracts" if scope else "Running full CI")
    with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as output:
        print(f"docs_only={str(scope).lower()}", file=output)
