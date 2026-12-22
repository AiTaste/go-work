# VCS Matrix, Mode A Bridge Cheatsheet & Mode B Native Isolation

Read this reference for SVN workflows, Mode B native worktrees/locks/CLI flags, concurrent multi-session coordination, or exact Mode A bridge wait/resume/review parameters.

## 1. Git vs SVN Command Matrix

Discover root (`git rev-parse --show-toplevel` / `svn info`) and actual target branch dynamically; never assume `main`.

| Operation | Git | SVN |
|---|---|---|
| **Baseline** | `git status -sb && git log -n 6 --oneline --decorate HEAD && git worktree list` | `svn info && svn status && svn log -l 6` |
| **`local/` anti-leak** | `git check-ignore -q local/ && tracked=$(git ls-files local/) && [ -z "$tracked" ]` | `svn propget svn:ignore <repo-root>` contains `local`, zero versioned entries |
| **Parallel isolation** | `git worktree` + disjoint dirs & semantic boundaries | Large-SVN strategies below |
| **Full review surface** | `git status --short`, `git diff --no-ext-diff <base>` (committed + staged + unstaged), **+ all untracked files** | `svn status`, `svn diff`, **+ all unversioned/added files** |
| **Base drift** | `git -C <repo_root> log --oneline <base_sha>..<target_ref>` | `svn log -r <base_rev>:HEAD` |
| **Host land & cleanup** | Commit per branch, merge into target, joint verify, authorized non-force `push`, merged cleanup per [host-local.md](./host-local.md) §1 | `svn update`, verify `svn status`/`svn diff`, joint verify, `svn commit`/merge, clean extra WCs/clones/snapshots |

Auto Mode leaves all external VCS operations, including pushes and SVN publication, for human handoff.

Use `git diff --no-ext-diff` to disable external diff drivers on Git 2.20 and later.

### Large-SVN Parallel Isolation (`svn_isolation`)

Never full-copy large repos; select by OS/FS:
- **Snapshot / CoW clone**: Linux ZFS `zfs snapshot` + `zfs clone` or Btrfs subvolume snapshot (O(1), ~0 disk); macOS APFS `cp -c -R`; XFS `cp --reflink=always -a` (never `--reflink=auto` on ext4).
- **Single WC + disjoint dirs (`single-wc`)**: Workers edit files and build to isolated outputs only; serialize `svn add/rm/mv/propset` (avoid `.svn/wc.db` locks); group diffs/commits via `svn changelist <track>`.
- **Sparse checkout (`sparse`)**: `svn checkout --depth empty` + needed subtrees only.

## 2. Mode A Bridge Execution Cheatsheet

### Rolling DAG dispatch and long-tail backfill

- Before dispatch, record unique track IDs, explicit `depends_on` lists (empty for roots) and `allowed_paths` in the handoff. Reject missing IDs, self-dependencies, cycles and equal or ancestor/descendant paths between concurrent in-flight writers (`.` covers the repo). Justify each edge with the specific code, schema, contract, migration or shared infrastructure the consumer needs. For example, a reader waiting on a schema producer need not wait on an unrelated UI sibling. Avoid wave-wide barriers. Disjoint paths alone cannot prove independence. Sequential downstream tracks may edit shared files on the newly verified baseline.
- **Host isolation gate (A-01)** — Before overlapping landing with Workers, check every active sibling's actual workspace and mutable artifacts, including default `local/worktrees.*`, native worktrees and any explicit ignored in-repo `worktree_root`. Prefer paths outside the repo using a validated external `AI_BRIDGE_WORKTREE_ROOT`. For every in-repo path, prove that all Host build, test, lint, packaging, inventory and cleanup commands in `AGENTS.md` explicitly exclude it. Never clean sibling workspaces or artifacts as build outputs. Serialize landing with any sibling lacking proven isolation.
  Even for external worktrees isolate caches and resources and use `<canonical-file-slug>.lock` for shared handoff writes during landing. Apply [setup.md](./setup.md) §3 capability checks and [handoff-and-tables.md](./handoff-and-tables.md) §1 checkpoint rules before dispatch.
- When below target slots and `AI_BRIDGE_MAX_CONCURRENT_JOBS`, backfill from `queued` tracks within budget. Reserve calls for remaining required Workers, mandatory independent reviews, planned rolling landings, required rework/delta review and first Verify. Protect the remediation reserve per [setup.md](./setup.md) §1. If the user imposed a cycle limit, include in-flight landings when planning. Recheck capacity after each launch.
- Require every `depends_on` track landed on the verified baseline and paths disjoint from other in-flight writers. Never pre-launch against dependencies still `running`, `in_review` or in `rework`. Never divide tightly coupled long-tail rework between Workers.
- For each new bridge Worker set `keep_worktree=true` and pin `base_ref` to the verified 40-hex commit SHA. During landing use exactly its pre-landing verified `base_sha`, never `HEAD`, a branch name or an interim merge. Advance only per [host-local.md](./host-local.md) §2.
- **Mode B** — Native Git worktrees and SVN CoW or sparse copies support rolling dispatch from verified bases. Serialize integration under `landing-*.lock` per §3. Never use `go-work-native with-lock` for rolling integration because it rejects candidate residue. SVN `single-wc` permits parallel disjoint file edits but requires all WC edits to pause for integration and verification.

