# AGENTS.md — `go-work` Repository Development Guide

> **Scope**: Applies **only** to maintaining this repository (`AiTaste/go-work`). Do not copy into global user rules.

## 1. Development Method (This Project Only)

1. **Simple / localized tasks — edit directly**:
   - Single-file fixes, small doc tweaks, targeted bug patches, and post-audit remediation loops are executed directly by the active agent without launching full `/go-work` multi-track ceremony.
2. **Complex / multi-file / multi-module tasks — use `/go-work`**:
   - New features, cross-module refactors (`worktree.py` + `jobs.py` + `server.py` + `runner.py` + `skills/go-work/`), or multi-wave release work use `/go-work` vertical slicing, isolated worktrees, and Host-Integrator landing. Workers/micro-rework run only slice-targeted tests and fast static checks, leaving the clean full run and focused synthetic run for verification/landing.
3. **Mandatory pre-release MCP GPT audit gate (most important rule)**:
   - After completing **any** feature, refactor, or release work on this repository (whether done directly or via `/go-work`), **always** invoke the `ai-codex` MCP server (`codex_read(kind="review", cwd=...)`, `1200s` default / `1800s` max; split into focused passes when the diff spans both Python bridge code and Skill/docs so full reasoning depth finishes cleanly within the review window) for a strict, static, contract-aware adversarial independent GPT audit across the full release diff.
   - Check the v1.11.0 live schemas in [setup.md](skills/go-work/references/setup.md) §3 first. Wait for each detached audit and reconcile via `codex_status`. An ask, a launch receipt or incomplete coverage cannot establish GO. Stop on version mismatch or unavailable review.
   - **Evaluate GPT findings rationally (anti-nitpick triage)**: GPT frequently nitpicks contrived, purely synthetic edge cases that virtually never occur in real CLI/Git/MCP usage (e.g., extreme synthetic fuzz inputs or microsecond mutations injected inside mock callbacks). Fix every **confirmed, practically triggerable P0 and P1** directly (security/sandbox holes, credential leaks, real races, contract regressions) and re-run the affected pass(es); do **not** blindly follow GPT down endless patch rabbit holes for theoretical scenarios that will not happen in practice — explicitly log them as dismissed/P2 Won't Fix with brief rationale.
   - **Never** tag, `git push`, sync `~/.agents/skills/go-work/`, or upgrade `~/.local/share/go-work` before all passes have **0 real P0 / 0 real P1** and `GATE: GO` (with any dismissed theoretical nitpicks explicitly accounted for).

## 2. Canonical Verification Commands

Run from repository root with `TMPDIR=/tmp` and `PYTHONDONTWRITEBYTECODE=1` (keep temporary logs strictly under `/tmp/` outside the repo so `test_wait.py` zero-mutation checks stay clean). All blocks below omit inline `#` comments so they paste cleanly into default interactive `zsh` as well as `bash`.

Zero-write syntax check and working-tree formatting check:

```bash
python3 -c 'import glob, pathlib; [compile(pathlib.Path(p).read_text(encoding="utf-8"), p, "exec") for p in sorted(glob.glob("mcp/ai-bridge-mcp/*.py"))]'
git diff --check
```

Release-range formatting check (export `PREV_TAG` to the previous release tag first):

```bash
git diff --check "${PREV_TAG:?Set PREV_TAG to the previous release tag}..HEAD"
```

Run all discovered suites once in a clean environment for landing or release. For individual fixes, run the affected tests first. Reuse results for unchanged code on the same platform and environment.

```bash
env -u AI_BRIDGE_PROGRESS_FILE -u AI_BRIDGE_PAUSE_FILE TMPDIR=/tmp PYTHONDONTWRITEBYTECODE=1 \
  python3 -m unittest discover -s mcp/ai-bridge-mcp -p 'test_*.py'
```

With synthetic heartbeat and pause paths, repeat only progress, pause, graceful cancellation, environment and read-only wait checks. Use the same filters as CI. For suspected interactions outside this set, omit the filters to reproduce the full second run.

```bash
AI_BRIDGE_PROGRESS_FILE=/tmp/dummy.p AI_BRIDGE_PAUSE_FILE=/tmp/dummy.q TMPDIR=/tmp PYTHONDONTWRITEBYTECODE=1 \
  python3 -m unittest discover -s mcp/ai-bridge-mcp -p 'test_*.py' -k progress -k pause -k graceful -k environment -k _env_ -k test_wait.
```

Optional fast Skill, documentation and shell checks, also covered by clean discovery.

```bash
(cd mcp/ai-bridge-mcp && PYTHONDONTWRITEBYTECODE=1 python3 -m unittest -v test_skill_consistency)
```

## 3. Repository Redlines

- Keep `gpt-6.1-sol` as the repository's built-in Codex default in `runner.py`, `setup.md`, and READMEs; personal model overrides live only in machine-local configs outside Git.
- Keep `skills/go-work/SKILL.md` `<= 12,500` bytes and every Skill line `<= 650` characters.
- Keep **zero** Snyk remote-execution triggers (`http://`, `https://`, `github.com`, `git clone`, `git fetch`, `mcp add`, `ln -sf`, `chmod`, `server.py`, `curl `, `wget `, `pip install`, `npm install`, `npx `) anywhere under `skills/go-work/`.
- Keep `local/` VCS-ignored with zero tracked files; never commit secrets or personal machine state. Preserve git-ignored `local/` and `artifacts/` directories during Host Step 0 clean-tree checks and cleanup.
- **Lean regression test budget (all 3 OSes)**: Keep `mcp/ai-bridge-mcp/test_*.py` permanently lean (~65–75 high-signal core regression tests across all 15 suites). Never pile on repetitive micro-permutation or prose-wording tests; replace or merge redundant tests whenever adding a new core regression guard, without enforcing brittle wall-clock caps across differing OS/disk speeds.
- For releases, tag Commit 1 (`vX.Y.Z`) with `${GO_WORK_SHA:?...}` in README install/upgrade blocks, then create Commit 2 on `main` pinning Commit 1's exact 40-char hex SHA (keeping `skills/go-work/` and `mcp/ai-bridge-mcp/*.py` byte-identical between tag and `HEAD`).
