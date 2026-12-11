# VCS Matrix, Mode A Bridge Cheatsheet & Mode B Native Isolation

Read this reference for SVN workflows, Mode B native worktrees/locks/CLI flags, concurrent multi-session coordination, or exact Mode A bridge wait/resume/review parameters.

## 1. Git vs SVN Command Matrix

Discover root (`git rev-parse --show-toplevel` / `svn info`) and actual target branch dynamically; never assume `main`.

| Operation | Git | SVN |
|---|---|---|
| **Baseline** | `git status -sb && git log -n 6 --oneline --decorate HEAD && git worktree list` | `svn info && svn status && svn log -l 6` |
| **`local/` anti-leak** | `git check-ignore -q local/ && [ -z "$(git ls-files local/)" ]` | `svn propget svn:ignore <repo-root>` contains `local`, zero versioned entries |
| **Parallel isolation** | `git worktree` + disjoint dirs & semantic boundaries | Large-SVN strategies below |
| **Full review surface** | `git status --short`, `git diff <base>` (committed + staged + unstaged), **+ all untracked files** | `svn status`, `svn diff`, **+ all unversioned/added files** |
| **Base drift** | `git -C <repo_root> log --oneline <base_sha>..<target_ref>` | `svn log -r <base_rev>:HEAD` |
| **Host land & cleanup** | Commit per branch, merge into target, joint verify, non-force `push`, remove merged worktrees/branches | `svn update`, verify `svn status`/`svn diff`, joint verify, `svn commit`/merge, clean extra WCs/clones/snapshots |

### Large-SVN Parallel Isolation (`svn_isolation`)

Never full-copy large repos; select by OS/FS:
- **Snapshot / CoW clone**: Linux ZFS `zfs snapshot` + `zfs clone` or Btrfs subvolume snapshot (O(1), ~0 disk); macOS APFS `cp -c -R`; XFS `cp --reflink=always -a` (never `--reflink=auto` on ext4).
- **Single WC + disjoint dirs (`single-wc`)**: Workers edit files and build to isolated outputs only; serialize `svn add/rm/mv/propset` (avoid `.svn/wc.db` locks); group diffs/commits via `svn changelist <track>`.
- **Sparse checkout (`sparse`)**: `svn checkout --depth empty` + needed subtrees only.

## 2. Mode A Bridge Execution Cheatsheet

- **Waiting (`ai-bridge-wait`)**: primary wait for Workers and Step 4.5 is background shell `ai-bridge-wait --job-id <id...> --mode any|all --timeout-sec ...` (zero-token <1s wakeup).
  - Exit `0`: wait condition met (including `unsettled`, `corrupt`, or `needs_reconcile`—does **not** imply success). Exit `124`: timeout. Exit `2`: invalid input or missing/unreadable receipt.
  - Always call `*_task_status(job_id, wait_sec=0)` once per completed ID to reconcile (especially `needs_reconcile`) and read compact results; never clean up unsettled/unknown jobs.
  - Fallback when unavailable: `*_task_status(job_id, wait_sec=90..120)`. Never read/cat/grep raw undocumented files under `~/.local/state/ai-bridge-mcp/`.
  - Status exposes `stage`/`stage_progress`/`command_category`; graceful cancel (`*_task_cancel(..., graceful=True, drain_sec=N)`) is specified in [host-integrator.md](./host-integrator.md) §1.9.
- **Micro-rework (`resume_worktree` + `since_snapshot`)**:
  - Reuse an owned idle worktree: `*_task_start(repo_path=..., prompt=..., resume_worktree=..., expected_digest=...)`. Supply both `resume_worktree` and `expected_digest`; omit `base_ref`, `branch_name`, and `worktree_root`; keep `keep_worktree=true`; never widen manifest `allowed_paths`.
  - Save `prior_digest` and pre-resume `snapshot_ref`; final results report `delta_files` (up to 200) and `delta_files_count`.
  - Delta re-review: `*_review` or `*_review_start` with `cwd=...`, `since_snapshot=<snapshot_ref>`, `expected_digest=<new candidate_digest>`. `since_snapshot` excludes `base`, `commit`, and `uncommitted`.
  - Snapshot refs under `refs/ai-bridge-snap/` reject symbolic refs, use zero-OID creation guards, and are removed automatically by `worktree_cleanup`.
