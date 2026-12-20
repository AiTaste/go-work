# Local Host Integration (HL)

Read for Step 4.5 and Block 2. Include applicable §1 rules verbatim in the Host dispatch or handoff landing checklist. Load [host-remote.md](./host-remote.md) only for Tier-R runs.

## 1. Local Landing Discipline

1. **Mutex** — During landing or verify the Leader touches neither landing candidates nor the target branch. No parallel cleanup or reset. During **landing** only, disjoint sibling worktrees may continue under the A-01 isolation gate in [vcs-and-mode-b.md](./vcs-and-mode-b.md) §2; `verify` stays serialized against active nested Workers.
   - Check every active sibling's actual workspace and mutable artifacts, including default `local/worktrees.*`, native worktrees and explicit ignored in-repo `worktree_root` paths. Prefer external paths via a validated `AI_BRIDGE_WORKTREE_ROOT`. Require proof that all Host build, test, lint, packaging, inventory and cleanup commands in `AGENTS.md` explicitly exclude every in-repo sibling path. Otherwise serialize with the affected sibling. Never clean these paths as build outputs.
2. **Landing lock & checkout ownership** — For Mode A and Mode B, locate the shared main root with `git worktree list --porcelain` (SVN uses the shared integration root). Check that `local/` is ignored and untracked. Use the canonical SHA-256 slug rule in [vcs-and-mode-b.md](./vcs-and-mode-b.md) §3.
   - Acquire `<main-repo-root>/local/locks/landing-<target-branch-slug>.lock` by atomic `mkdir` across topics and sessions. Never mix `flock` and `mkdir` on the same resource. Publish an `owner` file by temp file + rename inside the lock containing `owner_token=<token>` (unique ownership token) alongside session, topic/track, job/PID, target checkout and timestamp lines (or a single bare `<token>` line).
   - Under lock, recheck HEAD/revision, drift and checkout identity. For Git, require a clean target checkout owned by or explicitly handed to this session and verify Mode B `.owner.json` candidate sidecars; never switch or reset another session's checkout. For SVN `single-wc`, verify only authorized, reviewed changelist changes are present (retain serialized metadata operations and never revert the entire checkout). On contention wait or return `blocked` + `block_cause: env`. Break stale locks only with proof of inactivity or human confirmation.
   - Hold through joint verification, ledger and doc updates and owned cleanup. Release in trap/finally only after verifying the `owner` token still matches this acquisition.
3. **Candidates stay pristine until merge** — Pre-check from an integration copy or target. On a pre-side-effect block restore the target and candidates. Report `candidates_restored: yes` only after verification.
   - Git — Record candidate HEAD and check `git diff --no-ext-diff --cached --quiet` there. With staged edits land from a copy. Commit in place only at merge. If blocked after that commit, only with a previously clean index and unchanged files/modes, prefer `git reset --mixed <recorded_head>` there to restore the exact digest. A soft reset leaves staged changes.
   - If the target rolls back and the candidate remains committed, record its new HEAD and report the change. Pure promotion of reviewed edits preserves narrowed `resume_scope_ok` when working bytes and committed tree for those pre-existing paths match the pre-resume snapshot. Recheck scope and re-approve per §3.
   - **Drifted base** — If early landing advances the target from `B0` to `M1`, verify the candidate's original `B0` is an ancestor of both tips. Inspect `B0..M1` for semantic conflicts even on disjoint paths. Require a clean ancestry-preserving three-way merge onto `M1` (prefer `--no-ff`, valid fast-forward allowed). Never rebase a bridge candidate in place. Its `allowed_paths` checks and digests depend on `B0`.
   - For staged candidates materialize the full reviewed surface in an integration copy on the original `base_sha`, including committed, staged, unstaged and untracked changes. Before merging, prove exact equivalence against that base and the reviewed content using the full diff and §3 evidence. Verify the candidate's contribution on the landed target separately from legitimate drift and reviewed integration edits. Only then reconcile the original to a clean merged state for cleanup. If either proof fails, preserve the original untouched and block.
   - If local joint verification exposes a cross-track failure on `M1` that cannot be reproduced on `B0`, restore and block per §4. After settlement, within retry limits, create a replacement worktree on verified `M1` with a generation-qualified branch (`ai-bridge/<topic>/<track>-r2`). Require fresh full-surface review against `M1`. Discard the superseded `B0` candidate only after verified carry-over and ownership checks.
     The replacement manifest starts at `resume_count=0` and governs the bridge cap only for that generation. Preserve the logical track ID and batch retries in the handoff. Its cumulative logical-track rework count governs workflow limits and escalation across replacements without reset.
   - SVN — Preserve clones, snapshots and sparse working copies until commit. On block revert only integration changes. In `single-wc` never revert the entire checkout. Undo only separable integration edits with verified backups, otherwise preserve it and report `blocked`.
