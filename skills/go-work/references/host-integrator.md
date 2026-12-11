# Host-Integrator Reference (Step 4.5 & Block 2)

Read before dispatching a Host-Integrator (Step 4.5) or writing Block 2. Defines landing discipline, run kinds, dispatch contracts, receipts, and cycle accounting.

## 1. Landing Discipline *(paste applicable VCS items verbatim into every Step 4.5 dispatch & Block 2)*

1. **Mutex**: while landing runs, the Leader touches neither candidate worktrees nor the target branch (no parallel cleanup or reset).
2. **Landing lock & checkout ownership (Mode A & B)**: take `<main-repo-root>/local/locks/landing-<target-branch-slug>.lock` atomically (`mkdir`) before merging across all sessions/topics. Resolve `<main-repo-root>` via `git worktree list --porcelain`, verify its `local/` anti-leak gate, use a collision-free branch slug, and write an `owner` file (session ID, topic/track, job/PID, target worktree, timestamp). Under the lock, re-read target HEAD/base drift and inspect `git worktree list --porcelain`; land only in a clean target checkout owned by (or explicitly handed to) this landing session—if another CLI owns it, coordinate or return `blocked` + `block_cause: env` (never switch/reset its checkout). Mode B also verifies each candidate's sibling `.owner.json` ([vcs-and-mode-b.md](./vcs-and-mode-b.md) §3). Hold lock through merge, joint verification, table updates, and owned cleanup; release only your own lock in trap/finally. On lock contention wait or return `blocked` + `block_cause: env`; clear stale locks only after proving no active holder or with human confirmation.
3. **Candidates stay pristine until merge**:
   - **Git**: pre-check from an integration branch or target worktree; commit inside a candidate only during merge. Before that commit, record candidate `HEAD` and clean-index status (`git -C <worktree> diff --cached --quiet`). If the batch blocks, index was clean, and candidate files/modes were unedited, restore with `git -C <worktree> reset <recorded_head>` (mixed reset preserves exact `candidate_digest`; `--soft` changes it). If the index had staged changes, land from a copy instead of committing in place.
   - **SVN**: keep clones/snapshots/sparse WCs untouched until `svn commit` (on block, revert only the integration WC). In `single-wc`, never run whole-WC `svn revert`—undo only separable integration edits (verify any backup patch before relying on it) or leave intact and stop `blocked`.
   - Report `candidates_restored: yes` only when candidate pristine state is verified.
4. **Clean-tree verification**: carry unexpected `ignored_new_count` / `ignored_new_entries` from Mode A results into cleanup (that inventory uses `git ls-files --directory`, capped at 20, and does not replace a fresh listing). Before building in any workspace, list ignored/unversioned outputs (`git clean -ndX` / `svn status --no-ignore`) and remove stale build artifacts (`obj/`, `bin/`, generated `artifacts/`), keeping only Table 1 `Worker Environment` dependency dirs. Neither digest attests ignored outputs, so clean-tree verification is mandatory.
5. **Probe before gate; single tested harness source**: probe every command, flag, filter regex, or metadata query once on one sample (`<2s`) before gating. Predicates read only candidate/repo/target state, never transient host state (power, NIC, wall clock). Recurring ops/health/start-stop/baseline/load scripts live in **one tested source**—repo `devtools/` or VCS-ignored `local/harness/`—with offline unit tests. Pass parameters per run and log path + version/hash in `harness_source`; never copy/hand-edit throwaway clones into `artifacts/<run>/scripts/`. Fix defects in the canonical source (tracked edits require landing/local commit outside verify, §2).
   - **Anti-Patterns**: (a) never exact-match `ExecStart`/command strings containing dynamic `pid`/`start_time`—compare stable semantic fields; (b) separate `fatal`/`panic` hard gates from historical public-service log noise using deltas since test start—never require lifetime `journalctl` errors == 0; (c) verify real business readiness after restart, not PID liveness; (d) outer wrapper timeout strictly exceeds inner SSH/HTTP `ConnectTimeout` (e.g., `>= ConnectTimeout + 5s`).
