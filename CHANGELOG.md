# Changelog

All notable changes to `go-work` (`skills/go-work/` and `mcp/ai-bridge-mcp/`) are documented here.

---

## v2.2.0 — 2027-01-01

### Bridge (`ai-bridge-mcp`)

- AGY and OpenCode send prompts via stdin in all modes on POSIX and Windows. AGY requires `--no-server` and stream JSON. Only ordinary AGY writes add the validated progress directory. Broken stdin writes and explicit CLI context overflow or input truncation fail closed.
- The detached `review_worker` builds read-only, `cwd`-bounded Git evidence for Claude, AGY and OpenCode outside the dispatch lock. It covers base, snapshot, commit and uncommitted reviews. Delta checks worktree, index and commits separately. Text diffs include UTF-8 and lossless BOM-marked UTF-16 even under `-diff`. Binary files carry metadata. Codex retains native read-only review.
- Missing mandatory evidence or more than 512 KiB of serialized stdin (including AGY escaping) fails before CLI launch with an unknown verdict. No spill path or partial review. Auxiliary AGY search uses only tracked files, filters credential paths and consumes at most 3 seconds and 64 KiB of remaining space. Non-Git Ask skips search.

### Skill & Docs (`go-work`)

- Documented Worker, Primary and Delta Review, Milestone Final, Ask, Landing and Blind Verify across four CLIs. AGY hooks remain unsealed and OpenCode retains Tier 2 opt-ins. Only sealed Codex and Claude read-only calls are appropriate for untrusted repositories. DeepSeek is outside this matrix.
- The 11-file Skill totals **127,556 UTF-8 bytes**. The Git Mode A hot read set totals **71,057 bytes**. Both shrank by 22 bytes from v2.1.4 with all per-file ceilings unchanged.

**Upgrade and rollback.** Approve and land pending candidates reviewed by `claude`, `agy` or `opencode` before switching, or run a fresh `primary` review after upgrading. These engines require `review_evidence_mode='materialized_v1'` for `GO` and `dismissed_contrived` approval bindings and each applicable ancestor back to Primary. Legacy `NO-GO` remains blocking. All legacy receipts remain readable and Codex binding is unchanged.

Stop dispatch, drain jobs and settle pending releases before changing versions. Preserve a backup of `state/v2`, upgrade the bridge, helpers and Skill together using an independently verified `GO_WORK_SHA`, then verify `serverInfo.version == "2.2.0"` and the live tool schemas. For rollback, settle active candidates first and restore matching components together. Older versions lack the evidence gate. Settle bracketless all-zero GO approvals before returning to v2.1.0/v2.1.1. Use a separate preserved compatible state directory for v2.0.2.

---

## v2.1.4 — 2026-12-31

### Bridge (`ai-bridge-mcp`)

- **Full-access Host support for AGY and OpenCode.** Expanded `FULL_ACCESS_ENGINES` from `('codex', 'claude')` to `('codex', 'claude', 'agy', 'opencode')` and updated read-only managed-lock correlation in `state_inspect.py` to match. When `AI_BRIDGE_ALLOW_FULL_ACCESS=1` is set, single-engine `agy` and `opencode` registrations now expose `candidate_approve` and `agy_land_full_access` / `opencode_land_full_access` for trusted local `mcp-full` Landing and Verify runs. Both adapters pass Host prompts via `stdin` across POSIX and Windows (avoiding POSIX `argv` length limits and prompt visibility), restore POSIX startup `child_umask`, and forward `full_access_env_extra()`.
- **Dedicated Host preflight & env precedence.** `agy_exec(..., full_access=True)` runs with `--no-server`, `--mode auto`, `--dangerously-skip-permissions`, `stream-json` stdio and minimal Host `--settings` (`allowNonWorkspaceAccess: true`, `enableTerminalSandbox: false`, `permissions.deny: ["mcp(*)"]`). `opencode_exec(..., full_access=True)` runs with `external_directory: "allow"` while keeping `webfetch: "deny"` and `task: "deny"`, requires only `AI_BRIDGE_ALLOW_FULL_ACCESS=1` (preserving `AI_BRIDGE_ALLOW_UNSANDBOXED_WRITE=1` and `AI_BRIDGE_ALLOW_OPENCODE_APP_POLICY=1` for ordinary OpenCode write/read calls), and rejects `OPENCODE_CONFIG_CONTENT` in `AI_BRIDGE_FULL_ACCESS_PASS_ENV` so bridge-generated Host policy cannot be silently overridden. Added pre-dispatch `_preflight_host_engine()` for `run_kind="verify"` in `start_land()` to fail fast before acquiring locks or creating jobs.

### Skill & Docs (`go-work`)

- **Honest four-engine `mcp-full` boundaries.** Updated `SKILL.md`, `references/mode-a-bridge.md`, and READMEs for `2.1.4`: documented four-engine `mcp-full` availability (`codex`/`claude`/`agy`/`opencode`), unsealed workspace/user hooks (AGY) and inherited agent/MCP configs (OpenCode), mixed `--mode` (`both`/`all`) upgrade expansion checks, and prohibition on auto-switching Host engines when new tools appear. Untrusted repositories and external PRs remain strictly restricted to Tier-1 sealed `codex`/`claude` read-only execution.
- The 11-file Skill totals **127,578 UTF-8 bytes** (6 fewer than `v2.1.3`). The Git Mode A hot read set totals **71,079 bytes** (6 fewer).

**Upgrade and rollback.** Drain jobs and pending releases. Upgrade all components in place with `state/v2` and verify `serverInfo.version == "2.1.4"`. **Mixed registrations (`--mode both` = `codex+agy`, or `--mode all`) with `AI_BRIDGE_ALLOW_FULL_ACCESS=1` will newly expose `agy_land_full_access` / `opencode_land_full_access` after upgrading — review your registered `--mode`, Host engine selection and env passthrough before restarting.** State compatibility and rollback rules are unchanged from `v2.1.3` (settle approvals bound to bracketless all-zero `GO` reviews before rolling back to `v2.1.0`/`v2.1.1`; downgrading to `v2.0.2` requires a preserved separate compatible state directory). Tag instructions require an independently verified `GO_WORK_SHA`.

---

## v2.1.3 — 2026-12-30

### Bridge (`ai-bridge-mcp`)

- **Snapshot coverage.** `candidate_inspect(since_snapshot=...)` derives `delta_untracked_files` for the current delta page and `delta_untracked_count` for the entire reporting delta without persisting either. Snapshot reviews receive bounded JSON previews and instructions to check live files, the index and committed changes read-only, including raw bytes when Git normalizes content.
- **Waiting and diagnostics.** `wait_hint` now follows long `task`, `land` and `verify` timeouts up to `AI_BRIDGE_MAX_TIMEOUT_SEC`. `doctor.py --check-env` reports sanitized `bridge_path` counts and Linux `sandbox` advisories. Operators set `AI_BRIDGE_PATH` as a complete replacement PATH.
- **Review evidence.** Structured review prompts require the standalone gate line last. Approval diagnostics flag unrecognized verdicts and explain effort requirements across Delta ancestry. A `medium` Primary cannot qualify a `high` Delta. Missing-snapshot diagnostics direct standalone milestone Round 2 closure to `review_mode="primary"`, `base=<round1_sha>`, verified ancestry and scoped instructions.

### Skill (`go-work`)