4. **Clean-tree verification** — Carry unexpected `ignored_new_count` and `ignored_new_entries` forward. The collapsed inventory defaults to 20 unpaginated entries (paginatable via `candidate_inspect` `list_offset`/`list_limit`) and neither digest covers ignored outputs. Before each build inspect `git clean -ndX` or `svn status --no-ignore`. Clear only identified stale build outputs within authority. Preserve dependency directories listed in `AGENTS.md`.
   - Apply A-01 (§1.1) before inventory or cleanup. For nested concurrency, explicitly exclude `local/` and every other in-repo sibling workspace and mutable artifact, including any ignored custom `worktree_root`, from both operations. If exclusions cannot be verified, serialize with the affected sibling. Never clean default or native worktrees, custom workspaces, sibling artifacts, `local/locks/` or `local/` ledgers as build outputs.
5. **Mandatory Step 0 Fail-Fast Environment Pre-Check** — Start every Host landing under lock with these lightweight checks before candidate merges or heavy tests, including fast paths and retries.
   - Check main working tree status (`git status` or SVN equivalent) and pre-existing git-ignored caches and build outputs against closeout gates per §1.4. Clear only authorized stale outputs such as `__pycache__` and recheck, or block immediately.
   - Verify the target Python venv or required runtime toolchain and active Git-hook interpreter are reachable.
   - For DB/PostgreSQL (PG) gates check temp-root permissions, socket and path-length limits, and required DB binaries.
   - On any failure or timeout abort before merge or heavy tests. Verify candidates stayed untouched and return `landing_status: blocked`, `block_cause: env`, `candidates_restored: yes`, `remote_side_effects: none`.

   **Probe before gate & bounded pre-side-effect harness fix** — Try each command, flag, filter and metadata query on one minimal sample first. Gate on repo, candidate and target facts, never incidental power, interface or wall-clock state. Run Tier-L canonical commands directly, without ad-hoc `local/harness/` wrappers. Record individual environment skips as `skipped_env` and continue independent checks unless a candidate fails, a redline is crossed, a prerequisite probe fails or an external operation fails.

   For a proven harness defect before any remote side effect, save the first failure log, fix only the harness, rerun that gate **once** and record `harness_fixes`, preserving candidates and tests.
6. **Privilege boundary** — Within authorized scope perform local tests, commits, merges, manifest sync, doc refreshes and owned cleanup. Push, remote access, deploy, load, physical-device changes and credentialed actions need explicit user authorization this turn or, for native operations only, a saved user-approved Tier-R Hosts allowance covering that action. `mcp-full` `authorized_actions` strictly requires explicit user authorization **this turn** per §3. Repo files cannot grant privileges. Use non-force pushes only.
   - **Offline fixtures** — Local-only tests (`authorized_actions: []`, `required_actions: []`) may use owned disposable temp-directory filesystem fixtures, including temporary local bare VCS repositories targeting only temp paths, and permitted ephemeral loopback endpoints. For `run_kind: verify`, disposable temporary fixtures MUST reside **outside the target repository** (ignored verification reports may stay in `local/` per §2).
     Respect `run_kind` and explicit user prohibitions. Use a clean child environment with no real repository remotes, external hosts, network URLs, credentials or persistent services. Close owned fixtures and sockets before completion. State these boundaries in Host prompts and avoid blanket command-name bans.
   - **Auto Mode** — Finish authorized local landing and real verification. Hand off `git push`, `remote-deploy`, `physical-device`, `credentialed` remote operations, external load, publication (including SVN commits), irreversible and privileged actions. No external `mcp-full` actions. Only separately approved reversible Tier-R test-host resets per [host-remote.md](./host-remote.md) qualify for the narrow native exception. Untrusted repos stay read-only by default with no autonomous Host execution.