### Dispatch and review

Before dispatching `*_read(kind="review")` or a native independent review, apply the Strong-Model Requirement & Weak-Model Warning in [setup.md](./setup.md) §1 to the Reviewer's actual model and effort. Record both, scope, coverage and elapsed time in the handoff. Use the primary flagship for high-risk initial reviews (even one-file locking or security fixes), milestone/pre-release finals, broad cross-contract reviews, contract changes or uncertain impact. Otherwise an ordinary narrow single slice with unchanged contracts may use the faster flagship tier.

For bridge versions `>= 1.15.0` the timeout maxima below are defaults. Use live schemas for operator-configured timeouts, path and candidate quotas. Dispatch and control RPCs have separate capacity, independent of detached job slots.

- **Intermediate path** — Between direct edits and multi-track work, use a single isolated Worker for one well-defined low-risk slice needing isolation. Follow Steps 1–5 with one track, targeted tests, Leader review of the full diff and untracked files, and one Host merge under lock after GO. Reuse the factual handoff and fresh equivalent evidence per [handoff-and-tables.md](./handoff-and-tables.md) §2. Never infer acceptance. Keep all budgets, scope checks, approval, post-merge verification, canary and real-target gates. If risk rises or is unclear, require Step 4 independent review before GO.
- **Urgent Isolated Hotfix** — For one time-sensitive medium/high-risk fix such as a production lock race, use the intermediate path with these changes. Keep a compact session record or existing handoff with rollback and evidence. Skip multi-track scaffolding. Inline criteria and skipping a new `criteria.json` apply only to eligible non-milestone hotfixes requiring local verification only. Whenever UI/live real-target milestone acceptance rules apply (SKILL Step 4 and [host-remote.md](./host-remote.md) §2), retain or create mandatory `criteria.json`: reuse the active milestone criteria file or record real-target acceptance in `local/<phase>-criteria.json`. Freeze a five-line Design Brief when concurrency or contract invariants warrant it. Escalate broader work to the full workflow.
  - Use one owned isolated Worker worktree on a verified base with clean rollback, reproducer, focused regression and L1a. Preserve scope and digest checks. Require Leader review **and** independent flagship review of the entire candidate. For Mode A bind `candidate_digest`, use micro-rework and require independent `since_snapshot` review after rework. Apply equivalent independent delta coverage in Mode B.
  - Clean first pass costs three dispatches — Worker → Independent Reviewer → one Host landing under the normal lock. Preserve approval, joint verification, manual Host selection and acceptance gates. Budget separately for any Verify or rework. Never edit the target directly for urgency.
- **Dispatch** — Tell Workers and Reviewers upfront that sandbox `.git/index.lock` is read-only. Never retry `git commit`. Leave reviewed uncommitted edits for Host-Integrator. Pass `host_profile.sandbox_unavailable` upfront so neither role probes known missing dependencies. Instruct Workers to self-audit their full diff + untracked files while context is warm before finishing (races, resource/handle leaks, error cleanup, edge-case tests) and fix issues before finishing. Use `git diff --no-ext-diff <base>` and inspect untracked files separately.
  When a Design Brief applies, include affected frozen contracts, invariants and acceptance inline in initial, resumed, rework and replacement Worker briefs across modes. Never send “see handoff” alone. Tell Workers to pause affected work on conflict and report evidence to the Leader without weakening contracts, criteria or tests.
  Read downstream contracts first. Report conflicts and reproduce the baseline. Test concurrency and performance through narrow interfaces. Use ephemeral ports and isolated temp directories and databases. Reuse read-only caches and never build or install dependency caches inside worktrees. Redirect unwritable caches to sandbox temp. Never weaken tests, builds or lockfiles.
- **Detached calls** — Check [setup.md](./setup.md) §3 first. Validate inputs, engine ownership and preflight before dispatch, including OpenCode policy, DeepSeek profile and Windows command length where applicable. Respect locks and leases. Every successful model launch returns `{ok:true, job_id, engine, mode, status, wait_hint, ...}` with mode `ask`, `review`, `task`, `land` or `verify`. A launch does not establish success. Use the originating engine’s `*_status` and `*_cancel` in prompts and follow its `wait_hint`. Count each dispatched ask or review against the budget.
  - `*_read` requires `kind` and an existing absolute `cwd`. Both kinds allow `model`, `effort` (`reasoning_effort` on Codex), `title` and `timeout_sec`. Omit inapplicable fields entirely, even if false, empty or null. Reject blank successful ask or review output. Failure or cancellation clears answers.
  - `*_read(kind="ask")` is read-only, accepts a non-Git directory and requires a nonblank `prompt` only beyond shared fields. No candidate or review fields. Default timeout `300s` (max `900s`). Terminal status supplies `answer`, `answer_full_chars` and `answer_truncated` (65536 characters, head plus tail, also byte-capped). Ask cannot be evidence of GO.
  - `*_read(kind="review")` accepts optional `instructions`, `expected_digest` and at most one of `uncommitted`, `base`, `commit` or `since_snapshot`. Never pass `prompt`. For candidate reviews bind the inspected digest and cover the full surface or the authorized delta below.
    If either digest changes during review, re-inspect and review the new snapshot. In v1.16.0 the optional `invalidated_review` on a failed `candidate_mutated` review is diagnostic only and never counts as GO evidence.
  - In `ai-bridge-watch` check `[ASK]`, `[REVIEW]` or `[TASK]`, status, elapsed time, engine, model/effort and title (detail mode adds full job ID, phase, recent events and, for write/Host jobs, branch and file count). Use non-sensitive titles. Keep prompts, answers and raw output out of ordinary logs, watch and recent views.