- **One-shot P1 closure.** Within existing extension and churn caps, compare the last two consecutive settled, qualified rounds with zero P0s and zero `needs_evidence`. A fresh P1 qualifies only if independent review proves all prior P1s fixed (`F=P`, `|P|>=2`) and the repair caused the sole current P1 (`|C|=1`). The next round cannot halve one blocker while retaining a real P1. `review_blockers` only screens counts and IDs. Mandatory independent approvals still require bound `high` or `xhigh` evidence.
- **Blind Verify.** Rerun Full after final Landing even on an empty diff. Freeze scenarios and preserve independent raw results before matching verifiable baseline failures. Matches remain failures. Keep caches in authorized scratch and preserve operation, privilege and comparison evidence for Windows symlink error 1314.
- The 11-file Skill totals **127,584 UTF-8 bytes** (48 fewer than `v2.1.2`). The Git Mode A hot read set totals **71,085 bytes** (30 fewer). All five edited file ceilings decreased.

**Upgrade and rollback.** Drain jobs and pending releases. Upgrade all components in place and verify `serverInfo.version == "2.1.3"`. There are no new `state/v2` compatibility changes versus `v2.1.2`. Its rollback rule still applies. Settle approvals bound to bracketless all-zero `GO` reviews before returning to `v2.1.0` or `v2.1.1`, which require `[]` on revalidation. Downgrading from `v2.1.x` to `v2.0.2` still requires a separate, preserved compatible state directory. Tag instructions require an independently verified `GO_WORK_SHA`.

---

## v2.1.2 — 2026-12-29

### Bridge (`ai-bridge-mcp`)

- **Tolerate omitted empty `[]` in `BLOCKERS:` when `P1=0` & harden contradictory declaration detection.** Updated `_BLOCKERS_STRICT_RE` and `_parse_blockers_line()` in `jobs.py` to accept omitted trailing brackets strictly when `P1=0` (while keeping `[]` valid and still failing closed when `P1>0` omits `[...]`, `P1=0` includes `[X]`, or trailing text is present). This prevents false rejections of valid `GO` reviews emitting `BLOCKERS: P0=0, P1=0, NEEDS_EVIDENCE=0` and allows `review_blockers` derivation on `NO-GO` reviews with `P0>0, P1=0` or `NEEDS_EVIDENCE>0, P1=0` omitting `[]`, without relaxing any `NO-GO` dismissal guard. Added `_is_blockers_declaration()` to reject space-before-colon (`BLOCKERS :`) and count-shaped Markdown list declarations (e.g. `- BLOCKERS: P0=1...`, `- **Blockers:** _P0=1_`) without rejecting ordinary prose like `- Blockers: none`, and clarified `_verify_go_footer()` diagnostics. Kept `REVIEW_PRIMARY_CONTRACT` and `REVIEW_DELTA_CONTRACT` byte-identical to `v2.1.0`/`v2.1.1`.
- **Early non-blocking `ignored_new_warning` visibility.** Added a shared non-blocking advisory helper (`ignored_new_warning`, zero path leakage, never persisted in receipts/audits/manifests) surfaced whenever `ignored_new_count > 0` on `worktree_seal_patch` (`seal`/`recover`), `candidate_inspect`, verified retained terminal `task` `view()` replies (0 extra scans), and `candidate_approve` (one bounded 5s `ignored_new_entries` check inside `scoped_git_config` before `_candidate_snapshot`, catching `_STATE_ERRORS` so advisory scan failures return a sanitized warning without faking `0` or failing approval). Preserved `auto_cleanup_merged` fail-closed behavior (`cleanup_status=pending`, zero `--force`).
- **Action schema clarity.** Updated `required_actions` / `authorized_actions` tool descriptions in `server.py` to distinguish remote reads (`remote-read`) from any credential access including local token/IPC reads (`credentialed`).

### Skill (`go-work`)

- **Clear `BLOCKERS:` & local credentialed loopback contracts.** Updated `mode-a-bridge.md` §1/§4, `host-local.md` §1.6 and `SKILL.md` to document `GO`/`NO-GO` `BLOCKERS:` syntax (`P1=0` allows `[]` or omission), non-blocking `ignored_new_warning` semantics, and explicit `credentialed` declarations for `127.0.0.1` loopback IPC reading local app credential/token files (without fabricating `remote-read` or silently expanding Auto authority). Restored `concurrent` before `equal/ancestor overlaps` in `SKILL.md`, and locked `ignored_new_count` / `ignored_new_entries` / `ignored_new_warning` into Mode A isolation tests (`CURRENT_A_ONLY`).
- The 11-file Skill trims further to **127,632 UTF-8 bytes** (`-8 B` vs `v2.1.1`), and the Git Mode A hot read set drops to **71,115 bytes** (`-8 B`, 75,000-byte limit).

**Upgrade from `v2.1.x` / `v2.0.x` & downgrade note.** Drain jobs and pending releases, then upgrade all components together in place with `state/v2` and verify `serverInfo.version == "2.1.2"` (persisted receipt format and review contract strings remain unchanged from `v2.1.0`/`v2.1.1`). Before rolling back from `v2.1.2` to `v2.1.0`/`v2.1.1`, settle any pending approvals bound to bracketless all-zero `GO` reviews (older `v2.1.0`/`v2.1.1` bridges reject omitted `[]` during approval evidence revalidation). Downgrading from `v2.1.x` to `v2.0.2` still requires a preserved separate compatible state directory. Pre-tag instructions require an independently verified `GO_WORK_SHA`.

---

## v2.1.1 — 2026-12-29

### Bridge (`ai-bridge-mcp`)

- **Derived read-only `review_blockers` on settled `NO-GO` reviews.** Extracted `_parse_nogo_footer(text)` from `_parse_nogo_dismissal_ids(text)` in `jobs.py` and derived an optional read-only `review_blockers` summary (`{"p0", "p1", "needs_evidence", "p1_ids"}`) in `view()` strictly for verified, completed, unmutated, untruncated `NO-GO` reviews with an exact single adjacent terminal `BLOCKERS:` + `GATE: NO-GO` footer and matching body IDs (omitted on `GO`, malformed/contradictory footers, or invalid receipts; never trusted from persisted receipt data). Kept MCP tools, input schemas, persisted receipts and both `REVIEW_PRIMARY_CONTRACT` / `REVIEW_DELTA_CONTRACT` constants unchanged for clean bidirectional `v2.1.0` / `v2.1.1` `state/v2` compatibility.

### Skill (`go-work`)

- **Measurable contraction closure & shared cost bounds.** Replaced the blunt 2-round slice halt in Auto with an objective, non-gameable contraction rule for eligible unlanded medium/high-risk slices: at most 2 contraction extensions (hard cap 4 logical reviews / 3 repairs total, expiring at the first Landing attempt) ONLY when consecutive settled qualified reviews prove `P0=0`, `needs_evidence=0`, `C ⊆ P` (zero new, renamed or reopened IDs), `0 < |C| ≤ |F|` (`F` = independently verified prior P0/P1 fixes; arithmetic screen `2*|C| <= prev P0+P1`; zero credit for `NEEDS_EVIDENCE` or disputed closures), >=1 real P1 remains, and shared post-Delta-#1 edit-segment churn stays `<=100` non-test lines and `<=300` total lines (retaining all baseline bloat fuses and small/low-risk 1-rework limits). Mandatory Delta instructions require preserving surviving finding IDs and assigning fresh unused track IDs for new regressions.
- **Work-conserving local `blocked` containment & separate finalization caps.** On local slice exhaustion in Auto, mark only that slice `blocked` (preserving candidate, evidence and spend), hold its transitive dependents and inseparable atomic-contract or uncertain peers, continue proven-independent `GO` landings and ready work, and consolidate human adjudication once runnable work exhausts. Separated milestone finalization caps into 1 static corrective Landing + 1 anchored Scoped Delta after Milestone Final Primary, and 1 reserved acceptance corrective Landing + 1 bounded recheck after Blind Verify (charged at dispatch; a first-ever failed Blind Verify never establishes an `R_full` reuse baseline).
- The 11-file Skill trims further to **127,640 UTF-8 bytes** (`-119 B` vs `v2.1.0`), and the Git Mode A hot read set drops to **71,123 bytes** (`-119 B`, 75,000-byte limit).

