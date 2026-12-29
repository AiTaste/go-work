# AGENTS.md — `go-work` Repository Development Guide

> **Scope**: Applies **only** to maintaining this repository (`AiTaste/go-work`). Do not copy into global user rules.

## 1. Development Method (This Project Only)

1. **Simple / localized tasks — edit directly**:
   - Single-file fixes, small doc tweaks, targeted bug patches, and post-audit remediation loops are executed directly by the active agent without launching full `/go-work` multi-track ceremony.
2. **Complex / multi-file / multi-module tasks — use `/go-work`**:
   - New features, cross-module refactors (`worktree.py` + `jobs.py` + `server.py` + `runner.py` + `skills/go-work/`), or multi-wave release work use `/go-work` vertical slicing, isolated worktrees, and Host-Integrator landing. Workers/micro-rework run only slice-targeted tests and fast static checks, leaving the clean full run and focused synthetic run for verification/landing.
3. **Independent MCP GPT adversarial audit**
   - Require a strict, static, independent `ai-codex` audit for all code, feature, refactor and release work, including direct edits. Only trivial docs-only corrections with no change to contracts, commands, safety, workflow or release content may skip this gate. Review the full diff with `codex_read(kind="review", cwd=...)` (default 1200s, default maximum 1800s). Split Python and Skill/docs passes when needed for complete coverage.
   - Check the v2.1.2 tool contracts in [live v2 schema](skills/go-work/references/mode-a-bridge.md#live-v2-schema) first. Wait for each detached audit and reconcile via `codex_status`. An ask, a launch receipt or incomplete coverage cannot establish GO. Stop on version mismatch or unavailable review.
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

### v2+ Evolution Restraint & Six-Question Pre-Change Gate

`go-work` v2+ already has a strong quality baseline. Keep features, protocol changes
and refactors strictly restrained. Before proposing or implementing any non-trivial
change, explicitly evaluate all six questions. Reject or redesign any change that
compromises quality.

1. **Skill bloat?** Does it grow `SKILL.md` or hot read sets in `references/*.md`? Prefer net-zero or negative byte growth through deduplication.
2. **Cognitive complexity?** Does it add concepts, modes, `run_kind` values, receipt schemas or mental bookkeeping?
3. **Configuration sprawl?** How many config keys, environment variables or flags does it add? Aim for zero.
4. **Quality regression?** Could it weaken security, isolation, digest binding, independent review or acceptance gates? Any weakening is a hard veto.
5. **Development speed?** Does it add mandatory round trips, ceremony or wall-clock latency to routine slices?
6. **Concurrency?** Does it narrow parallelism, serialize independent tracks or increase lock contention?

### Distribution and release

- Keep `gpt-6.1-sol` as the repository's built-in Codex default in `runner.py`, `setup.md`, and READMEs; personal model overrides live only in machine-local configs outside Git.
- Keep `skills/go-work/SKILL.md` concise, within a 15,000-byte budget; each `references/*.md` must stay within 32,000 bytes. Wrap for readability.
- **Distribution supply-chain hygiene** — Keep zero Snyk remote-execution triggers (`http://`, `https://`, `github.com`, `git clone`, `git fetch`, `mcp add`, `ln -sf`, `chmod`, `server.py`, `curl `, `wget `, `pip install`, `npm install`, `npx `) anywhere under `skills/go-work/`.
- Keep `local/` VCS-ignored with zero tracked files; never commit secrets or personal machine state. Preserve git-ignored `local/` and pre-existing `artifacts/` assets during Host Step 0 and cleanup; baseline milestone-created test outputs for owned Scratch GC.
- Maintain a lean, high-signal regression suite across all three platforms. Avoid repetitive micro-permutation tests, prose-wording tests and brittle elapsed-time thresholds.
- For releases, tag Commit 1 (`vX.Y.Z`) with `${GO_WORK_SHA:?...}` in README install/upgrade blocks, then create Commit 2 on `main` pinning Commit 1's exact 40-char hex SHA (keeping `skills/go-work/` and `mcp/ai-bridge-mcp/*.py` byte-identical between tag and `HEAD`).

### Security and acceptance

- Preserve OS sandbox isolation by default. Full-access Hosts require explicit opt-in and `AI_BRIDGE_ALLOW_FULL_ACCESS=1` on the bridge server (the bridge scrubs `AI_BRIDGE_*` except `AI_BRIDGE_DEPTH=1` from child environments). The bridge supplies its own per-job variables separately. Never recurse into the bridge at `AI_BRIDGE_DEPTH=1`. Treat untrusted repos as read-only until explicitly authorized. Never print secrets or private tokens.
- Verify worktree ownership, `allowed_paths`, `candidate_digest` and `content_digest`. Reject path escapes through `..`, symlinks, NTFS junctions and reparse points. Preserve Windows DACL protections including `OWNER RIGHTS`.
- Serialize landing and merged cleanup under `landing-*.lock`. Require `worktree_cleanup(merged_only=True)` for merged bridge candidates. Reserve single-use approvals with a 24h TTL. Never trust Host prose to release reservations or reuse consumed approvals.
- Require explicit authorization for each external action (`push`, `remote-deploy`, `load-test`, `physical-device`, `credentialed`, `remote-read`). Require independent review and independent delta review for medium/high-risk tracks and human final milestone sign-off.