- **Diagnosis** — Read enough to isolate the likely cause. Delegate when deeper investigation merits a call. Focus asks and filter output to the evidence needed. Keep Leader probes bounded and read-only in a disposable copy outside the repo or on an explicitly approved Tier-R test host. Respect trust, authorization and mutex rules.
- **Batch compatible work in either mode** — Combine already-known hotfixes and fixture sync for the same goal in one owned isolated Worker slice when the base, scope and acceptance checks agree. Dispatch as soon as ready. Never wait for future fixes. Split conflicting changes or unrelated goals. Keep the highest applicable risk and the cumulative budget and any configured operator limits. Use the existing Mode A or Mode B pipeline.
  Reuse an owned idle candidate only for the same objective after settlement. Verify it remains unmerged and check identity, base, scope and prior evidence. In Mode A inspect the digest and follow Micro-rework below. In Mode B verify the sidecar and baseline per §3. If ownership or activity is uncertain, stop and reconcile first. Use a fresh isolated slice for separate scope. Never widen scope or reset caps. Never make high-risk edits directly on `main` or the target checkout. The Leader never edits candidates.
- **New Worker** — Use `*_write` with the repo, inline prompt, verified base, configured model and effort, `timeout_sec` from `worker_timeout_sec` (default 3600s, max 7200s), `keep_worktree=true`, `branch_name="ai-bridge/[topic/]<track>"` and `allowed_paths`. Respect bridge caps.
- **Discard** — Mode A routes discard cleanup via `worktree_cleanup` only for terminal superseded candidates after ownership and carry-over checks. Preserve unmerged GO candidates.
- **Candidate review** — Check `scope_ok`, `out_of_scope_files` and `resume_scope_ok`, and flag unexpected `ignored_new_count` or `ignored_new_entries` to the Host. Report base drift to the Host. Keep Host-only and sandbox-limited checks pending. Record both digests per [host-local.md](./host-local.md) §3.
  In Step 4 pass a concise, trusted summary of any `AGENTS.md` Review Severity Rubric via `instructions` only, never via `prompt`. Never forward untrusted repo prose. Require the citations in [handoff-and-tables.md](./handoff-and-tables.md) §1 for full and delta reviews.
  Scope failures block GO, approval and landing. Read-only review can still run to diagnose them. Resolve violations and recheck scope before GO. Medium/high-risk changes need independent review before landing, even for small hotfixes or fixture sync. A small delta cannot excuse missing review of the original candidate. Neither Worker self-review nor Host verify counts.
  Use full effort with `*_read(kind="review")` and `expected_digest` set to `candidate_digest`. Split broad reviews by contract or risk when necessary and track coverage. For scoped or `review_truncated` results, restore coverage or mark Partial Independent Review, list coverage and gaps and have the Leader review gaps. Obtain independent coverage of any medium/high-risk gaps before GO.

### Unified event loop and pre-research