- **Detached async review (`*_review_start`)**: read-only review without creating a worktree; default timeout `600s` (max `900s`), avoiding the `150s` sync RPC cap without lowering effort. Uses the same wait/status/cancel tools.

## 3. Mode B Native Worktrees & Concurrent Sessions

Native Git conventions (not bridge APIs). Choose a unique `<session-id>` per standalone session (UTC timestamp + random suffix) and sanitize path/ref slugs. Resolve `<main-repo-root>` from `git worktree list --porcelain`; all sessions share its `local/` (verify ignored + untracked before writing).

- **Path & ownership sidecar**: create worktrees at `local/worktrees.native/<session-id>/<track>` on branch `go-work/<session-id>/<track>` (or `go-work/<topic>/<session-id>/<track>`). Never reuse another session's path or branch. Write a sibling sidecar `local/worktrees.native/<session-id>/<track>.owner.json` outside its source tree before dispatch:
  ```json
  { "session_id": "<id>", "track": "<track>", "branch": "go-work/<id>/<track>", "base_sha": "<sha>", "created_at": "<ISO-8601 UTC>" }
  ```
  Record path, sidecar, branch, and base in Table 4. Cross-check sidecar against `git worktree list --porcelain`, checked-out branch, and base ancestry before mutating; mismatch/missing owner → stop, preserve workspace, ask owner/human.
- **Separate local state**: use topic-keyed `local/` files ([handoff-and-tables.md](./handoff-and-tables.md) §1); include `<session-id>` in `<topic>` if concurrent sessions share a topic.
- **Shared-file updates**: create `local/locks/`, acquire `mkdir <main-repo-root>/local/locks/<canonical-file-slug>.lock` atomically (or `flock`) with session/PID/time owner info. Under lock: re-read latest file, update only owned rows/keys, atomically replace, and release only your own lock in trap/finally. Wait/pause on contention; clear stale locks only after proving owner inactive or with human confirmation. Applies to handoffs, criteria, retro counters, and shared Tables 2–3.
- **Shared target landing**: every Mode A Host and Mode B CLI uses `<main-repo-root>/local/locks/landing-<target-branch-slug>.lock` and checkout ownership checks ([host-integrator.md](./host-integrator.md) §1.2). Never switch/reset another session's target checkout.
- **Native discard cleanup**: only after track is terminal, edits/logs/receipts carried over, and `.owner.json` + worktree identity verified, run `git worktree remove <path> && git branch -D <branch>` (no `--force` on dirty work; preserve/resolve first), then remove matching sidecar. Keep unmerged GO candidates for Host; merged candidates use `git branch -d <branch>` after the same checks. Never clean under landing mutex.

## 4. Mode B CLI Capabilities & Flag Notes

Use only capabilities actually exposed by the installed CLI/session. Without native subagents, run tracks sequentially in owned worktrees; a self-check is never an independent review (if no fresh read-only reviewer exists for a risk-triggered track, use [setup.md](./setup.md) §4 review fallback).

| CLI | Native subagents | Native review | Flag notes |
|---|---|---|---|
| `codex` | Native agent tools when enabled | `codex review` or fresh read-only review agent | Bind to fixed base and include untracked files explicitly; check installed flags. |
| `claude` | Agent/subagent tool when available | Fresh read-only review subagent (do not assume `claude review`) | Put `--` before prompt when using `--allowedTools`: `claude --allowedTools ... -- <prompt>`. |
| `agy` | Native `invoke_subagent` when exposed | Fresh read-only subagent review (no dedicated CLI review) | `--model gemini-4-neon-high` conflicts with separate `--effort`; pick one, never mix. |
| `opencode` | Task/subagent support when available | Fresh agent configured read-only (no dedicated CLI review) | Enforce read-only agent permissions; register optional MCP bridges manually per the `AiTaste/go-work` repository's `mcp/ai-bridge-mcp/README.md`. |