**Upgrade from `v2.1.0` / `v2.0.x` & downgrade note.** Drain jobs and pending releases, then upgrade all components together in place with `state/v2` and verify `serverInfo.version == "2.1.1"` (`review_blockers` is optional and derived read-only on `status`; no new tools, parameters, persisted receipt fields or review contract string changes vs `v2.1.0`). Downgrading from `v2.1.x` back to `v2.0.2` still requires restoring a preserved separate compatible state directory (`v2.0.2` rejects non-adjacent delta receipts and `v2.1.x` review contract echoes). Pre-tag instructions require an independently verified `GO_WORK_SHA`.

---

## v2.1.0 — 2026-12-29

### Bridge (`ai-bridge-mcp`)

- **Evidence-gated review contracts.** Rewrote `_REVIEW_FINDINGS`, `REVIEW_PRIMARY_CONTRACT` and `REVIEW_DELTA_CONTRACT` to require realistic threat-model reachability, violated invariants and proportional consequences for blocking P0/P1, classify theoretical/synthetic stunts and runtime-only checks outside static review as non-blocking P2, require concrete failure paths and decisive checks for blocking `needs_evidence`, and emit a structured `BLOCKERS: P0=<n>, P1=<m>, NEEDS_EVIDENCE=<k> [ids]` line immediately before `GATE: NO-GO`. Preserved all three exact `v2.0.0`–`v2.0.2` legacy review contracts in `LEGACY_REVIEW_CONTRACTS` for echo-stripping compatibility.
- **Audited Worker `NO-GO` dismissal & anti-bypass guards.** Added `dismissed_contrived` to `candidate_approve.triage_overrides[].disposition` (no new tools or top-level parameters; requires `severity="dismissed"`). For Worker candidates only (never `leader_patch` or `docs_only_exempt`), `candidate_approve` may bind a settled `high`/`xhigh` `NO-GO` review only when an exact single adjacent terminal `BLOCKERS:` + `GATE: NO-GO` footer proves `P0=0` and `NEEDS_EVIDENCE=0`, every listed ID appears in the review body (no `P0*` IDs), and `triage_overrides` matches all listed P1 IDs 1-to-1 while preserving `review_verdict="NO-GO"` on the review receipt. An unresolved qualified `NO-GO` on exact `(worktree_path, base_sha, content_digest)` blocks omitting `review_job_id`, switching to `docs_only_exempt`, or cherry-picking a concurrent/earlier sibling `GO` (including across zero-edit Resumes); `GO` reviews with active `BLOCKERS` declarations are rejected.
- **Multi-resume delta identity & backward reachability.** Fixed `prepare_review`, `run_review`, `_review_fields_valid`, `_settled_review`, `_require_primary_chain` and `_verify_review_binding` to bind `reviewed_snapshot_ref`/`reviewed_snapshot_oid` to the current generation's `latest_snapshot_ref` independently of `since_snapshot`/`snapshot_sha`, supporting multi-resume non-adjacent `k -> j` (`j < k`) delta chains across generations without false `candidate_approve` rejections.
- **Host-only full-access env & Linux canonical runtime.** Gated the full-access environment forwarding block in `worker_env(..., host=...)` strictly to Host `land`/`verify` supervisors (never ordinary Worker/Review supervisors). On Linux `mcp-full` runs, auto-forward only the verified canonical UID-owned `0700` `/run/user/<uid>` (`XDG_RUNTIME_DIR`) and independently pinned UID-owned `unix:path=/run/user/<uid>/bus` (`DBUS_SESSION_BUS_ADDRESS`) at both forwarding hops.

### Skill (`go-work`)

- **Anti-cat-and-mouse circuit breakers & rational triage.** Added logical-work caps carried across replacements, landings, archive waves and compaction: max 2 Auto review rounds per logical slice (1 Primary + 1 Delta) and per milestone final review (1 Primary + 1 anchored Scoped Delta), max 1 rework for small/low-risk slices, zero P2 bundling into rework, and cumulative churn (additions + deletions) bloat fuses (`>1.8x/+100` total prod, `>2.5x/+150` single prod file, `>3x/+250` defensive tests). Codified Leader rational triage on Worker code, Design Brief discipline, `worker_timeout_sec` preservation on Resume, and bounded isolated test parallelism.
- **Proportional verification & external gate handoff.** `host-local.md` adds cumulative `last_full_base..HEAD` affected-layer Full scoping (under established repo gate policy), post-Verify individual suite/blind-scenario reuse with cumulative intervening-diff proofs, and external authoritative gate handoff (`landed` + `partial` with `auto_cleanup_merged=false`, freezing `verified_base`/`last_full_base`/`fast_since_full` reset, dependent dispatch, release and sign-off until external confirmation on the exact landed SHA).
- The 11-file Skill trims to **127,759 UTF-8 bytes** (`-3,480 B` vs `v2.0.2`), and the Git Mode A hot read set drops to **71,242 bytes** (`-3,480 B`, 75,000-byte limit).

**Upgrade from `v2.0.x` & downgrade note.** Drain jobs and pending releases, then upgrade all components together in place with `state/v2` and verify `serverInfo.version == "2.1.0"` and `triage_overrides[].disposition` includes `dismissed_contrived`. **Downgrading from `v2.1.0` to `v2.0.2` requires restoring a preserved separate compatible state directory**: draining alone is insufficient because `v2.0.2` rejects both non-adjacent delta review receipts and persisted `v2.1.0` review contract echoes during inventory and verdict validation. Pre-tag instructions require an independently verified `GO_WORK_SHA`.

---

## v2.0.2 — 2026-12-28

### Bridge (`ai-bridge-mcp`)

- **Host contracts & fail-fast.** `HOST_LOCAL_CONTRACT` unifies `AI_BRIDGE_PROGRESS_FILE` and `AI_BRIDGE_PAUSE_FILE` reporting across both Landing and Verify as the sole depth-1 exceptions to private bridge state restrictions. `LAND_CONTRACT` orders Full verification as prior known failures, changed packages, direct consumers and fast checks before full heavy suites, stops dispatching remaining heavy suites on confirmed independent product blockers, separates release packaging/archives/signatures after `landing_status: landed`, and bars rerunning passed full suites after wrapper fixes when an independent product failure already blocks.
- **Progress telemetry.** `jobs.Progress` tracks bounded active commands by item ID so interleaved `reasoning`, `item.updated` and parallel command completion preserve active `command_category` and `command_started_epoch`, clearing on turn completion/failure. `_settle_dead_job()` clears both fields on abnormal termination so `ai-bridge-watch` never shows stale `[cmd:...]` tags.
- **Review binding gate.** Approval binding (`_verify_review_binding` and `_require_primary_chain(..., for_approval=True)`) now requires `review_mode` in `primary|delta` and persisted `reasoning_effort` in `high|xhigh` on the bound review and every node in its `delta` primary chain (preserving valid `NO-GO` history). Diagnostic reviews (including lower efforts and OpenCode variantless `effort='none'`) continue to run normally; pre-upgrade noncompliant bound approvals fail revalidation.

### Skill (`go-work`)