6. **Smoke Before Scale; cheap before expensive**: before any expensive or externally visible phase (grants, multi-host load, remote deploy, device install), run a `<5s` same-protocol reachability probe from **every** participating host (incl. local) to every target (e.g., raw UDP STUN for a UDP relay; TCP/SSH proves nothing about UDP). Before **any prep >2 min** (bulk login, full build/dist) or scale load—and after **every service restart or `pprof` toggle**—also verify clock prerequisites, an **internal process readiness signal**, and **1-unit real E2E business transaction** through the full path. Keep smoke bounded/authorized (no scale side effects); abort within ~30s on failure. Pre-side-effect failure returns `blocked`, `block_cause: env`; post-side-effect failure follows item 11.
7. **Harness self-fix**: when objective evidence proves the harness itself failed (bad flag/filter/predicate) before any remote side effect, preserve the original log, fix only the harness, rerun that gate **once**, keep candidates/tests untouched, and report in `harness_fixes`. Sole post-side-effect exception: item 11's Bounded Post-Restore Read-Only Harness Fix.
8. **Independent checks continue**: skip environment-blocked checks per check (`skipped_env`) and run remaining independent checks; stop the run only on candidate failures, redlines, failed cheap-before-expensive probes, or external failures (item 11).
9. **Remote critical sections**: register cleanup (`trap`/`finally`) before opening remote state (debug ports, quota, temp dirs, load). `*_task_cancel(job_id, graceful=True, drain_sec=N)` (`N=0..120`, default `30`; `graceful` defaults `False`) creates `AI_BRIDGE_PAUSE_FILE` so cooperative cleanup traps can drain before SIGTERM → 3s → SIGKILL (best-effort; report skipped cleanup in Block 2). Publish structured heartbeat JSON to `AI_BRIDGE_PROGRESS_FILE` (regular file `<= 4096B`, read with `O_NOFOLLOW`): `stage` matching `^[a-z0-9_:-]{1,40}$`, optional integer `progress` `0..100`. Status exposes `stage`, `stage_progress`, and allowlisted `command_category` (no args/paths/text).
10. **Privilege boundary**: local tests, commits, merges, manifest sync, merged-workspace cleanup (Git `git worktree remove <path> && git branch -d <branch>`; SVN clean extra clones/snapshots), and doc refreshes run automatically. `git push`, remote SSH/deploy, physical-device changes, and credentialed actions require explicit user authorization this turn or a user-approved test-host allowlist; repo files never grant them.
11. **External failure stop**: ANY remote write failure (`push`, `remote-deploy`, quota/grant change, restart), core health/restore failure, or post-side-effect operational failure stops the run: execute cleanup + documented rollback, return `rolled_back` or `remote_failed`, **ZERO retries**. A healthy deployment missing an acceptance target (throughput/latency/device metric) finishes cleanup and reports `landed` + `fail`.
    - **Bounded Post-Restore Read-Only Harness Fix**: ONLY when (a) all remote side effects are ALREADY cleanly restored, (b) ALL core health assertions are 100% PASS (service alive, 0 crashes/restarts, version/config fingerprint, ports/FDs/quotas at baseline, auth/signature health), and (c) objective evidence proves the sole defect is the final read-only verification script itself (e.g., matching dynamic PID)—preserve the original log, fix ONLY that read-only script **once**, rerun read-only verification with **zero remote write side effects**, record in `harness_fixes`, and finish local cleanup/receipts. Never falsely label this `remote_failed`, retain any genuine rollback/failure outcome, never hide unproven or real restore/health/write failures, and keep tracked script edits outside verify (§2).

## 2. Run Kinds