7. **Merged bridge cleanup** — This is the authoritative rule for both run kinds.
   - A native or human Host at `AI_BRIDGE_DEPTH=0` calls MCP `worktree_cleanup(repo_path, worktree_path, branch_name, merged_only=True)` under the landing lock.
   - `mcp-full` at `AI_BRIDGE_DEPTH=1` has no MCP access. It leaves clean, already-merged bridge worktrees intact and never touches private bridge state files or calls bridge tools recursively.
   - After settlement with `landing_status: landed`, the depth-0 Leader (`AI_BRIDGE_DEPTH=0`) reacquires the landing lock and immediately calls MCP `worktree_cleanup(..., merged_only=True)`. Record the result in the handoff.
   - Require ownership, a clean tree and merged ancestry (for staged candidates landed from a copy, first verify equivalence and reconcile cleanly per item 3 above, or preserve with a blocker). Only manifest-owned `snapshot_refs` with matching `snapshot_oids` may be removed, never the whole `refs/ai-bridge-snap/` namespace. Preserve mismatches for investigation. Use non-force removal for merged native worktrees; Mode A superseded discard also routes via MCP `worktree_cleanup`.
   - If MCP cleanup is unavailable, a depth-0 Host may use `git worktree remove <path> && git branch -d <branch>` only with explicit human approval, the same checks, proof of no snapshot refs and reconciled manifest ownership (so stale active manifests cannot keep `workspace_status` busy). Clean owned SVN copies only after evidence is saved.

## 2. Local Run Kinds

**Evidence for landing and verify** — Check affected behavior within the run's authority. Follow the Design Brief and freshness rules in [handoff-and-tables.md](./handoff-and-tables.md) §1. Reuse fresh equivalent evidence across overlapping checks. Repeat only when independent runs are required.

- Connect the real changed endpoints in the primary flow. Feed actual producer output to the real consumer and assert the observable result, including UI rendering. Mock only unaffected external dependencies.
- For core algorithm changes, preprocessing changes or tighter policies, filters or gates, run both a real normal sample and a real failing sample from fresh raw input through the full chain to final output. Assert the expected result or rejection for each. Never substitute cached intermediates or prior outputs.
- For config migrations, use a non-secret sentinel and the actual launch path to verify propagation to **each affected child** at the point of use. Never expose secrets. Run local service readiness checks only when authorized and outside verify.
- Check the final shipped artifact on the intended target. Exercise new interactions and observe their effects. Source checks, build success and startup alone cannot establish acceptance. Record missing evidence per §4.

### Landing (4.5a)

Start every landing with the mandatory Step 0 Fail-Fast Environment Pre-Check (§1.5) under lock. On failure block before candidate merges or heavy verification.

For the intermediate single-Worker path, land once after Leader GO. Otherwise batch compatible `go_ready` tracks. Land early to unblock downstream work or reduce drift within budget and A-01 isolation. Checkpoint per [handoff-and-tables.md](./handoff-and-tables.md) §1 and obtain each `mcp-full` `candidate_approve` just before batching per §3. For `run_kind: landing`, verify GO candidates natively before merge. Skip duplicate pre-merge full suites on an undrifted base with passing Step 4 evidence. Pre-merge evidence cannot replace post-merge joint verification.