- **Faster failure & leaner hot set.** `SKILL.md`, `host-local.md` and `mode-a-bridge.md` codify cost-aware batching on heavy-gate repos, cheap sandbox-safe direct consumer tests in Workers, prior-failure-first Stage 1.5 ordering (with Blind Verify freeze isolation intact), controlled Full fail-fast, harness fix triage, landing vs release-packaging separation, and Stage 2 bounded concurrency via verified `canonical_gate_runner_id` alongside `verify_shards`.
- The 11-file Skill shrinks to **131,239 UTF-8 bytes** (`-20 B` vs `v2.0.1`), and the Git Mode A hot read set drops to **74,722 bytes** (`-20 B`, 75,000-byte limit).

**Upgrade from `v2.0.0` / `v2.0.1`.** Drain jobs, then upgrade in place with `state/v2` and unchanged tool schemas. Verify `serverInfo.version == "2.0.2"`. Pre-upgrade approvals bound to noncompliant (`low`/`medium`/`none` or modeless) reviews fail revalidation and require a qualified independent review. Pre-tag instructions require an independently verified `GO_WORK_SHA`.

---

## v2.0.1 — 2026-12-27

### Bridge (`ai-bridge-mcp`)

- **Windows NTFS.** `worktree.py` reduces repeated filesystem observations during digest computation. Digest, raw-manifest and snapshot scans prune eligible ordinary ignored directories after protection, exact-case ignore and reparse checks. Two-phase cleanup still traverses them to find nested junctions and reject nested `.git` entries.
- **POSIX permissions.** `mcp-full` Host children restore the operator’s startup umask. The server, supervisor, private state and sandboxed workers keep `0o077`.
- **Host receipts.** Validation rejects `blocked` with `pass`. Verify requires `merged_tracks: n/a` and `candidates_restored: n/a`. Host instructions put sanitized first-failure evidence before the final receipt.
- **Waiting.** `wait.py` accepts `--timeout` as an alias for `--timeout-sec`. A timeout ends the wait without cancelling jobs. The `wait_cli` check in `doctor.py --check-env` reports whether `ai-bridge-wait` is on PATH.

### Skill (`go-work`)

- The handoff ledger now points to one set of Fast and Full rules. Git A hot drops from 75,899 to **74,742 bytes** (75,000-byte limit). The 11-file package totals **131,259 UTF-8 bytes**.
- For `auto_cleanup_merged`, commit reviewed edits at merge under lock if the candidate remains at its original base with a clean initial index and safe rollback. Verify parent, tree and content before `merge --no-ff`. Use an integration copy for staged or mixed states or uncertain rollback.
- Prioritize a targeted Host compile or smoke check early in approved Landing Stage 1 when a sandbox lacks the SDK. Isolated leaf tests can qualify for Fast. Shared fixtures, harnesses and CI require Full. Primary review covers closely related variants in one pass.
- Raw tool and status calls are free. Each detached model or Host launch counts once per launch ID. Only `run_kind: landing` with `landing_status: landed` consumes a cycle.

**Upgrade from `v2.0.0`.** Drain jobs, then upgrade in place with `state/v2` and unchanged tool schemas. Verify `serverInfo.version == "2.0.1"`. No tools or parameters were added. Pre-tag instructions require an independently verified `GO_WORK_SHA`.

---

## v2.0.0 — 2026-12-26

### Bridge (`ai-bridge-mcp`)

- **Leader Patch Lease.** `worktree_prepare_patch` persists an exclusive lease. `worktree_seal_patch` supports `seal`, `abandon` and orphan recovery with `recover`. Approval of Leader patches requires an independent GO `review_job_id` bound to the current generation and digests, with a narrow `docs_only_exempt` exception. The bridge writes the audit record before publishing approval.
- **Managed cleanup.** Opt in with `auto_cleanup_merged` on landing. The supervisor persists `landing_confirmed` before removing proven merged candidates under the managed lock. A separate `cleanup_status` identifies unfinished cleanup even after a crash.
- **Review convergence.** `review_mode` selects a full `primary` review or a `delta` against a validated snapshot. Echo-safe contracts and strict recursive schema checks guard review evidence. At most 32 `triage_overrides` can record P2 or dismissed findings. They cannot clear blockers.
- Removed `sync-reviews` and the legacy `doctor.py` quarantine workflow. State and environment diagnostics are read-only.

### Skill (`go-work`)

- The deterministic Two-Speed Verification Gate tracks `last_full_base`, `verified_base` and `fast_since_full` across handoffs to choose fast checks or a full run.
- Removed `legacy-bridge.md`. The 11-file package totals 132,416 UTF-8 bytes. The Git Mode A hot read set shrank about 19% to 75,899 bytes (76,000-byte limit).

