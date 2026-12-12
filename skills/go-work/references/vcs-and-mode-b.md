# VCS Matrix, Mode A Bridge Cheatsheet & Mode B Native Isolation

Read this reference for SVN workflows, Mode B native worktrees/locks/CLI flags, concurrent multi-session coordination, or exact Mode A bridge wait/resume/review parameters.

## 1. Git vs SVN Command Matrix

Discover root (`git rev-parse --show-toplevel` / `svn info`) and actual target branch dynamically; never assume `main`.

| Operation | Git | SVN |
|---|---|---|
| **Baseline** | `git status -sb && git log -n 6 --oneline --decorate HEAD && git worktree list` | `svn info && svn status && svn log -l 6` |
| **`local/` anti-leak** | `git check-ignore -q local/ && tracked=$(git ls-files local/) && [ -z "$tracked" ]` | `svn propget svn:ignore <repo-root>` contains `local`, zero versioned entries |
| **Parallel isolation** | `git worktree` + disjoint dirs & semantic boundaries | Large-SVN strategies below |
| **Full review surface** | `git status --short`, `git diff <base>` (committed + staged + unstaged), **+ all untracked files** | `svn status`, `svn diff`, **+ all unversioned/added files** |
| **Base drift** | `git -C <repo_root> log --oneline <base_sha>..<target_ref>` | `svn log -r <base_rev>:HEAD` |
| **Host land & cleanup** | Commit per branch, merge into target, joint verify, authorized non-force `push`, merged cleanup per [host-local.md](./host-local.md) §1 | `svn update`, verify `svn status`/`svn diff`, joint verify, `svn commit`/merge, clean extra WCs/clones/snapshots |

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
  - Status exposes `stage`/`stage_progress`/`command_category`; use `*_task_cancel(..., graceful=True, drain_sec=N)` for cooperative drain. For Tier-R signals and rollback see [host-remote.md](./host-remote.md) §3.
- **Micro-rework (`resume_worktree` + `since_snapshot`)**:
  - Reuse an owned idle worktree: `*_task_start(repo_path=..., prompt=..., resume_worktree=..., expected_digest=..., timeout_sec=<worker_timeout_sec>)`. Supply both `resume_worktree` and `expected_digest`; pass configured `worker_timeout_sec` (default `1800s`, max `3600s`); omit `base_ref`, `branch_name`, and `worktree_root`; keep `keep_worktree=true`; never widen manifest `allowed_paths`; run only slice-targeted tests and fast static checks (leave slow full suites for Step 4.5).
  - A narrower `allowed_paths` becomes `resume_allowed_paths`, enforced on incremental `delta_files` (working tree, index, and committed HEAD) via `delta_out_of_scope_files` / `delta_out_of_scope_count`. Require `resume_scope_ok` for narrowed rework; unresolved narrowed-scope violations persist across subsequent resumes (narrowed or unrestricted) until offending bytes are restored. The immutable candidate-level `allowed_paths` still governs full `base_sha..worktree` inspection/approval, so valid initial-round edits outside the narrowed rework slice remain in scope.
  - Save `prior_digest` and pre-resume `snapshot_ref`; final results report `delta_files` (up to 200) and `delta_files_count`.
  - Delta re-review: `*_review` or `*_review_start` with `cwd=...`, `since_snapshot=<snapshot_ref>`, `expected_digest=<new candidate_digest>`. `since_snapshot` excludes `base`, `commit`, and `uncommitted`.
  - Snapshot refs under `refs/ai-bridge-snap/` reject symbolic refs, use zero-OID creation guards, and bind to `snapshot_oids`. For merged bridge cleanup follow [host-local.md](./host-local.md) §1.
- **Detached async review (`*_review_start`)**: read-only review without creating a worktree; default timeout `1200s` (max `1800s`), avoiding the `150s` sync RPC cap without lowering effort. Keep reviews static read-only by default (avoid unrequested heavy test suites) and inspect existing contract tests before flagging intentional behavior as a bug. Uses the same wait/status/cancel tools.

## 3. Mode B Native Worktrees & Concurrent Sessions

Native Git conventions (not bridge APIs). Choose a unique `<session-id>` per standalone session (UTC timestamp + random suffix) and use the canonical lock slugs below (never lossy path/ref sanitization for locks). Resolve `<main-repo-root>` from `git worktree list --porcelain`; all sessions share its `local/` (verify ignored + untracked before writing).

**Canonical lock slug rule (all Mode A / Mode B sessions sharing a repo)**: use ONE primitive: atomic `mkdir <main-repo-root>/local/locks/<slug>.lock` directory locks, atomic `owner` file writes, and verified-owner cleanup. Never mix `flock` and `mkdir` on the same resource. File locks use `<slug> = <canonical-file-slug>`; landing locks use `<slug> = landing-<target-branch-slug>`.

- `<canonical-file-slug>`: lowercase 64-hex SHA-256 of the UTF-8 canonical repo-relative POSIX path. Resolve symlinks against the resolved `<main-repo-root>`, reject paths escaping it, then relativize to that root; use `/` separators, no leading `./` or `/`. Preserve case and exact Unicode bytes; do not hash an alias or absolute path.
- `<target-branch-slug>`: hash only the exact bare branch name (UTF-8, lowercase 64-hex SHA-256). Never strip a `refs/heads/` prefix from a bare branch name. Only callers starting with a fully qualified `refs/heads/<name>` ref strip the single leading `refs/heads/` namespace once before hashing. For example, the full ref `refs/heads/refs/heads/foo` denotes the literal bare branch `refs/heads/foo`. Determine the input type from its source, never by guessing from the prefix. No punctuation substitution, case folding, Unicode normalization, trailing newline, or hash truncation in either algorithm.