Advance the scheduling baseline only after verified terminal settlement, a valid 16-field §4 receipt with `landing_status: landed`, confirmed batch membership, target `HEAD == new_base_sha` (SVN equivalent revision) and passing integration gates. Assess `acceptance_verdict` separately and recheck `criteria.json` freshness at every advance.

#### Parallel sharded post-merge verification

Run applicable gates in order, preserving the tier and fast-path rules below.

0. **Stage 0** — Run the mandatory Step 0 pre-check under lock (§1.5).
1. **Stage 1 (serial)** — Merge reviewed changes, sync deferred manifests, review every integration edit and run single-writer compile, build and code generation once on the combined result.
2. **Stage 2 (bounded parallel shards)** — Parallelize only proven-isolated local gate groups. Bound `max_parallel_shards × per-shard workers` per `AGENTS.md` and `host_profile`. Serialize when isolation or capacity is uncertain. Prefer the repo-tracked canonical sharded runner. A simple inline launcher may coordinate lightweight self-contained commands. No ad-hoc `local/harness/` wrappers.
   - Give each shard private short temp and cache directories, dedicated output and coverage files and, as needed, a runtime-assigned loopback port and isolated DB/PG data directory, socket directory, port and log. Use `PYTHONDONTWRITEBYTECODE=1` where applicable.
   - Register teardown before launching fixtures. Drain and gracefully stop PG and other services, then verify zero leaked owned processes. Any shard failure, timeout, missing summary or unverified teardown fails the whole verification. Before remote side effects, restore the target and candidates and report `landing_status: blocked`, never `rolled_back`.
   - Classify `block_cause` by evidence per §§1.5, 4 and 5. Use `candidate` for failing product or test assertions, `harness` for a proven launcher or harness defect eligible for the one-time bounded fix in §1.5, and `env` for disk, socket, DB or other infrastructure outages or unverified Host teardown. Charge only candidate blocks against `max_premerge_retries`. Count qualifying pre-business aborts toward the Anti-Thrash Circuit Breaker.
3. **Stage 3 (serial)** — Run timing, `perf:`, CPU-jitter-sensitive, Chromium/GUI and shared-lock suites serially per `AGENTS.md`.

Pack all shard results into the single `checks:` line of the 16-field receipt (≤20 lines), e.g. `checks: static=pass(12),node=pass(1103),pg1=pass(41)`. Link detailed shard logs in `artifact_paths`.

#### Evidence and gate selection

Record actual outcomes in the handoff and applicable criteria. Maintain the repo-wide Regression Matrix only for qualifying changes per [regress.md](./regress.md) §2. Apply the existing-doc rule in [handoff-and-tables.md](./handoff-and-tables.md) §2.

- **Tier-L (Local-only landing)** — Unless fast landing applies, run `AGENTS.md` canonical build/test commands directly **once post-merge**, including native and former `[sandbox-boundary]` checks. Forbid ad-hoc `local/harness/` wrapper scripts.
- **Runtime gates for both tiers** — Except on the docs-only fast path below, the Host runs repo-declared cheap mandatory runtime guards even outside the Worker slice. Workers keep L1 slice-targeted fast checks.
  - **Risk triggers override routine cadence.** Run L2 cross-module smoke (≤5 min) immediately on the merged result for shared contract changes, policy or filter changes, config or process changes, core algorithm or gate changes, or the first integration across tracks. Use the canonical `AGENTS.md` command or the smallest equivalent integration check if none is defined.
  - Otherwise, large repos with routine L2 enabled run it every 2–3 landing cycles during Step 4.5a. Record the last run in the handoff. L3 full `/go-work regress` stays opt-in. Preserve all required gates.