**Breaking upgrade to `state/v2`.** Stop dispatch and use the old bridge with its `v1.11` state to drain jobs, settle leases and pending releases, and resolve all unmerged candidates before switching. Never run v1.11 and v2 concurrently on the same repository. Preserve old state separately. Upgrade all components together and verify `serverInfo.version` is `2.0.0` and the [live schemas](mcp/ai-bridge-mcp/README.md#exposed-tools-per-enabled-engine-e) match. Pre-tag instructions require an independently verified `GO_WORK_SHA`.

---

## v1.17.2 — 2026-12-24

- **A — Launch safety.** A read-only state-tree preflight reports all invalid directories with `state_preflight_failed` and `job_started=false`. Pre-spawn failure rolls back unused fresh allocations or defers cleanup during active Host backfill. Receipts distinguish failures before engine launch.
- **B.1 — Managed locks.** Authorized Host dispatch automatically reaps verified dead locks in the same `execution_scope` and drains pending approval recovery independently. `landing_lock_tampered` vetoes every release path. Read-only workspace status reports lock liveness.
- **B.2 — Native Git locks.** Mode B's `native.py` uses a Windows Named Job Object and an exec gate for `native-v2`. Verified dead locks can be reclaimed automatically on clean checkouts. Dirty checkouts require explicitly authorized `unlock-stale`.
- **C — Diagnostics and Skill size.** `doctor.py --check-env` checks Windows elevation, ownership and ACLs across workspace, scratch and user tool state. The 12-file Skill package shrinks from 157,938 bytes to a ceiling of 156,500 bytes.

`serverInfo.version` is `1.17.2`. The seven standard tool schemas retain the `v1.17.0` compatibility floor and state stays in `v1.11`. Drain jobs and pending releases before upgrading. Pre-tag instructions require a verified `GO_WORK_SHA`.

---

## v1.17.1 — 2026-12-24

### Bridge (`ai-bridge-mcp`)

- **B1 — Windows repo-root/private-state boundary.** Separate repository-root resolution from private-state `state_base` ownership validation; ordinary repository ACLs no longer trigger private-state failures. Preserve private-state owner/DACL protections.
- **B2 — Local test boundary.** Canonical unit/integration tests may use ephemeral loopback or default in-process local test sockets, including WebRTC/ICE `QueryOnly` mDNS, without targeting external LAN peers. External LAN probing, discovery and connections remain outside local-only; `remote-read` does not authorize discovery. Skip only tests requiring real external LAN peers/devices for this boundary.

### Workflow (`skills/go-work`)

- **S1 — Scratch namespaces and auto-GC.** Prevent recurrence of the Windows 4.48 GB scratch leak. Require `cache_and_temp_root/shared-cache/<tool>/` for concurrency-safe reusable caches and `runs/<topic>/<track-or-job-id>/` for isolated scratch; forbid flat dumps and duplicate per-slice Go caches. Depth-0 Leader synchronously reclaims scratch after merged cleanup, after diagnosis/settled Host release, and at human sign-off archival. Include moved `retired/` fixtures; retain compact text evidence. Report files/MB reclaimed and remaining footprint before clean closeout.
- **S2 — Artifact baseline.** Bootstrap records pre-existing repo `artifacts/` and known nested artifact manifests. Prefer test-output redirection to runs; prune only new milestone-owned outputs throughout Landing/Verify/diagnosis and sign-off.
- **S3 — Windows hygiene.** Pre-Flight warns on High integrity/Administrator ownership and mixing elevated/normal sessions. Initialize private temp ACLs for current user and SYSTEM. Require `Failed processing 0 files` in `icacls /C` output, even with exit code zero; first delete deletable scratch and recreate/rotate through parent permissions.
- **S4 — Recovery and closeout.** Persist `owned_scratch_roots` in the recovery/resource ledger. Step 5 and sign-off verify GC metrics, zero orphan topic runs and the Milestone Scratch GC hard gate.
- **S5 — Cleanup linkage.** `worktree_cleanup` removes Git worktrees, branches and snapshot refs only. Immediately pair each merged cleanup with scratch GC; reclaim Host job runs including `retired/` after settlement, recorded evidence and `landing_lock_state == "released"`.

**Bridge compatibility.** `serverInfo.version: 1.17.1`; schemas, managed lock contract and `v1.11` state directory are unchanged from `v1.17.0`. Drain/settle jobs and pending lock releases before changing components. Pre-tag install/upgrade instructions require a verified `GO_WORK_SHA`; the follow-up release commit pins that exact SHA.

---

## v1.17.0 — 2026-12-23

### Bridge (`ai-bridge-mcp`)

- **B1 — Managed landing locks.** The bridge manages nonrecursive `mcp-full` branch locks across macOS, Linux and Windows. Callers can require a lock with `require_managed_lock`. Durable `reserving`, `spawning` and `spawned` stages record the launch handoff. Verify checks the dispatch baseline before execution. A failed final lock integrity check overrides success.
  - The supervisor releases the lock after settlement. `wait.py` and `status(wait_sec)` wait through pending release while the supervisor may still be alive. The reaper and the owning `<engine>_cancel(job_id)` can recover after a crash. Read-only tools leave the repository untouched.
  - `_host_exclusion_active` unifies exclusion across linked checkouts, conflicting resumes and cleanup through pending release. `workspace_status` reports lock kind, owner validity and owner state without writes.
- **B2 — Host contracts.** `minimal_env` derives POSIX `USER` and `LOGNAME` from the OS UID when available. Single-line Host contracts keep the lock notice on the first line for safe echo stripping. They preserve the six-action authorization boundary, exclude LAN discovery from local-only runs, protect `HOME` and require first-failure evidence before repairing disposable wrappers. `RECEIPT_CONTRACT` warns against custom keys inside the final receipt.
- **B3 — Rework convergence.** Candidate inspection and terminal task results compare raw path bytes across up to five recent delta segments. Both paths isolate diagnostic failures and enforce byte budgets for hotspot lists. The ping-pong warning omits filenames. Older `v1.11` receipts remain valid without the new fields.
- **B4 — Dashboard responsiveness.** Live `ai-bridge-watch` pins the jobs directory once per frame for receipt reads, skips redundant reconciliation on already-terminal jobs, aborts stale mid-draw frames on interactive view switches, and drains Windows console event bursts within bounded batches.

### Workflow (`skills/go-work`)

- **S1 — Host context.** Keep `host_profile` claim-free. Record `known_baseline_failures` and `known_flakes` only in the active handoff.
- **S2 — Anti-Ping-Pong Escalation.** Compare failure fingerprints and resolved findings with rework signals. When the same mechanism recurs without progress, stop patching and rewrite the Design Brief around the invariants the fix must preserve.
- **S3 — Review and landing.** Reviewers record evidence of a repo-wide search for adjacent contract tests. Shared DOM, CSS and selector changes trigger risk-based Landing smoke checks.
- **S4 — Verification.** Stage 0 targets a read-only pre-probe of about 10 seconds. The two-column Phase 1 checklist separates blind verifier inputs from withheld claims. Fast-Track fixes after Verify require strict re-verification of affected behavior and evidence for any suite reuse. A five-row matrix assigns lock ownership. None of the six external actions authorizes LAN multicast, mDNS or link-local discovery.
- **S5 — Planning and handoff.** Step 2 analyzes the dependency DAG for concurrency. After landing and cleanup, a handoff above 25 KB triggers a Wave Compaction checkpoint. A short reading order guides recovery after compaction. Field-scoped `call_cap` and `default_call_cap` limits remain `1..150`. Reconcile `calls_used = productive_calls + harness_env_retry_calls`.
- **S6 — Physical Skill split.** Exactly 12 files separate shared, Mode A, Mode B, SVN and Legacy contracts; conditional routing and deduplication slim hot/recovery paths. Nineteen UTF-8 caps, complete links/anchors, load-graph isolation and in-memory leak counterexamples guard the split. Routine Worker floor is `gpt-6.1-sol medium`; high default and flagship high/xhigh independent review gates remain.

**Bridge compatibility.** `serverInfo.version: 1.17.0`. The four ordinary tools per engine, three shared tools and `v1.11` state directory are unchanged. Only the gated `*_land_full_access` tools add optional boolean `require_managed_lock` (default `false`). Before upgrading from v1.11.0–v1.16.0 to v1.17.0 or downgrading, drain and settle all active jobs and any Host jobs still awaiting managed lock release.

---

## v1.16.0 — 2026-12-21

### Bridge (`ai-bridge-mcp`)

- **B1 — Host receipts.** The bounded parser accepts balanced outer quotes, bold or inline-code keys, full-line `#` comments, `---` and `...` markers, and folded descriptive lists and continuations. `missing_authorization` stays inside the block as auxiliary information. Enums and `new_base_sha` remain single values. The final substantive block wins, including a later override of a core field. Summary compaction preserves the exact valid span when it fits and propagates upstream truncation.
- **B2 — Review drift.** A clean engine run invalidated by digest drift still fails with `candidate_mutated=true` and `isError=true`. Its private result may retain budget-limited `invalidated_review`, `invalidated_review_full_chars` and `invalidated_review_truncated` for diagnosis only. These fields never establish GO. Cancellation, timeout, unsettled execution and sandbox mismatch suppress them. Logs, recent jobs, wait and watch omit them. Older `v1.11` receipts remain valid.
- **B3 — Local-only Hosts.** `LAND_CONTRACT` and `VERIFY_CONTRACT` align on owned temporary fixtures, ephemeral loopback, read-only observation of explicitly targeted local apps or IPC, and explicitly requested local PTY/UI test subjects. No external access, credentials or delegated AI work. All six `LAND_ACTIONS` remain unchanged.
- **B4 — Dispatch and recovery.** `cancel()` and `_graceful_cancel()` refresh `view()` after pending rollback recovery. Shared `runner.validate_limits()` checks output limits before worktree creation or resume. RPC tests isolate their environment from operator settings.

### Workflow (`skills/go-work`)

- **S1 — Budget.** Auto Mode estimates calls from track complexity, planned landings and verification. `soft_target` and `verify_remediation_reserve` share one hard `call_cap`.
- **S2 — Rolling Early Landing.** Justify each `depends_on` edge. Reconcile each wake and prioritize ready batches that unblock queued work. Prefer an external `AI_BRIDGE_WORKTREE_ROOT`. Isolated platform packaging from an immutable verified ref may overlap unrelated Workers.
- **S3 — Reviewers.** Optionally pair a primary flagship `review_model` with a faster flagship `delta_review_model` for bounded changes on a reviewed base.
- **S4 — Verification.** Advisory `host_profile.verify_shards` and `verify_serial_suites` identify isolated Stage 2 groups and serial Stage 3 suites. Run isolated groups in parallel by default within CPU and concurrency limits.
- **S5 — Review and evidence.** Require evidence that defensive changes preserve foreground interaction across state transitions. Block 1 separates local tests, contract checks and live external protocol evidence or gaps. Auto Mode requires explicit grants this turn for trusted remote read probes and separate consent for credentials.
- **S6 — Handoffs.** Archive settled history while keeping active context near 20 KB without truncating evidence.
- **S7 — Urgent Isolated Hotfix.** A clean first pass uses three calls — Worker, independent flagship reviewer and Host. Retain approval and verification gates and budget separately for rework and independent delta review.

**Bridge compatibility.** `serverInfo.version` reports `1.16.0`. The four-tool interface and `v1.11` state directory are unchanged. From v1.11.0–v1.15.0 to v1.16.0, drain and reconcile jobs, retain the state base and restart matching components together.

---

## v1.15.0 — 2026-12-20

- **Native preflight and wait** — Check the registered main branch and HEAD, reject candidate siblings and unsafe Git drivers, and isolate the zero-write wait test from live state.
- **CI** — Trace consecutive documentation-only commits to a successful full run using the workflow’s job definitions. Uncertain coverage requires the full suite.
- **Runner** — Stream bounded diagnostics, separate answer limits, strip echoed contracts using their definitions and size build parallelism by active jobs.
- **Worktrees** — Stream SHA-256 input, configure digest, manifest, cleanup and scope limits, and warn on repeated rework unless an operator sets a hard cap.
- **Bridge** — Validate structured Host receipts independently of display truncation, reserve approvals until launch, split RPC pools and support configurable timeouts and candidate counts. Scope job history and doctor operations by repository while retaining `v1.11` state.
- **Workflow** — Use risk, evidence and remaining calls to guide verification, rework and landing. Check environment dependencies on demand. Test runtime schemas, release pins and Markdown links.

---

## v1.14.0 — 2026-12-20

- **Rolling DAG scheduling** — Backfill free slots during long-tail work once dependencies have landed and paths are disjoint. A-01 requires Host commands to exclude sibling workspaces and mutable artifacts. When the base drifts, check ancestry and semantic conflicts before a three-way merge. Replacement worktrees get fresh review and retain the logical track's lineage, rework count and batch retries.
- **Tiered rework verification** — L1a runs full slice checks for initial work, high-impact changes and uncertain scope. L1b runs focused regressions, affected unit tests and fast checks for bounded local fixes. Both retain review and joint Host verification.
- **Sharded Host verification** — Stage 0 checks the environment under lock. Stage 1 merges and builds once. Stage 2 runs isolated shards with bounded parallelism. Stage 3 serializes timing-sensitive and shared-resource tests. Offline tests may use owned temporary fixtures, including local bare repositories and permitted ephemeral loopback endpoints. Respect verify-only restrictions, exclude real remotes and credentials, and close all fixtures.
- **Unified event loop** — `ai-bridge-wait --mode any` multiplexes Workers, reviews, asks, landing and verify jobs. Reconcile each wake through the owning engine. While waiting, the Leader can pre-research stable contracts and draft downstream briefs for revalidation after settlement.
- **Bridge concurrency and cleanup** — `ai-bridge-mcp` v1.14.0 supports concurrent landing with verified isolated nested worktrees. Fresh dispatch during landing requires an exact 40-character `base_ref` matching the pre-landing SHA. Durable `git_common_dir` serializes Host jobs across linked checkouts. Legacy records with unverifiable roots block dispatch. `worktree.cleanup()` holds `dispatch_locked()` during removal and protects candidates with pending recovery on every platform.
- **Strong-Model Advisory & Weak-Model Warning** — The Leader and Final/Independent Reviewers use flagship reasoning models at `high` or `xhigh` effort. Interactive sessions offer a switch or explicit risk acceptance. Auto Mode records warnings and prefers a configured flagship reviewer. High-risk review stops for handoff if no qualified independent reviewer remains in Auto Mode.
- **Bridge compatibility** — The v1.11.0 four-tool interface and `v1.11` state base are unchanged. For upgrades from v1.11.0–v1.13.0 to v1.14.0, drain and reconcile all jobs, retain the state base and restart matching components together.

## v1.13.0 — 2026-12-20

- **Windows interactive `ai-bridge-watch` and signal handling** — Supported native consoles and ConPTY terminals now accept keyboard controls, including `q` and `Ctrl+C` to quit. The Win32 loop uses `PeekConsoleInputW` and `ReadConsoleInputW` with handles borrowed from the active streams. It leaves those handles open, restores changed console modes in `finally` even after partial setup, and falls back to plain output without VT. Interactive and non-TTY live loops share best-effort `SIGINT`, `SIGTERM` and `SIGBREAK` handling where available. Bounded best-effort reconciliation keeps the dashboard responsive when jobs are busy.
- **Windows runtime and Git** — `runner.minimal_env` defaults to `PYTHONIOENCODING=utf-8` and `PYTHONUTF8=1` on Windows. Set `PYTHONUTF8=0` to opt out of UTF-8 mode. Empty prompts use `stdin=DEVNULL` and cleanup handles `None` streams. In `platform_compat.py`, fast Job Object settlement skips the grace period only for confirmed survivors of a dead leader. Both `worktree.py` and `native.py` pass `-c core.longpaths=true` to Git on Windows.
- **Ignored local-drive NTFS directory junctions** — Windows scans verify `IO_REPARSE_TAG_MOUNT_POINT` and a `\??\<Drive>:\...` target, rejecting volume mount points, UNC targets, symlinks and tracked collisions while skipping verified junction targets. `candidate_digest` resolves the base before checking paths and prunes eligible ordinary ignored subdirectories, whereas raw-manifest, snapshot and `worktree.cleanup` scans traverse ordinary ignored subdirectories without pruning and reject nested `.git` directories or unsupported nested reparse points inside them (all four callers share `_protected_tracked_paths`). Recoverable two-phase `worktree.cleanup` validates the inventory and records removal intent before changing the tree. Handle-pinned `unbind_directory_junction` leaves shared targets untouched and never clears read-only attributes. Backoff for `WinError 5/32/145` depends on the operation.
- **Narrowed rework after landing rollback** — Staging or committing unchanged pre-existing candidate edits preserves `resume_scope_ok=true` under narrowed `resume_allowed_paths` and allows fresh `candidate_approve` after rollback. Live checks and replay now agree. Both reject actual out-of-scope working, staged or committed edits; non-ancestor `HEAD` rewrites forfeit the commit-promotion exemption so any rewritten, amended or dropped commit touching paths outside `resume_allowed_paths` fails `resume_scope_ok`. Scanning the full `head_a..head_b` history catches out-of-scope commits even when later reverted.
- **Conditional Windows Host guide** — The nine-file Skill loads `references/host-windows.md` through the `Only on Windows` rule in `SKILL.md`. `setup.md` adds advisory `host_profile` fields for `cache_and_temp_root`, `readonly_dep_dirs` and `python_envs`.
- **Review and landing** — The Review Severity Rubric in `handoff-and-tables.md` ties findings to the approved contract and evidence. Cross-wave Premise-Escalation 2-Strike in `vcs-and-mode-b.md` requires reconsidering the premise on Strike 1 for confirmed raw-input E2E regressions. `host-local.md` and `handoff-and-tables.md` require a `<3s` Step 0 Fail-Fast Environment Pre-Check under the landing lock before merging or running heavy tests, reinforced by `LAND_CONTRACT` in `server.py` before merges and heavy checks.
- **Bridge compatibility** — The four-tool `ai-bridge-mcp` interface and `state/v1.11` state directory are unchanged (`serverInfo.version` reports `1.13.0`). From `v1.11.0`, `v1.11.1`, or `v1.12.0` to `v1.13.0`, drain active jobs and retain the same state base. Windows interactive watch and ignored-junction cleanup require `>= 1.13.0`.

## v1.12.0 — 2026-12-19

- **Session-only Auto Mode (`/go-work auto`, `/go-work regress auto`, `/go-work retro auto`)**: Replaced legacy `AFK` with explicit session-only Auto Mode. Activation is never persisted to `~/.config/go-work/config.json` or repository files and never carried into Block 3 handoffs.
- **Dynamic budget, mid-session switching & non-blocking notices**: Skips startup budget selection, estimates one cumulative `call_cap` (`1..100`) after Step 2 slicing (or honors an explicit turn cap), derives automatic `max_landing_cycles`, emits non-blocking kickoff/switch/pivot notices, and stops cleanly at either limit without self-top-up. Invoking `/go-work auto` partway through an active interactive `/go-work` session switches seamlessly while preserving the active goal, handoff ledger, confirmed budget, spent counts, and in-flight worktrees/tracks.
- **Autonomous decisions, cold-start onboarding & preserved guardrails**: Resolves reversible design/execution decisions and bounded 2-Strike pivots autonomously while recording a structured Autonomous Decisions log in the active `local/` handoff and summarizing key choices in Block 1. Cold-start onboarding saves detected defaults without an Auto Mode key while transient bridge outages use session-only Mode B fallback without writing `config.json`. All 9 user-level security invariants, untrusted-repo Host gates, Mode B N2 host-provided exclusive workspace allocation, `host_integrator: "manual"`, independent second review, and human final milestone sign-off remain intact.
- **Bridge compatibility**: The four-tool `ai-bridge-mcp` interface and `state/v1.11` state directory are unchanged (`serverInfo.version` reports `1.12.0`). From `v1.11.0` or `v1.11.1` to `v1.12.0`, drain active jobs and retain the same state base.

## v1.11.1 — 2026-12-19

- Fixed the optional Mode B helper `native.py` on Git 2.20 through 2.35. It checks one complete worktree record and rejects ambiguous listings. Git 2.36 and later retain NUL-delimited output.
- Fixed the stdio review test fixture so the test process and its server both read receipts under `state/v1.11`. The Mode A job format and state directory are unchanged.
- Windows cleanup now keeps a worktree and its ownership record intact until job status completes pending recovery, even after the process exits.
- CI reports failing test names and source lines. README-only release pins include the Chinese README in the existing docs checks after a verified full run.

## v1.11.0 — 2026-12-19

### Breaking bridge changes

- Each enabled engine exposes exactly four ordinary tools. Use `<engine>_read` for questions and reviews, `<engine>_write` for isolated Git edits, and the owning engine’s `<engine>_status` and `<engine>_cancel` to retrieve results or stop jobs by `job_id`. Legacy tools and synchronous calls are gone. There are no aliases.
- Every model call is detached. A successful start returns `ok`, `job_id`, `engine`, `mode`, `status` and `wait_hint`. Follow the hint with `ai-bridge-wait` for `ask`, `review`, `task`, `land` and `verify`, then check terminal status. Dispatch alone cannot establish GO.
- The read tool requires `kind` and `cwd`. With `kind="ask"`, supply a nonblank `prompt` and omit all review fields. With `kind="review"`, omit `prompt` and optionally supply `instructions`, `expected_digest` and at most one of `uncommitted`, `base`, `commit` or `since_snapshot`. The server checks field presence even for false or empty values.
- Both start tools accept `model`, `effort` (`reasoning_effort` for Codex), `title` and `timeout_sec`. Default and maximum times in seconds are 300/900 for ask, 1200/1800 for review and 3600/7200 for write. Preflight checks include OpenCode policy, DeepSeek profiles and Windows input length limits.

### Results and safeguards

- Read-only ask works outside Git. Successful terminal status returns `answer`, `answer_full_chars` (original character count) and `answer_truncated`. Clipping retains the head and tail within 65536 characters and a separate byte cap. Ask produces no candidate or review fields and cannot serve as GO evidence. Blank ask or review output fails even on exit 0. Failure or cancellation clears the answer.
- `ai-bridge-watch` shows `[ASK]`, `[REVIEW]` and `[TASK]` with engine, title, status and elapsed time. Detail mode adds model and effort. Ordinary logs, watch and recent jobs omit prompts, answers and raw output.
- Shared tools `workspace_status`, `candidate_inspect` and `worktree_cleanup` remain available. Full access still gates `candidate_approve`, `codex_land_full_access` and `claude_land_full_access`. Engine ownership, locks, leases, scope checks, digests, approvals and rollback protections still apply.

### Upgrade

Follow the [upgrade procedure](mcp/ai-bridge-mcp/README.md#register-as-an-mcp-server). Stop dispatch and drain all jobs and child processes under the old version. Resolve outstanding candidates before switching. Preserve old state, worktrees, snapshots and receipts. Never share state across versions. Upgrade the bridge, Skill, helpers and callers together using the independently verified release SHA. Set a fresh private `AI_BRIDGE_STATE_DIR`, restart the server and clients, and verify `tools/list`. Reject mismatches in either direction before dispatch. No compatibility fallback.

---

## v1.10.0 — 2026-12-18

### Workflow & Governance
- **Schema-First & real integration**: Agree on exact fields, nesting, errors, defaults, and examples before splitting parallel producer/consumer tracks. Connect the actual producer output to the real consumer and inspect the rendered result; mock only unaffected external dependencies.
- **Fresh end-to-end evidence**: Replay raw normal and failing samples through the full chain whenever algorithms, preprocessing, policies, filters, or gates change. Verify migrated settings in every affected child process, inspect the shipped artifact on target, and exercise new UI flows. Missing required coverage caps `acceptance_verdict` at `partial`.
- **Batched compatible fixes**: Combine already-known same-goal hotfixes and fixture sync into one owned isolated slice while preserving the highest applicable review requirement, single-use per-candidate approval for full-access landing, and independent review for high-risk changes before merge.
- **Risk-triggered L2 integration checks**: Run L2 cross-module smoke (≤5 min) immediately on risk triggers (shared contracts, policy/filter/config/process changes, core algorithms, or first cross-track integration), overriding the routine L2 cadence.
- **Grouped Mode B `native_idle` checks**: Reorganized the eight Mode B `native_idle` checks (N1–N8) into three scannable stages (`N1–N2`, `N3–N7`, `N8`).

### `ai-bridge-mcp` Bridge & Platform
- **Structured action preflight (`required_actions` & `remote-read`)**: `<engine>_land_full_access` adds optional `required_actions` (separate from `authorized_actions`) and the `remote-read` action enum. Authenticated remote reads require both `remote-read` and `credentialed` in both arrays. Missing grants fail closed before job launch or approval consumption (`error_code="missing_authorization"`). Verify runs forbid `push` and `remote-deploy` in either list.
- **Async `wait_hint` & optional resource throttling**: Successful async starts (`*_task_start`, `*_review_start`, `*_land_full_access`) return `wait_hint` pointing to `ai-bridge-wait`. Operators can opt into `AI_BRIDGE_NICE` (`0..19`) and `AI_BRIDGE_BUILD_JOBS` (`1..1024`) to reduce CPU/build contention; invalid values fail closed before dispatch.
- **Same-repo sibling isolation for `candidate_inspect`**: Read-only `candidate_inspect` skips missing, unreadable, or inconsistent results from settled sibling jobs in the same repository when valid metadata proves disjoint worktree/candidate paths, while keeping `workspace_status`, approval, and cleanup strictly fail-closed.
- **POSIX launch failure cleanup**: Preserve child registration during POSIX launch-failure teardown so an active `launch_pending` / `cli_pid` window does not strand an unverified process group.
- **CI focus**: Second test pass with synthetic `AI_BRIDGE_PROGRESS_FILE` / `AI_BRIDGE_PAUSE_FILE` focuses on heartbeat, pause, graceful cancellation, environment, and read-only wait suites across Linux, macOS (`macos-15-intel`), and Windows.

---

## v1.9.1 — 2026-12-16

- **Flagship ~12 KB SSOT `SKILL.md` kernel**: Distilled [skills/go-work/SKILL.md](skills/go-work/SKILL.md) into a compact ~12 KB kernel while routing detailed rules to the 7 modular reference guides under `skills/go-work/references/`.
- **Restored GO acceptance & warm-cache self-audit guards**: Reinforced full-surface GO criteria, Worker self-audit fix-now guidance, and regression contract tests.

---

## v1.9.0 — 2026-12-16

- **4 Core Ledgers + Optional Tier-R Hosts**: Simplified project memory to four core ledgers (`AGENTS.md`, ignored local handoff, `local/<phase>-criteria.json`, and one repo-wide Regression Matrix in `docs/REGRESSION-MATRIX.md` or `local/regression-matrix.md`) plus optional Tier-R Hosts (`local/<phase>-hosts.md` / legacy `local/<phase>.md`) with explicit separation from `mcp-full` `authorized_actions`.
- **Routine L2 cadence & fresh-session guidance**: Large repos may schedule routine L2 cross-module smoke (≤5 min) every 2–3 landing cycles; after 3–4 landing cycles or growing context pressure, prefer a fresh session handoff before forced compaction.
- **Mechanical presentation Auto-Gear**: Ordinary low-risk edits remain bounded to 1–2 files and ≤50 lines; strictly mechanical presentation, copy, i18n, CSS-token, or docs sync may span up to 8 files and ≤50 net changed lines with zero logic or configuration changes while keeping all trust, ownership, idle, and landing-lock checks in force.
- **Open milestone handling**: When a new goal arrives in the same chat before human sign-off on an unarchived milestone, offer to either sign off & archive now or keep the milestone open under a separate topic.
- **Regression Matrix `perf:` baselines**: Added quantitative `perf:` entries with units, baseline → target, and test conditions; verification leaves the matrix unchanged and queues updates in the handoff.
- **Python verification bytecode isolation**: `run_kind=verify` defaults `PYTHONDONTWRITEBYTECODE=1` in the child environment to prevent `.pyc`/`__pycache__` drift.
- **Windows hardening**: Unbind ignored NTFS junctions before native worktree removal; classify rejected `.cmd`/`.bat` arguments, invalid executable paths, and invalid `COMSPEC` with secret-free diagnostics.

---

## v1.8.0 — 2026-12-15

- **Mode B native Auto-Gear (`native_idle`)**: Added N1–N8 public Git checks bound to `<main-repo-root>` (pre-lock and under landing lock) plus explicit exclusive-use confirmation for small direct edits in native Git checkouts without reading private MCP state.
- **Step 2 conditional Design Brief**: Freeze risky cross-module contracts, protocols, persistence semantics, and invariants inline in the active handoff and Worker briefs before dispatch.
- **Step 4.5b requirements-first verification**: Added blind requirements-first verification for critical UI and user flows using a stripped `{id, criterion}` view and the existing 16-field receipt.

---

## v1.7.5 — 2026-12-15

- **Windows Codex read-only sandbox**: Passed `-c windows.sandbox="unelevated"` on all non-`full_access` Windows Codex runs (`read-only` and `workspace-write`) so `--ignore-user-config` never silently blocks read-only commands while OS write restrictions remain enforced.
- **Operator external `AI_BRIDGE_WORKTREE_ROOT`**: Added support for a validated, user-private external worktree root outside `%LOCALAPPDATA%`/`%TEMP%`, rejecting shared, sticky, world-writable, symlinked, or repository-overlapping roots before hardening permissions.

---

## v1.7.4 — 2026-12-15

- **Native Windows support (no WSL2)**: Ported `ai-bridge-mcp` (`platform_compat.py`, `runner.py`, `worktree.py`, `jobs.py`, `server.py`, `wait.py`, `watch.py`) to native Windows using Python 3.9+ standard library and Win32 `ctypes` (`LockFileEx`, Job Objects with `JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE`, `GetProcessTimes`, Toolhelp32, handle-pinned reads rejecting NTFS junctions/reparse points, BatBadBut-safe `.cmd`/`.bat` launcher, PowerShell SHA-pinned install/upgrade with `.cmd` shims, and 3-OS CI matrix).

---

## v1.7.1 – v1.7.3 — 2026-12-14

- **Cohesive 20–30m slices & 60m default timeout**: Aligned default `worker_timeout_sec`, `*_task_start` `timeout_sec`, `*_land_full_access`, and `ai-bridge-wait` `--timeout-sec` at `3600s` (max `7200s`) with warm-cache Worker self-audit and atomic pre-launch resume snapshot rollback using per-attempt snapshot nonces.
- **Rework cap guardrail & review convergence**: Exposed `resume_count` across `candidate_inspect`, `*_task_start`, `*_task_status`, and `*_task`; attached `rework_cap_warning` on the 2nd rework (reserved for unresolved security/data-loss P0); blocked 3rd+ reworks fail-closed unless `allow_extra_rework=true` with printable non-empty `extra_rework_reason`; codified Leader triage, `Review 2-Strike`, and delta review convergence.

---

## v1.7.0 — 2026-12-13

- **`/go-work regress`**: Added on-demand scenario-level regression matrix execution without business code edits.
- **Mixed-version compatibility gate**: Required independent review of both new client → older live server and older client → new server degradation for protocol, wire field, or persisted schema changes.
- **Fast landing & streamlined closeout**: Added Tier-L fast landing for docs/`AGENTS.md`/`devtools/`-only changes, concurrent read-only reviews on idle worktrees, and silent omission of unnecessary Block 2 / Block 3 closeout prompts (including in-session sign-off without opening a new chat).

---

## v1.5.0 – v1.6.0 — 2026-12-11 – 2026-12-13

- **Incremental micro-rework & async review**: Added `resume_worktree`, `since_snapshot`, `*_review_start`, `workspace_status`, `worktree_cleanup(merged_only=True)`, and narrowed `resume_allowed_paths` history replay.
- **Zero-token wait & interactive dashboard**: Added strictly read-only `ai-bridge-wait` and upgraded `ai-bridge-watch` with interactive `top`-style controls, `--read-only` mode, structured stage heartbeats (`AI_BRIDGE_PROGRESS_FILE`), `command_category`, and cooperative `graceful` cancel (`AI_BRIDGE_PAUSE_FILE`).
- **Host verify-only & consistency test suite**: Added `run_kind=verify` with `tracked_tree_snapshot` mutation detection, strict 16-field Host receipt validation, and automated `test_skill_consistency.py` guardrails.

---

## v1.0.0 – v1.4.2 — 2026-12-09 – 2026-12-11

- Initial release of the portable `go-work` Agent Skill (Git & large SVN monorepo isolation) and zero-dependency `ai-bridge-mcp` supporting **Codex**, **Antigravity (`agy`)**, **Claude Code (`claude`)**, **OpenCode (`opencode`)**, and **DeepSeek Harness (`dsh`)**, including the `watch.py` terminal dashboard.
- Added `allowed_paths` scope checking, `candidate_digest` review binding, `candidate_inspect` and `content_digest` (`v1.4.1`), `cli-default` model sentinel, human-confirmed runtime outage fallbacks, untrusted-repository gates, and opt-in `mcp-full` Host landing with single-use `candidate_approve` GO receipts.