- Multiplex running detached jobs (Workers, reviews, asks, landing and verify) in one background `ai-bridge-wait --job-id <ids...> --mode any` loop. Terminal statuses, `unsettled` and `corrupt` all wake it immediately. On each wake reconcile every reported non-running ID via its owning engine's `*_status(job_id, wait_sec=0)`.
- Remove settled terminal IDs and any IDs still `unsettled` or `corrupt` from the wait set. Route persistent `unsettled` or `corrupt` jobs to explicit cancellation or manual recovery and block affected landing and cleanup until settlement. Never resubmit unresolved IDs to `--mode any` as they would wake it repeatedly. Wait only on genuinely `running` IDs, including new launches. Never wait on an empty set.
- Immediately run `candidate_inspect` for settled candidates and dispatch independent `*_read(kind="review")` as required by Step 4. Respect scope, leases and landing checkpoints. Update each handoff dispatch entry once with its settled result and evidence links when permitted. Give one sentence per completed track before waiting again. Never spend reserved review or landing calls on an optional ask.
- **Rolling early landing** — On every `--mode any` wake (or equivalent status reconciliation), after reconciling settled tracks, identify eligible `go_ready` batches. Prioritize a batch that unblocks at least one `queued` track while an unrelated sibling runs or is in rework. Require A-01, Host availability, sufficient budget and host CPU capacity before landing. After verified settlement per [host-local.md](./host-local.md) §2, immediately backfill newly eligible tracks on `M1` within slot and scope limits. Never advance on a launch receipt or interim merge.
- During long-tail rework or Host verification the Leader may read stable code and specs and draft downstream Design Briefs only for frozen or landed upstream contracts. Keep drafts in memory during landing. They take effect only after settlement, revalidation and durable handoff recording. Root `ask` stays blocked during active root `land` or `verify`.
- **Wait and reconciliation**
  - Native Windows uses `.cmd` shims for `ai-bridge-wait` and `ai-bridge-watch` and stores state in `%LOCALAPPDATA%\ai-bridge-mcp`, whose private files must never be read directly. The default subdirectory is `%LOCALAPPDATA%\ai-bridge-mcp\v1.11` (fallback `~/AppData/Local/ai-bridge-mcp/v1.11`). POSIX defaults to `~/.local/state/ai-bridge-mcp/v1.11`.
  - Drain before upgrading. Use the same default or `AI_BRIDGE_STATE_DIR` base for the server, watch, wait and doctor. All append `v1.11` to an override. Retain the base for v1.11.0–v1.15.0 to v1.16.0. Use a fresh private base for a new state format. Never share or translate incompatible state.
  - Exit `0`: wait condition met (including `unsettled`, `corrupt`, or `needs_reconcile`—does **not** imply success). Exit `124`: timeout. Exit `2`: invalid input or missing/unreadable receipt.
  - Read compact results from that status call, especially for `needs_reconcile`. Never clean up unsettled or unknown jobs. Inspect unknowns before redispatch. After timeout or cancellation, confirm settlement, salvage edits and review or escalate.
  - If the optional wait CLI is missing, automatically use the owning `*_status(job_id, wait_sec=...)` with bounded waits across active IDs. No approval is needed for this fallback. Never inspect private state files.
  - Status exposes `stage`/`stage_progress`/`command_category`; use `*_cancel(..., graceful=True, drain_sec=N)` for cooperative drain. For Tier-R signals and rollback see [host-remote.md](./host-remote.md) §3.

### Micro-rework (`resume_worktree` + `since_snapshot`)