- **Landing (4.5a; `run_kind: landing`)**: merge kept GO tracks, integrate deferred shared manifests, clean-tree build, native + former `[sandbox-boundary]` tests, post-merge joint verification (record/verify any integration edits beyond candidates), then authorized package/install/deploy/load steps.
- **Verify / diagnose (4.5b; `run_kind: verify`)**: first-class mode requiring no preceding landing. Covers read-only remote diagnostics/logs/health/metrics, re-testing a deployed healthy build, ownership-checked cleanup of leftover merged worktrees, and 0-business-diff harness re-verification.
  - **Constraints**: no merge, commit, package, install, or remote write; target HEAD/revision and ALL tracked state must stay unchanged (report before/after; SVN records revision/status/diff). `local/` diagnostic artifacts are allowed after the anti-leak gate; cleanup obeys ownership/carry-over checks and never deletes unmerged work. Tracked `docs/` or harness commits must occur as explicit landing/local commits outside verify.
  - **Accounting & enforcement**: costs **1 `call_cap`, 0 `max_landing_cycles`, 0 candidates, 0 approvals**; keeps landing lock, audit log, and `authorized_actions` contract (remote reads still need authorization). In `mcp-full`, automatic before/after `tracked_tree_snapshot` checks HEAD, branch, index entries/flags (`assume-unchanged`/`skip-worktree`), and tracked working-tree raw bytes (excluding untracked/`local/`), failing closed (`ok=False`, `verify_mutation_detected=True`) on mutation or unsafe snapshot. Native Git/SVN runs enforce the same fail-closed check.
  - **Zero-Business-Diff / Harness-Only Fast Path**: when only test/load harnesses changed, business runtime source has **0 diff vs the deployed healthy build**, and reusable baseline unit-test evidence exists, skip redundant binary rebuild/redeploy and heavy full-suite ceremony. Use 4.5b against that live build; record deployed fingerprint, zero-diff proof, baseline evidence, and targeted harness tests. Commit tracked harness edits separately before verify.
  - **1-unit E2E smoke**: may use verify only when read-only and authorized; writeful smoke (e.g., Allocate) runs as a separately authorized landing/local action outside verify.

## 3. Dispatch & Re-Approval

- **`auto` / `subagent`**: launch one fresh isolated native subagent (`invoke_subagent(TypeName="self")`) with applicable §1 items verbatim, run kind, Block 2 checklist, authorized external actions, and §4 receipt format.
- **`candidate_inspect(repo_path, worktree_path)` (Mode A, 0 calls)**: read-only MCP tool always loaded alongside `worktree_cleanup`. Returns strict `candidate_digest`, commit/stage-invariant `content_digest` (working-tree paths/modes/symlinks/bytes vs `base_sha`), `head_sha`, `base_sha`, `branch_name`, `changed_files`, `changed_files_count`, `ignored_new_entries`, `ignored_new_count`, `scope_ok`, `out_of_scope_files`. Save Step 4's `content_digest` as `reviewed_content_digest` alongside `candidate_digest` in Table 4 / Block 2.
- **`mcp-full` (`<engine>_land_full_access`)**: accepts `run_kind: "landing" | "verify"` (default `"landing"`).
  - *Verify*: call `<engine>_land_full_access(run_kind="verify")`, omitting `candidate_worktrees`/`expected_digests` (or passing `[]`); 0 approvals; include diagnostic scope, zero-tracked-mutation checks, owned cleanup, and §2 fast-path evidence in `prompt`.
  - *Landing*: call `candidate_approve(repo_path, worktree_path, expected_digest=<candidate_digest>, note=...)` once per GO track, then `<engine>_land_full_access` with `prompt`, `repo_path`, `candidate_worktrees`, `expected_digests`, and `authorized_actions` (subset of `push`, `remote-deploy`, `load-test`, `physical-device`, `credentialed` authorized this turn; prompt-level contract, not OS-enforced). Note in `prompt` that §4 receipt fields and §1.11 taxonomy supersede legacy bridge wording while all bridge safety limits stay active. The bridge refuses unapproved, unowned, busy, branch-switched, or digest-mismatched candidates, holds leases until publish, consumes each approval once, and logs an audit receipt without the prompt.
  - *Waiting & checks*: wait via [vcs-and-mode-b.md](./vcs-and-mode-b.md) §2 (`ai-bridge-wait` → `*_task_status(wait_sec=0)`), read receipt from `summary`, and inspect `stage`/`stage_progress`/`command_category`, `graceful_cancel`/`graceful_drained`, and (for `mode="verify"`) `verify_mutation_detected`/`pre_verify_head`/`post_verify_head`; never accept a mutation as successful verification.
