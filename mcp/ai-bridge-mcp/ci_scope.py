"""Opt into the docs matrix only with complete Git and Actions evidence."""

import http.client
import json
import os
from pathlib import Path
import re
import subprocess


DOCS = {
    b"README.md", b"README.zh-CN.md", b"mcp/ai-bridge-mcp/README.md", b"AGENTS.md",
    b"skills/go-work/SKILL.md", b"CHANGELOG.md",
}
MAX_COMMITS = 64
WORKFLOW = ".github/workflows/ci.yml"
FULL_STEP_IDS = {"compile", "discovery", "synthetic"}


def git(root, *args):
    # Don't pass the Actions token or inherited Git overrides to subprocesses.
    keys = ("PATH", "SYSTEMROOT", "TEMP", "TMP", "TMPDIR")
    return subprocess.check_output(
        ["git", "--no-replace-objects", *args], cwd=root, timeout=15,
        env={k: os.environ[k] for k in keys if k in os.environ}, stderr=subprocess.PIPE,
    )


def docs_commit(root, commit):
    changes = git(root, "diff-tree", "--no-commit-id", "--raw", "--no-abbrev", "-r", "-z",
                  "--no-renames", "--ignore-submodules=none", commit)
    if not changes:
        return False
    records = changes.split(b"\0")
    if records.pop() or len(records) % 2:
        raise ValueError("Incomplete diff")
    for meta, path in zip(records[::2], records[1::2]):
        if not re.fullmatch(rb":(?:100644 100644 [0-9a-f]{40} [0-9a-f]{40} M"
                            rb"|000000 100644 0{40} [0-9a-f]{40} A)", meta):
            return False
        if path not in DOCS and not re.fullmatch(rb"skills/go-work/references/[a-z0-9-]+\.md", path):
            return False
    return True


def baseline_sha(root, before, after):
    """Prove every pushed commit, then cross prior docs pushes in the same window."""
    if not all(re.fullmatch("[0-9a-f]{40}", sha) and sha != "0" * 40
               for sha in (before, after)) or before == after:
        return None
    if git(root, "rev-parse", "--is-shallow-repository").strip() != b"false":
        return None
    if git(root, "rev-parse", "HEAD").strip() != after.encode():
        return None

    # Include the candidate at distance MAX_COMMITS. Never cross a merge.
    commits = git(root, "rev-list", "--first-parent", "--parents",
                  f"--max-count={MAX_COMMITS + 1}", after)
    expected = after
    reached_before = False
    for line in commits.decode("ascii").splitlines():
        if not re.fullmatch(r"[0-9a-f]{40}(?: [0-9a-f]{40})*", line):
            return None
        commit, *parents = line.split()
        if commit != expected:
            return None
        if commit == before:
            reached_before = True
        if len(parents) != 1 or not docs_commit(root, commit):
            return commit if reached_before else None
        expected = parents[0]
    return None


def workflow_block(lines, header):
    """Require one block at the expected indentation, ignoring blank and comment lines."""
    start, = [i for i, line in enumerate(lines) if line == header]
    indent = " " * (len(header) - len(header.lstrip()) + 1)
    block = []
    for line in lines[start + 1:]:
        if not line.startswith(indent):
            break
        block.append(line)
    return block


def workflow_contract(root, sha):
    """Read only the supported include-only matrix and named steps from the proven tree."""
    workflow = git(root, "show", f"{sha}:{WORKFLOW}").decode("utf-8")
    lines = [line.rstrip() for line in workflow.splitlines()
             if line.strip() and not line.lstrip().startswith("#")]
    test = workflow_block(workflow_block(lines, "jobs:"), "  test:")
    matrix = workflow_block(workflow_block(test, "    strategy:"), "      matrix:")
    if not matrix or matrix[0] != "        include:":
        raise ValueError("Unsupported matrix")
    jobs = set()
    for line in matrix[1:]:
        if not line.startswith("          - "):
            raise ValueError("Unsupported matrix entry")
        entry = json.loads(line.removeprefix("          - "))
        if (not isinstance(entry, dict) or entry.keys() != {"os", "python"}
                or not all(re.fullmatch(r"[\w.-]+", value) for value in entry.values())):
            raise ValueError("Invalid matrix entry")
        name = f"test ({entry['os']}, {entry['python']})"
        if name in jobs:
            raise ValueError("Duplicate matrix entry")
        jobs.add(name)

    # Actions reports step names, not IDs. Bind each stable ID to its unique display name.
    lines = workflow_block(test, "    steps:")
    steps = set()
    for step_id in FULL_STEP_IDS:
        index, = [i for i, line in enumerate(lines) if line == f"        id: {step_id}"]
        if not index:
            raise ValueError("Missing step name")
        label = lines[index - 1]
        if not label.startswith("      - name: ") or lines.count(label) != 1:
            raise ValueError("Ambiguous step")
        steps.add(label.split(": ", 1)[1])
    if not jobs or len(steps) != len(FULL_STEP_IDS):
        raise ValueError("Incomplete workflow")
    return jobs, steps


def succeeded(item):
    return item["status"] == "completed" and item["conclusion"] == "success"


def full_baseline(get, repo, sha, matrix, full_steps):
    """Check one exact main push and its own attempt, never aggregate retries."""
    runs = get(f"workflows/ci.yml/runs?event=push&branch=main&head_sha={sha}&per_page=1")
    if runs["total_count"] != 1 or len(runs["workflow_runs"]) != 1:
        return False
    run = runs["workflow_runs"][0]
    if not (succeeded(run) and run["event"] == "push" and run["head_branch"] == "main"
            and run["head_sha"] == sha and run["path"] == WORKFLOW
            and run["repository"]["full_name"] == run["head_repository"]["full_name"] == repo):
        return False
    run_id, attempt = run["id"], run["run_attempt"]
    if not all(type(n) is int and n > 0 for n in (run_id, attempt)):
        return False

    result = get(f"runs/{run_id}/attempts/{attempt}/jobs?per_page=100")
    jobs = result["jobs"]
    if result["total_count"] != len(jobs) or len(jobs) not in (len(matrix), len(matrix) + 1):
        return False
    remaining = matrix.copy()
    for job in jobs:
        if not (succeeded(job) and job["run_id"] == run_id and job["head_sha"] == sha
                and job.get("run_attempt", attempt) == attempt):
            return False
        if job["name"] == "scope":
            continue
        if job["name"] not in remaining:
            return False
        remaining.remove(job["name"])
        # A green docs run has skipped discovery and synthetic steps.
        checks = [step for step in job["steps"] if step["name"] in full_steps]
        if (len(checks) != len(full_steps) or {step["name"] for step in checks} != full_steps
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
        if not env.get("GH_TOKEN"):
            return False
        sha = baseline_sha(root, event["before"], after)
        if not sha:
            return False
        matrix, steps = workflow_contract(root, sha)
        return full_baseline(lambda path: request(repo, env["GH_TOKEN"], path), repo, sha,
                             matrix, steps)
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