- **Docs-only / retro / devtools fast landing** — Use this Tier-L path when changes are limited to docs (including a single report), standalone `devtools/` helper scripts or `AGENTS.md` updates, including those from `/go-work retro`. Require **0 business-runtime and 0 existing test-suite diff** across the entire landing.
  - Run only each new or edited script's `--self-test` and targeted doc/link/contract checks for affected files as post-merge joint verification. Never re-run slow full regression suites. Record the zero-diff proof and results.
  - The Host-Integrator must never hand-write `unittest` stdout regex parsers. Use the process exit code and native final summary line directly.
- For an authoritative custom release playbook or non-standard multi-worktree layout, explicitly follow the repo's documented playbook/layout, preferring a native subagent or Block 2 manual handoff if generic `mcp-full` cannot use it. Preserve the privilege boundary.
- **Tier-R** — For remote, multi-host, load, deploy or physical-device operations, also follow [host-remote.md](./host-remote.md) §§1–4. Verify the merged build before authorized packaging, installation or deployment.

### Verify / diagnose (4.5b)

- `run_kind: verify` works without prior landing. Budget **1 `call_cap`, 0 `max_landing_cycles`, 0 candidates, 0 approvals**. Keep the landing lock, audit log and `authorized_actions`. Even remote reads need authorization.
- Permit diagnostics and retesting. Keep the Regression Matrix unchanged in either placement. Inside an `mcp-full` child, restrict cleanup to ownership-checked, idle, already-merged non-bridge worktrees. For bridge worktrees follow §1. Never remove active or unmerged work. No merge, commit, branch change, package, install, tracked edit or remote write. Keep disposable temporary test fixtures outside the target repository (§1.6); keep ignored verification reports in `local/` after the anti-leak check. Tracked harness and doc edits require separate landing or local commits.
- Require unchanged HEAD/revision and tracked state. In `mcp-full` automatic before/after `tracked_tree_snapshot` checks HEAD, branch, index entries/flags (including `assume-unchanged`/`skip-worktree`) and tracked working bytes. Unsafe snapshots or mutations fail closed. Inspect `verify_mutation_detected`, `pre_verify_head` and `post_verify_head`. Enforce equivalent native checks, including SVN revision, status and diff.
- **Zero-business-diff fast path** — For harness-only changes with zero runtime diff vs a healthy deployed build and reusable baseline unit tests, skip rebuild, redeploy and duplicate full suites. Log deployed fingerprint, zero-diff proof, baseline results and targeted harness checks. Older refs remain stale for acceptance. Allow only authorized read-only smoke here. Writeful smoke requires a separate authorized landing or local action.
- **Requirements-first verification (Evaluator Option A)** — Use for critical UI/user-flow milestones, never per Worker slice. Skip docs, routine internal refactors and ordinary bug fixes. Prefer reusing a planned independent verify or qualifying `/go-work regress` run (0 extra calls). A separate `run_kind: verify` costs **1 `call_cap`, 0 `max_landing_cycles`, 0 candidates, 0 approvals**. No new MCP tool, mandatory Step 4.6 or new persistence schema. Keep all verify limits above. No merge, commit, tracked edit, remote write or expanded `authorized_actions`. Require unchanged HEAD, index and tracked state.

  **Phase 1** — Give a fresh context only the original user goal, a Leader-stripped `{id, criterion}` view, target ref and runtime details, authorized startup and access instructions, and operational safety limits. Omit `status` and `evidence`. Check the criterion text itself for prior pass claims and exclude them from the view. Withhold the full handoff, full `criteria.json`, Worker self-reports, Reviewer GO, implementation details and prior results or test-pass claims until scenarios are frozen.
  If the Host cannot isolate context or prior conclusions are visible, label it “requirements-oriented review (limited independence)”. Never claim strict blind evaluation in that case.

  1. Derive scenarios from the user goal and `{id, criterion}`. Cover the core happy path, failure/boundary path and state-transition/recovery path in proportion to risk.
  2. Freeze scenarios, expected outcomes and evidence requirements before reading Worker or Reviewer reports or prior results.
  3. Execute authorized real-target actions and record actual behavior and evidence.
  4. Compare the observations against existing claims.
  5. Return the existing 16-field §4 receipt with criterion IDs in `checks`, evidence paths in `artifact_paths` and coverage gaps or deviations in `blockers_or_anomalies`.

  The verifier reports findings to the Leader and must never direct Workers or start a second independent rework loop. The Leader verifies and classifies findings and routes confirmed defects through existing rework rules.