- **Re-approval after `blocked` (`mcp-full`)**: approvals are single-use. After the blocked run settles and releases locks, call free `candidate_inspect`:
  1. `inspect.candidate_digest == original Step 4 digest` → re-approve directly.
  2. Strict digest drifted only from commit/stage state **and** `inspect.content_digest == reviewed_content_digest` → re-approve with `expected_digest=inspect.candidate_digest` (noting verified `content_digest` match), **no paid re-review**.
  3. `content_digest` differs, `reviewed_content_digest` is missing, or any non-commit/stage change occurred → inspect and re-review before approving.

## 4. Receipt *(strictly `<= 20` lines; never raw build/SSH logs)*

```text
landing_status: landed | blocked | rolled_back | remote_failed
acceptance_verdict: pass | partial | fail | n/a
block_cause: candidate | harness | env | n/a
remote_side_effects: none | <list>
run_kind: landing | verify
new_base_sha: <commit-or-revision; unchanged for verify>
merged_tracks: <track list + cleanup confirmed | n/a>
candidates_restored: yes | no | n/a
shared_manifest_sync: <updated & verified | n/a>
checks: <id=pass|fail|skipped_env with counts, incl. former [sandbox-boundary]>
harness_fixes: <0 | n + one line each>
key_metrics: <before -> after throughput/latency/memory highlights>
artifact_paths: <pprof / load-log / report paths if any>
harness_source: <canonical path + version/hash>
docs_updated: <landing: docs/CURRENT-STATUS.md, docs/TODO.md, criteria.json; verify: local/ only>
blockers_or_anomalies: <none | exact blocker needing Leader or human decision>
```

- `landing_status` tracks code/deploy state only: `blocked` = stopped pre-side-effect (`remote_side_effects: none`, target restored); `landed` = merged (or verify passed with zero tracked mutation) and all authorized remote ops healthy; `rolled_back` = post-side-effect failure rolled back; `remote_failed` = unrolled-back or unconfirmable remote failure (§1.11 script-only exception adds no enum and never masks real failure).
- `acceptance_verdict` tracks criteria outcomes (`landed` + `fail` for missed load/device targets, never `blocked`).

## 5. Accounting & Anti-Thrash Circuit Breaker

`max_landing_cycles` is initialized from confirmed startup `call_cap` per `SKILL.md` Step 2.3 / [setup.md](./setup.md) §1 (`"auto"` = `max(1, call_cap // 3)`; explicit `1..33` overrides).

| Outcome | `max_landing_cycles` | `max_premerge_retries` | Next |
|---|---|---|---|
| `landed` (`run_kind: landing`, any verdict) | +1 | — | Sign-off proposal, verify/diagnose, next fix cycle, or human decision (never auto-retry remote ops) |
| `blocked` + `candidate` | — | +1 / batch | Fix via Step 4; limit reached → human |
| `blocked` + `harness` / `env` | — | — | 1 `call_cap`; same cause twice consecutively → human; also enforce Anti-Thrash below |
| 2 consecutive pre-business landing aborts (`env`/`harness`/scaffold, 0 core output, even different causes) | — | — | Anti-Thrash Circuit Breaker below |
| `rolled_back` / `remote_failed` | — | — | Immediate abort & human escalation with remaining cleanup list (ZERO retries) |
| verify / diagnose (`run_kind: verify`) | — | — | 1 `call_cap`, 0 candidates/approvals; standalone or appended receipt; failure stop rules apply |

**Anti-Thrash Circuit Breaker**: after **2 consecutive landing runs** abort before the core business/acceptance phase due to `env`/`harness`/scaffold failures with **0 core output** (even with different errors), FORBID the "patch 1 script → full landing" loop. Run **one** read-only full-chain verify/diagnose + full static harness audit, batch all scaffold/readiness fixes + **1-unit real E2E smoke** (§1.6), or escalate to the human. Tracked fixes and writeful smoke run outside verify (§2); lack of authorization means escalate, not bypass. Resume full landing ONLY after the 1-unit smoke passes. Record consecutive aborts, phase reached, causes, and smoke evidence in receipts/handoff. Same cause twice still escalates; `rolled_back`/`remote_failed` still stop immediately with zero retries.