Seven exact conformance vectors (`sha256(input.encode("utf-8")).hexdigest()`):

| Vector | Exact canonical input → slug |
|---|---|
| Branch punctuation pair | `feat/a-b` → `e983c6ccfc012b3b8ec014cbb1febeda47b1b591b0e58c83d2d09b22d007b9e1`; `feat-a/b` → `17ba8339476fc7adf75ab313d026297da83bad8ad1f6b5e0b034561d1612194a` |
| Branch underscore pair | `feat_a` → `a40a705023ad225eefb6413f0ec883db9ef14559244572fd2c7dc82254c28b8b`; `feat-a` → `f4ff5ff42e0723a628061d14b84a4ffc92950b9a74e94b6cf384a71b568b0f3d` |
| Bare branch pair | `foo` → `2c26b46b68ffc68ff99b453c1d30413413422d706483bfa0f98a5e886266e7ae` and `refs/heads/foo` → `c86b97391a6ad5cecee334e580f90c43befec37ef04c5f474d0a2d5f0818938b` |
| File path | `local/master-handoff-20261211.md` → `f26648a5ac6be399e8d98e0c60bf200ba1753da07e30e05d3899a5030aee0e7a` |

Zero-dependency one-line command (POSIX shell + Python standard library; supply the exact canonical input above):

```sh
python3 -c 'import hashlib,sys; print(hashlib.sha256(sys.argv[1].encode()).hexdigest())' "<canonical-input>"
```

Each branch pair yields distinct slugs. A symlink alias resolving to `<main-repo-root>/local/master-handoff-20261211.md` must normalize to the file input above and produce its same slug.

- **Path & ownership sidecar**: create worktrees at `local/worktrees.native/<session-id>/<track>` on branch `go-work/<session-id>/<track>` (or `go-work/<topic>/<session-id>/<track>`). Never reuse another session's path or branch. Write a sibling sidecar `local/worktrees.native/<session-id>/<track>.owner.json` outside its source tree before dispatch:
  ```json
  { "session_id": "<id>", "track": "<track>", "branch": "go-work/<id>/<track>", "base_sha": "<sha>", "created_at": "<ISO-8601 UTC>" }
  ```
  Record path, sidecar, branch, and base in Table 4. Cross-check sidecar against `git worktree list --porcelain`, checked-out branch, and base ancestry before mutating; mismatch/missing owner → stop, preserve workspace, ask owner/human.
- **Separate local state**: use topic-keyed `local/` files ([handoff-and-tables.md](./handoff-and-tables.md) §1); include `<session-id>` in `<topic>` if concurrent sessions share a topic.
- **Shared-file updates**: create `local/locks/`, acquire `mkdir <main-repo-root>/local/locks/<canonical-file-slug>.lock` atomically, then atomically write its `owner` file containing `owner_token=<token>` (unique ownership token, alongside session/PID/time metadata lines, or a single bare `<token>` line, via temp file + rename inside the acquired directory).
  - Under lock: re-read latest file, update only owned rows/keys, atomically replace, and release in trap/finally only after verifying the `owner` token still matches this acquisition. Wait/pause on contention; clear stale locks only after proving owner inactive or with human confirmation. Applies to handoffs, criteria, retro counters, and shared Tables 2–3.
- **Shared target landing**: every Mode A Host and Mode B CLI uses `<main-repo-root>/local/locks/landing-<target-branch-slug>.lock` and checkout ownership checks ([host-local.md](./host-local.md) §1). Never switch/reset another session's target checkout.
- **Native discard cleanup**: only after track is terminal, edits/logs/receipts carried over, and `.owner.json` + worktree identity verified, run `git worktree remove <path> && git branch -D <branch>` (no `--force` on dirty work; preserve/resolve first), then remove matching sidecar. Keep unmerged GO candidates for Host; merged candidates use `git branch -d <branch>` after the same checks. Never run parallel cleanup during landing.

## 4. Mode B CLI Capabilities & Flag Notes

Use only capabilities actually exposed by the installed CLI/session. Without native subagents, run tracks sequentially in owned worktrees; a self-check is never an independent review (if no fresh read-only reviewer exists for a risk-triggered track, use [setup.md](./setup.md) §4 review fallback).

| CLI | Native subagents | Native review | Flag notes |
|---|---|---|---|
| `codex` | Native agent tools when enabled | `codex review` or fresh read-only review agent | Bind to fixed base and include untracked files explicitly. Wrappers/temp MCP configs must pass `-c mcp_servers={}` before overrides to avoid merging `~/.codex/config.toml`. |
| `claude` | Agent/subagent tool when available | Fresh read-only review subagent (do not assume `claude review`) | Put `--` before prompt when using `--allowedTools`: `claude --allowedTools ... -- <prompt>`. |
| `agy` | Native `invoke_subagent` when exposed | Fresh read-only subagent review (no dedicated CLI review) | Effort-suffixed model IDs (e.g. `gemini-4-neon-high`) must match `--effort` (the bridge rewrites known family suffixes to match `--effort` and passes both); never combine a mismatched suffix with `--effort`. `--settings` rejects `"mcpServers": {}`; use `permissions.deny: ["mcp(*)"]`. |
| `opencode` | Task/subagent support when available | Fresh agent configured read-only (no dedicated CLI review) | Enforce read-only agent permissions with `external_directory: 'deny'` (fail closed; never relax by default). OpenCode 2.5.1 Mode B cross-worktree access to shared `<main-repo-root>/local/` needs explicit directory allow rules or permission prompts may time out. |

For OpenCode cross-repo read-only reviews, embed non-sensitive excerpts/hashes inside `cwd` or delegate to an authorized reviewer/Leader; log unverified external refs. Any Mode B shared-directory allow rules require explicit authorization and must not silently relax the read-only external-directory boundary.