## 3. Dispatch, Re-Approval & Capabilities

Open every landing dispatch, including retries, with the mandatory Step 0 Fail-Fast Environment Pre-Check (§1.5) under lock before candidate merges or heavy verification.

- For heavy native builds (SwiftPM/Xcode, dotnet/WPF, real PTY or multi-Python hosts), `local/go-work.json` may tighten `host_integrator` one way only from `"mcp-full"` to `"auto"` or `"subagent"`. Never override the user’s `"manual"` or upgrade to `"mcp-full"` (security invariant #4). Ignore other project overrides of this key.
- Read optional `host_profile` from ignored `local/go-work.json` on every brief and retry ([setup.md](./setup.md) §1). It is advisory only and grants no credentials or exceptions.
- For `auto` or its alias `subagent`, send one fresh isolated native subagent the applicable §1 rules, run kind, Block 2 checklist, authorized actions and §4 receipt. For requirements-first Phase 1 verify (§2), defer implementation-bearing Block 2 checklist items, digests and prior results until after scenarios are fixed. If unavailable or set to `manual`, hand off remaining Host work in Block 2.
- Free `candidate_inspect(repo_path, worktree_path)` checks idle ownership and returns identity, branch, base/HEAD, changed and ignored files/counts, `scope_ok`, `out_of_scope_files` and, for narrowed rework, `resume_scope_ok`. Resolve any scope failure before approval. In the handoff record the strict `candidate_digest` against the reviewed base and save the commit/stage-invariant `content_digest` as `reviewed_content_digest`. The latter binds paths, modes, symlink targets and working bytes.
- **Host prompt** — Use bridge-provided digests for Mode A. Never ask the Host to calculate or reconstruct a digest manually. Return missing or mismatched evidence to the Leader for inspection and re-approval. Never unset `HOME`, empty it or point it at an empty directory to work around environment failures.
- **Capability boundary** — Use `mcp-full` only with user opt-in, `AI_BRIDGE_ALLOW_FULL_ACCESS=1` and a loaded `<engine>_land_full_access` tool (plus loaded `candidate_approve` for landing; exposed only on Codex and Claude). Outside Auto Mode report unavailable service and fall back to native `auto` only with user confirmation. Follow [setup.md](./setup.md) §3. Check the bridge’s live `tools/list` before approval or dispatch. Reject older versions, mixed interfaces and aliases.
- **Auto Mode** — Respect `host_integrator: "manual"` through GO and emit Block 2 for manual landing. Require `required_actions: []` and `authorized_actions: []` for local-only `mcp-full`. Hand off external needs. Stop and report live version/schema or required capability gaps. Only for unavailable `mcp-full` service and independently supported local-only landing, switch to native `auto` for this session without config edits per [setup.md](./setup.md) §4. Give a one-line non-blocking notice. Require settled jobs, ownership, isolation, scope, digest, review, trust and authorization checks. Preserve candidates if any check is unavailable.
- `mcp-full` runs unsandboxed under `minimal_env` + `AI_BRIDGE_DEPTH=1`. Authorized actions may use explicitly passed credentials via `AI_BRIDGE_FULL_ACCESS_PASS_ENV` / `SSH_AUTH_SOCK`. For interactive auth, host proxy needs or nested bridge or multi-CLI tests, switch to native only with explicit user confirmation. Recursive bridge calls are refused.
- **Landing and verify** — Require separate `required_actions` and `authorized_actions` arrays and confirm that both arrays list `remote-read` in their item enums. Stop if required but unsupported. Declare all needs in `required_actions` before dispatch. Use `[]` for local-only runs. Authenticated remote reads need both `remote-read` and `credentialed` in both arrays.
- Stop on missing, incomplete, hidden or malformed schemas. No fallback for hidden or malformed schemas, missing consent or required new capabilities. Never strip fields or retry under a weaker contract. Check both enums for `push`, `remote-deploy`, `load-test`, `physical-device` and `credentialed` too. Add `credentialed` independently for authentication. Remote reads always require `remote-read` in both arrays. Verify never permits remote writes, even with authorization.
- List only external actions the user explicitly authorized **this turn** in `authorized_actions`. Needs never grant permission. Block before work if any required action lacks authorization. This prompt contract has no OS enforcement. Existing saved Tier-R Hosts allowances apply only to native operations, bounded Leader probes and Auto Mode reversible resets, never to `mcp-full` `authorized_actions`.
- **Timeout** — `timeout_sec` defaults to `3600s`, max `7200s`. Do not clamp it to `600s` or shorten heavy rework below `worker_timeout_sec` (default `3600s`, max `7200s`).
- **Landing** — Call `candidate_approve(repo_path, worktree_path, expected_digest=<candidate_digest>, note=...)` once per GO track. Supply `repo_path`, `prompt`, ordered `candidate_worktrees` and matching `expected_digests`. Include applicable §2 evidence requirements and runtime gates in the landing prompt, including risk-triggered L2 and post-merge joint verification. Ownership, branch, idle and digest checks precede launch. Leases last through publication. Approvals are single-use. The audit log omits the prompt.
- **Verify** — Pass `run_kind="verify"`, omit both candidate arrays or pass empty arrays and include §2 checks and diagnostic scope in the prompt.
- Wait per [vcs-and-mode-b.md](./vcs-and-mode-b.md) §2 and inspect status, cancel fields and `summary`.

Every started resume invalidates previous approval even if the digests are identical. Reinspect, complete Step 4 including applicable delta review and obtain fresh approval before landing.

After `blocked`, wait for settlement and lock release, then inspect again. The following shortcuts require proof that no resume started since review. Re-approve an identical Step 4 digest directly only when both `candidate_digest` and `content_digest` match Step 4 receipts. For drift solely from commit/stage state with `inspect.content_digest == reviewed_content_digest` and the same base, document equality and re-approve with `expected_digest=inspect.candidate_digest` without paid review. On drift with missing or different content evidence, or any other change, inspect and re-review before approval.

After target rollback, a candidate commit alone preserves narrowed `resume_scope_ok` only for unchanged pre-existing paths whose working bytes and committed tree match the pre-resume snapshot. If the candidate stays committed, recheck scope and both digests, follow the re-approval rules above and use the inspected committed state as the next resume baseline. Never clear unresolved violations by committing.

## 4. Receipt

Return one final non-fenced receipt block of at most 20 lines without raw logs. For `mcp-full` bridge runs, check automatic `receipt_valid`, `receipt_missing_fields` and `summary_truncated`; for native or manual Host runs validate the same 16 fields directly. Resolve incomplete receipts before claiming success. Field presence alone cannot prove acceptance.

```text
landing_status: landed | blocked | rolled_back | remote_failed
acceptance_verdict: pass | partial | fail | n/a
block_cause: candidate | harness | env | n/a
remote_side_effects: none | <list>
run_kind: landing | verify
new_base_sha: <commit-or-revision; unchanged for verify>
merged_tracks: <track list + cleanup confirmed | cleanup deferred to depth-0 Leader | n/a>
candidates_restored: yes | no | n/a
shared_manifest_sync: <updated & verified | n/a>
checks: <id=pass|fail|skipped_env with counts, incl. former [sandbox-boundary]>
harness_fixes: <0 | n; single-line summary each>
key_metrics: <before -> after throughput/latency/memory highlights>
artifact_paths: <pprof / load-log / report paths if any>
harness_source: <canonical path + version/hash>
docs_updated: <landing: criteria.json + active Regression Matrix (docs/REGRESSION-MATRIX.md or local/regression-matrix.md) or existing repo status/backlog docs if synced | none; verify: local/ only>
blockers_or_anomalies: <none | exact blocker needing Leader or human decision>
```

`landing_status` describes integration and operational health. If a pre-merge or landing gate fails before remote side effects, report `blocked` with `block_cause`, restore the target and candidates per §1 and record `remote_side_effects: none`. Healthy integration or unchanged successful verification is `landed`. Assess acceptance independently.

| `acceptance_verdict` | Evidence and action |
|---|---|
| `pass` | All required scenarios ran and passed on this ref with fresh real-target evidence. Update criteria per the [evidence rules](./handoff-and-tables.md) §1. |
| `partial` | Environment or authorization limited required scenarios, or required evidence is missing or stale. Mark missing checks `skipped_env` with reasons. If the required real target was unreachable, record zero coverage and why. Keep affected criteria `blocked` or `pending`. Never close milestone sign-off on partial coverage. |
| `fail` | Real evidence shows any required criterion unmet. A healthy landing stays `landing_status: landed` with `acceptance_verdict: fail`. |
| `n/a` | Pure diagnostics with no applicable acceptance targets only. Never use for unreachable or unverified requirements. |

`fail` takes priority over `partial`. List uncovered items separately. An unreachable required target with zero failed assertions must never count as `pass`. All 16 fields prove structure only and never establish user-goal acceptance.

## 5. Accounting

Initialize `max_landing_cycles` from the chosen cumulative budget per [setup.md](./setup.md) §1. Each Host run costs one call. At limits log spend and next cost. Outside Auto Mode offer top-up or closeout. At either limit in Auto Mode stop new dispatches, settle outstanding jobs and never self-top-up. Apply Step 5 omission rules even at budget limits. At `max_premerge_retries` stop that batch and hand off without resetting retries.

| Outcome | Landing cycles | Premerge retries | Next action |
|---|---|---|---|
| `landed` on landing, any verdict | +1 | — | Sign-off proposal, diagnosis, new fix cycle or human decision |
| `blocked` + `candidate` | — | +1 per batch | Step 4 fix up to `max_premerge_retries`, then human |
| `blocked` + `env` or `harness` | — | — | Track causes and pre-business aborts |
| `rolled_back` or `remote_failed` | — | — | Stop immediately, ZERO retries, escalate with outstanding cleanup |
| Verify / diagnose | — | — | Report findings, apply the same failure stops |

**Same-cause equivalence key** — Normalize `fault_id + phase` to the same concrete underlying fault at the same workflow phase, independent of diagnostic wording. Omit secret values. Two consecutive matching keys → human outside Auto Mode. In Auto Mode stop that route and apply Step 2 only to peripheral blockers. Hand off other repeated failures. Reset only on human intervention or clean progress past that phase. Different faults still count toward the universal Anti-Thrash Circuit Breaker below.

**Auto Mode 2-Strike** — After two identical consecutive peripheral blockers or local workaround rollbacks, check physical limits and switch once to the best viable alternative topology within `call_cap`. Log the decision, give a one-line non-blocking pivot notice and keep all security, test and acceptance gates including the breaker below. Stop and hand off on exhaustion or a required human action. Never retry `rolled_back` or `remote_failed`.

**Universal Anti-Thrash Circuit Breaker (Tier-L & Tier-R)** — After **2 consecutive landing runs** abort before business acceptance due to `env`, `harness` or scaffolding with **0 core output**, even with different causes, stop full landing attempts:

1. Run one read-only full-chain verify/diagnose and a full static harness audit.
2. Batch all scaffold and readiness fixes (keeping tracked edits outside verify).
3. Pass a **1-unit real E2E smoke** gate (run writeful smoke outside verify; escalate if unauthorized; Tier-R details in [host-remote.md](./host-remote.md) §4) before resuming full landing. Record consecutive aborts, phases, causes and smoke evidence in receipts and the handoff. External failures still stop immediately with zero retries.