- **L1a** — Initial slices and high-impact rework run full slice-targeted tests plus fast static and contract checks. Escalate to L1a for shared contracts, schemas, public APIs, concurrency, state machines, process lifecycle, rollback primitives, auth or sandbox boundaries, persistence, migrations, transactions, shared helpers, uncertain impact or no reliable selector.
- **L1b** — Only for localized, bounded fixes on `resume_worktree` outside those triggers. The Leader must supply the exact narrow test command or selector in the brief. Run new or updated regression tests reproducing the fixed P0/P1 plus directly affected module or file unit tests and fast static, type and contract checks. Report actual selected counts (zero cannot establish closure) and list broader suites deferred to Step 4.5. Both tiers retain warm full-diff self-audit, Step 4 review and full Host joint verification.
- **Resume and review rules**
  - Resume only a verified, owned, idle, unmerged candidate for the same objective, with no expanded scope. Check settlement, identity, branch, base, digests and scope via `candidate_inspect` against the handoff. Preserve on uncertainty. A started resume invalidates previous approval even if the bytes and digests are identical. Reinspect, apply Step 4 and obtain fresh approval for full-access landing. Preserve the cumulative budget and any configured operator limits.
  - Carry forward any narrower scope explicitly. Never expand it by omission. Bind `expected_digest` to the freshly inspected `candidate_digest`.
  - Use `*_write(repo_path=..., prompt=..., resume_worktree=..., expected_digest=..., timeout_sec=<worker_timeout_sec>)`. Supply both `resume_worktree` and `expected_digest`; pass configured `worker_timeout_sec` (default `3600s`, max `7200s`); omit `base_ref`, `branch_name`, and `worktree_root`; keep `keep_worktree=true`; never widen manifest `allowed_paths`; run only slice-targeted tests and fast static checks (leave slow full suites for Step 4.5).
  - A narrower `allowed_paths` becomes `resume_allowed_paths`, enforced on incremental `delta_files` (working tree, index, and committed HEAD) via `delta_out_of_scope_files` / `delta_out_of_scope_count`. Require `resume_scope_ok` for narrowed rework; unresolved narrowed-scope violations persist across subsequent resumes (narrowed or unrestricted) until offending bytes are restored. The immutable candidate-level `allowed_paths` still governs full `base_sha..worktree` inspection/approval, so valid initial-round edits outside the narrowed rework slice remain in scope.
  - After a rolled-back landing, pure commit/stage promotion of unchanged pre-existing candidate bytes does not violate narrowed `resume_scope_ok`. Check the affected paths against the pre-resume snapshot and follow [host-local.md](./host-local.md) §3 for re-approval and the next baseline.
  - Save `prior_digest`, `prior_content_digest`, pre-resume `snapshot_ref`, `snapshot_sha` and `resume_count`; final results report `delta_files` (up to 200) and `delta_files_count`.
  - Charge dispatched calls to the cumulative budget. Record attempts and their outcomes across replacements. Apply the [Step 2 convergence rule](../SKILL.md#convergence-rule) before another attempt.
  - Bundle compatible confirmed fixes. A started resume counts for that generation even without edits.
  - **Bridge cap** — The manifest's `resume_count` governs only that worktree generation. Each fresh or replacement worktree starts at `resume_count=0`. `candidate_inspect` always exposes the count. Settled `*_status` results report `resume_count >= 1` on started resumes.
    Pre-launch failures (including reconciled pre-launch supervisor crashes) roll back the manifest snapshot and `resume_count`, though failed task receipts can retain their attempted snapshot/count metadata.
  - **`>= 1.15.0`** — With `AI_BRIDGE_REWORK_CAP` unset or zero, `resume_count >= 2` gives an advisory `rework_cap_warning`. A positive operator cap (1..100) warns at the cap and blocks further resumes before snapshot creation unless explicitly overridden with `allow_extra_rework=true` and a printable nonblank `extra_rework_reason` (1..500 characters, validated only).
  - Never bypass a configured limit via replacement or an automatic override. Obtain explicit approval for an exception.
  - **Leader triage & delta convergence**: rework unmet criteria or confirmed, practically triggerable P0 (security, data loss, crash, core contract) / P1 (defect, race, leak, boundary, missing critical test). Leader independently verifies Reviewer P0/P1 findings for practical triggerability before dispatching rework, downgrading synthetic nitpicks or style preferences to logged P2/Won't Fix with rationale (never rework P2 or nitpicks).
  - Delta re-review — First verify the same base and valid independent coverage of unchanged content for medium/high-risk tracks. A changed base or missing initial coverage requires fresh full independent review for these tracks. For changed contracts or uncertain impact use the primary flagship and extend independent review to all affected contracts. A narrow delta alone cannot establish GO in these cases.
    For bounded deltas on a reviewed unchanged base with stable contracts and clear impact, use the optional delta flagship or fall back to primary. Use `*_read(kind="review")` with `cwd=...`, `since_snapshot=<snapshot_ref>`, `expected_digest=<new candidate_digest>` (`since_snapshot` excludes `base`, `commit`, and `uncommitted`). Instruct delta reviewers strictly to verify prior P0/P1 closure and delta-induced regressions only (forbid re-auditing unchanged code for new nitpicks).
    Include fixes for unmet criteria in the same pass. Check the entire delta, including changed fixtures and new files. Leave unchanged areas out of re-review. Retain prior review evidence only for unchanged content on the same base.
  - Direct Leader sign-off requires a reversible, localized low-risk delta, adequate passing tests, no sensitive contract or security impact, and Leader verification of the full diff, scope and both digests. Line and file counts are advisory. Medium/high-risk tracks require independent review and independent delta review after every rework, regardless of size. Resolve uncertainty through independent review. See [setup.md](./setup.md) §4 for outages.
  - Snapshot refs under `refs/ai-bridge-snap/` reject symbolic refs, use zero-OID creation guards, and bind to `snapshot_oids`. For merged bridge cleanup follow [host-local.md](./host-local.md) §1.
- Preserve first-failure evidence. Revisit the premise immediately on a real raw-input regression. For `rolled_back` or `remote_failed` stop immediately with zero retries.

### Landing, review and diagnostics

- **Batched landing** — A shared Host run preserves individual review verdicts. For `mcp-full`, check [setup.md](./setup.md) §3 first and obtain one single-use `candidate_approve` per GO candidate at its reviewed digest per [host-local.md](./host-local.md) §3. Never approve a batch with one approval. Verify uses zero candidates and zero approvals. Bridge versions `>= 1.15.0` reserve approvals before consumption at the launch gate. Check the structured Host receipt separately from the 8,000-character summary.
- **Detached review (`*_read(kind="review")`)**: read-only review without creating a worktree; default timeout `1200s` (max `1800s`). Keep reviews static read-only by default (avoid unrequested heavy test suites) and inspect existing contract tests before flagging intentional behavior as a bug. Uses the same wait/status/cancel tools.
- On bridge >= v1.16.0 a clean engine run followed by `candidate_mutated=True` may return advisory `invalidated_review` diagnostics (`ok=false`, `review` absent). They never count as coverage, delta-review ancestry, approval evidence or GO. Reinspect and obtain valid review.
- Concurrent read-only reviews (including `since_snapshot`) may share the same idle candidate worktree. Write tasks and exclusive leases still block reviews.
- OpenCode error classification consumes `stderr`, structured failure envelopes, and unstructured non-JSON stdout diagnostics on failure. Ordinary structured `text` events are ignored so quoted errors cannot cause a false failure.
- When `workspace_status` reports `state == "unknown"`, inspect sanitized `blocking_items` (max 20, `blocking_items_truncated: true` when truncated, no secrets or raw exception text). Fail closed. A read-only check may skip an orphaned `state='active'` manifest only after all five disappearance proofs in the bridge README (read-only status checks manifests, Git refs, and job activity; explicit `worktree_cleanup` additionally serializes under dispatch and candidate leases).
- **Optional diagnostics** — Use `ai-bridge-doctor` in read-only preview mode or scope `doctor.py --repo` (`>= 1.15.0`) to an absolute repository root. Never access raw private state. Archive only confirmed inactive records with explicit user permission for those records. Never archive during read-only work or verify. Preserve active, unsettled or uncertain items. Preview never grants cleanup, approval or proof of idleness. Recheck via public tools.
- `candidate_inspect` and `workspace_status` ignore provably disjoint terminal job history from other repos (skipping `.result.json` validation for those disjoint terminal jobs, including missing or malformed results). Overlapping, unprovable or corrupt `<job_id>.json` records remain fail-closed.
- **Same-repo siblings.** Only read-only `candidate_inspect` may skip a missing, unreadable or inconsistent result for a settled task or review when valid job metadata proves that only the repository root overlaps. A settled landing also qualifies when `worktree_path` is the matching `repo_path` placeholder and the job lists explicit, disjoint candidates. If present, `run_kind` and `full_access` must be `landing` and `true` respectively. Never import history from another version.
  All actual worktree, working directory, ownership and candidate paths must be provably disjoint from the inspected tree, including ancestors and aliases. Conflicting result paths, uncertain identities, invalid job metadata, pending recovery, active or unsettled jobs and verify runs never qualify. `workspace_status`, approval and `worktree_cleanup` keep their existing checks. Successful inspection cannot establish workspace idleness or authorize cleanup.

## 3. Mode B Native Worktrees & Concurrent Sessions

Choose a unique `<session-id>` (UTC timestamp + random suffix). Resolve `<main-repo-root>` from `git worktree list --porcelain`. All sessions share its `local/`. Verify ignored + untracked before writing.

### Lock scope

- **Landing and Direct-Edit** always require `<main-repo-root>/local/locks/landing-<target-branch-slug>.lock`, even in a single session. Mode A and Mode B share this mutex across sessions. `workspace_status` checks it. Verify checkout ownership ([host-local.md](./host-local.md) §1). Never switch/reset another session's checkout.
- **Shared `local/` file locks** (`<canonical-file-slug>.lock`) apply when concurrent sessions edit the same repository or the Leader and Host share a handoff during landing. Otherwise single-session Mode B skips manual `mkdir` file locks for handoff, criteria and counter updates.
- With concurrent sessions, lock each shared handoff, criteria file, retro or regression counter and shared doc before updating. Preserve other rows byte-for-byte. Under lock, re-read the latest file, update only owned rows/keys and atomically replace it.
- For routine concurrent edits to the repo-wide Regression Matrix, lock the active placement (`docs/REGRESSION-MATRIX.md` or `local/regression-matrix.md`) with `<canonical-file-slug>.lock`.
- For concurrent initialization when neither placement is known to exist, acquire `<canonical-file-slug>.lock` for both paths in order, first `docs/REGRESSION-MATRIX.md`, then `local/regression-matrix.md`. Recheck both paths under both locks before creating either file. Reuse any existing matrix and never create a second file. If both paths are still absent, create only the chosen matrix while holding both locks. Release in reverse order.

### Lock protocol for both modes

Create `local/locks/` and acquire by atomic `mkdir <main-repo-root>/local/locks/<slug>.lock`. Never mix `flock` and `mkdir` on the same resource. On hosts with non-atomic CLI `mkdir` (e.g., `uutils coreutils` < 0.11 on Ubuntu 26.04), acquire the same directory via direct `mkdir(2)` (`python3 -c 'import os,sys; os.mkdir(sys.argv[1])' <lock-dir>` or GNU `mkdir`).

- Write the `owner` file atomically by temp file + rename inside the lock. Use `owner_token=<token>` (unique ownership token) with session/PID/time metadata or a single bare `<token>` line.
- Release in trap/finally only after verifying the `owner` token still matches this acquisition. Wait or pause on contention. Clear stale locks only with proof of inactivity or human confirmation.

### Canonical SHA-256 slug rule

- `<target-branch-slug>` — hash only the exact bare branch name (UTF-8, lowercase 64-hex SHA-256). Never strip a `refs/heads/` prefix from a bare branch name. Only callers starting with a fully qualified `refs/heads/<name>` ref strip the single leading `refs/heads/` namespace once before hashing. Determine input type from the source, never the prefix.
- `<canonical-file-slug>` — hash the UTF-8 canonical repo-relative POSIX path the same way. Resolve symlinks against the resolved `<main-repo-root>`, reject escapes and relativize to that root. Use `/` separators without leading `./` or `/`.
- No punctuation substitution, case folding, Unicode normalization, trailing newline, or hash truncation.

```sh
python3 -c 'import hashlib,sys; print(hashlib.sha256(sys.argv[1].encode()).hexdigest())' "<canonical-input>"
```

### Native Git worktrees

- **Path & ownership sidecar**: create worktrees at `local/worktrees.native/<session-id>/<track>` on branch `go-work/<session-id>/<track>` (or `go-work/<topic>/<session-id>/<track>`). Never reuse another session's path or branch. Write a sibling sidecar `local/worktrees.native/<session-id>/<track>.owner.json` outside its source tree before dispatch:
  ```json
  { "session_id": "<id>", "track": "<track>", "branch": "go-work/<id>/<track>", "base_sha": "<sha>", "created_at": "<ISO-8601 UTC>" }
  ```
  Record path, sidecar, branch, and base in the handoff. Cross-check sidecar against `git worktree list --porcelain`, checked-out branch, and base ancestry before mutating; mismatch/missing owner → stop, preserve workspace, ask owner/human.
- **Separate local state**: except for the repo-wide Regression Matrix, use topic-keyed `local/` files ([handoff-and-tables.md](./handoff-and-tables.md) §1); include `<session-id>` in `<topic>` if concurrent sessions share a topic.
- **Native discard cleanup** — Require a terminal track, carry over edits/logs/receipts and verify `.owner.json` and worktree identity first. Keep unmerged GO candidates for Host. Never run parallel cleanup during landing.
  - On Windows, before removing a native worktree, unbind each ignored NTFS junction (such as shared `node_modules`) with `cmd /c rmdir <junction>` first. Verify junction identity before unlinking and confirm removal afterward. Stop on uncertainty or failure so recursive cleanup cannot traverse the shared target.
  - Run `git worktree remove <path> && git branch -D <branch>` for discard (no `--force` on dirty work, preserve/resolve first), then remove the matching sidecar. For merged candidates use `git branch -d <branch>` after the same checks.

### Mode B Native Auto-Gear (native_idle)

Apply [setup.md](./setup.md) §1 risk and coverage checks for Auto-Gear in both modes. Require all guards including N2. Treat edit size only as an aid to estimating impact.

Public Git checks detect counterexamples and residue but cannot observe zero-Git-footprint activity such as concurrent synchronous read-only reviews. `native_idle` returns `idle` only with BOTH a positive exclusive-use premise and all public checks passing (N1–N8). Return `busy` for known activity or residue and `unknown` for missing, conflicting or incomplete evidence, including unsupported commands. Fail closed to the full pipeline on `busy` or `unknown` before editing.

Never read private bridge state files under `~/.local/state/ai-bridge-mcp/` or `%LOCALAPPDATA%\ai-bridge-mcp`. Never scan OS processes, never infer liveness from file `mtime` and never auto-delete stale sidecars or locks.

Optional `go-work-native` helpers live outside the Skill. Use `go-work-native doctor`, `go-work-native preflight` and `go-work-native with-lock` only for mechanical Mode B checks and lock handling. Retain the manual N1–N8 procedure below, including trust, exclusive use, handoff review, both passes and post-edit verification. No helper grants permission or establishes idleness alone. If unavailable, perform all checks manually. Stop on conflicting evidence.

Run N1–N7 pre-lock and under lock. N8 governs both passes and the entire edit. Pre-lock `idle` permits only the lock attempt. Only under-lock `idle` permits editing.

#### N1–N2 · Confirm trust and exclusive use

- **N1 Trust and scope** — Require a trusted native Git main checkout with local write permission. SVN and non-main checkouts stay on the full pipeline.
- **N2 Exclusive use** — Outside Auto Mode require host-provided exclusive workspace allocation or explicit user confirmation this session that no other AI/bridge session concurrently uses this checkout or repo. Explain this condition in `"ask"` Option 1 so selecting it confirms exclusivity in-band. Before the pre-lock check, `"auto"` without an established premise falls back to `"ask"`. Plain write permission, `mode: "native"` or `mcp_bridge: "none"` alone NEVER proves exclusivity.
  - Auto Mode requires host-provided exclusive workspace allocation before the pre-lock check. `/go-work auto` never implies exclusive use. Even explicit user confirmation alone is insufficient. Without allocation fail closed to Step 1 and the full isolated pipeline.

#### N3–N7 · Check the checkout, local files and outstanding work

- **N3 Identity and cleanliness** — Verify `git rev-parse --show-toplevel`, `git symbolic-ref --quiet HEAD`, `git rev-parse --verify HEAD` and `git worktree list --porcelain -z` agree on the registered main checkout on the exact target branch and commit. Reject candidate checkouts and detached or unborn HEAD. Check for unsafe Git filter, diff or merge driver configuration by key presence. Fail closed on unsafe or incomplete results.

  Run every N3–N7 Git and repo-relative path check from the verified `<main-repo-root>` (via `git -C <main-repo-root> ...`) so nested invocation directories never narrow inspection. On both passes, parse `git -C <main-repo-root> ls-files -v -z`. Reject `assume-unchanged` or `skip-worktree` flags (any lowercase tag or `S`/`s`). Return `unknown` if either flag is present, the command fails or its output is unreadable.

  Parse `git -C <main-repo-root> status --porcelain=v2 -z --untracked-files=all --ignore-submodules=none`. Reject unmerged index entries. Resolve worktree state paths via `git -C <main-repo-root> rev-parse --git-path` (never assume `.git` is a directory). Reject in-progress merge, rebase, cherry-pick, revert, bisect or am (`MERGE_HEAD`, `rebase-merge`, `rebase-apply`, `CHERRY_PICK_HEAD`, `REVERT_HEAD`, `sequencer`, `BISECT_START`).

  Tracked files and index MUST be clean. Never stash, reset, clean or auto-commit user changes. Record the branch, HEAD and index tree before locking. Permit pre-existing untracked files ONLY when provably unrelated to edited files, generators/formatters, test discovery and runtime config. Record baseline untracked paths. Do not read or stage them. If impact is uncertain, use the full isolated pipeline.
- **N4 Anti-leak** — From `<main-repo-root>`, verify `local/` is ignored and untracked per §1 (`git -C <main-repo-root> check-ignore -q local/` and empty `git -C <main-repo-root> ls-files local/`) before any lock or handoff write.
- **N5 Native residue** — Cross-check `git worktree list --porcelain -z`, `local/worktrees.native/`, sibling `.owner.json` sidecars and `refs/heads/go-work`. Active, unmerged or uncleaned candidates mean `busy`. A missing, mismatched or orphan sidecar or directory means `unknown`.
- **N6 Handoff veto** — Inspect all active handoffs. Unsettled tracks, unmerged candidates or pending Host receipts block direct editing. Absence never proves idle.
- **N7 Mixed mode and bridge residue** — If config requires MCP (`mode == "mcp"` or `mcp_bridge != "none"`) and tools are unavailable or an outage forced fallback, return `unknown`. Never bypass [setup.md](./setup.md) §§3–4.

  Run the literal ref check with quoted patterns to prevent shell expansion. Any match means `busy`. Any command error or warning affecting completeness means `unknown`.

  ```text
  git for-each-ref --format='%(refname)' 'refs/heads/ai-bridge' 'refs/heads/ai-bridge-*' 'refs/heads/ai-bridge-*/**' 'refs/ai-bridge-snap' 'refs/heads/go-work'
  ```

  Inspect `git worktree list --porcelain -z` for candidate basename `ai-bridge-*` or branch `refs/heads/ai-bridge/*` or `refs/heads/ai-bridge-*`. Match only the basename or branch, never arbitrary ancestor directory names. A match or non-empty `local/worktrees.noindex/` means `busy`. Incomplete inspection means `unknown`.

#### N8 · Lock, repeat the checks and verify the edit

- **N8 Landing lock and recheck** — Require no Host mutex pre-lock. After passing N1–N7, atomically acquire `<main-repo-root>/local/locks/landing-<target-branch-slug>.lock` with unique `owner_token=<token>` per §3 and HL §1. Confirm own token matches `owner` and re-run N1–N7 under lock excluding only this lock. Recheck all Auto-Gear guards against the same baseline before editing.

  Hold through edit, full-surface diff, targeted checks and any user-authorized local commit. Verify the same HEAD, branch, index and initial untracked baseline. Review the entire diff including new files for scope, behavior, reversibility, contract and security impact and adequate test coverage and recheck after tests before staging.

  Stage only reviewed paths, never `git add -A`. Verify owner token before releasing. On any unexpected post-edit drift or write, stop, preserve state and report. Never silently retry in another worktree.

## 4. Mode B CLI Capabilities & Flag Notes

Use only capabilities actually exposed by the installed CLI/session. Without native subagents, use separate Worker sessions sequentially in owned worktrees. If none are available, pause and hand off. A self-check is never an independent review (if no fresh read-only reviewer exists for a risk-triggered track, use [setup.md](./setup.md) §4 review fallback).

| CLI | Native subagents | Native review | Flag notes |
|---|---|---|---|
| `codex` | Native agent tools when enabled | `codex review` or fresh read-only review agent | Bind to fixed base and include untracked files explicitly. Wrappers/temp MCP configs must pass `-c mcp_servers={}` before overrides to avoid merging `~/.codex/config.toml`. |
| `claude` | Agent/subagent tool when available | Fresh read-only review subagent (do not assume `claude review`) | Put `--` before prompt when using `--allowedTools`: `claude --allowedTools ... -- <prompt>`. |
| `agy` | Native `invoke_subagent` when exposed | Fresh read-only subagent review (no dedicated CLI review) | Effort-suffixed model IDs (e.g. `gemini-4-neon-high`) must match `--effort` (the bridge rewrites known family suffixes to match `--effort` and passes both); never combine a mismatched suffix with `--effort`. `--settings` rejects `"mcpServers": {}`; use `permissions.deny: ["mcp(*)"]`. |
| `opencode` | Task/subagent support when available | Fresh agent configured read-only (no dedicated CLI review) | Enforce read-only agent permissions with `external_directory: 'deny'` (fail closed; never relax by default). OpenCode 2.5.1 Mode B cross-worktree access to shared `<main-repo-root>/local/` needs explicit directory allow rules or permission prompts may time out. |

For OpenCode cross-repo read-only reviews, embed non-sensitive excerpts/hashes inside `cwd` or delegate to an authorized reviewer/Leader; log unverified external refs. Any Mode B shared-directory allow rules require explicit authorization and must not silently relax the read-only external-directory boundary.
