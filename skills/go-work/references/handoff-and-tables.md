# Handoff, Milestone Criteria & Step 5 Closeout

## 1. 4 Core Ledgers + Optional Tier-R Hosts

### Scale the four ledger roles to the task

Use minimal records preserving decisions, ownership, review and acceptance. Bounded slices reuse handoff/session records. Urgent isolated hotfix rules are in the kernel; UI/live milestones always retain criteria.json and real-target gates. Avoid empty files/duplicate reports.

1. **`AGENTS.md`** is fixed and VCS-tracked. Keep durable repo rules, canonical build/test commands, safety redlines and `Worker Environment` here.
2. **Cross-session handoff** is VCS-ignored. Use `local/master-handoff-YYYYMMDD.md` for a single topic or `local/handoff-<topic>-YYYYMMDD.md` per topic. Record the verified baseline and each track's `logical_track_id`, `depends_on`, `allowed_paths` and state (`queued|running|in_review|rework|go_ready|landing|landed|blocked`).
   - Dispatch: job ID/branch/workspace/base; settlement: summary/review/origin evidence.
     Replacements increment candidate_generation, preserve logical_track_id, attempts,
     previous batch and spend. >=3 slices list ready work, dependencies and A-01 capacity.
   - Each rework records failure fingerprint, files/state machine, closures/new findings,
     convergence evidence and revised Brief on escalation. Per-generation limits stay
     under active protocol. Preserve cross-generation history.
   - Checkpoint planned tracks before landing. Host alone writes integration receipts,
     criteria and Matrix during landing; Leader buffers Brief drafts until settlement,
     revalidates then persists. Leader dispatch/row updates during landing require A-01
     and explicit local/sibling exclusions plus BOTH writers' canonical file lock even
     one session/external workspaces; otherwise defer until settlement.
   - Keep round_metrics, retro/regress counters, last summaries/refs, active Matrix/
     Tier-R paths, milestone and priorities as relevant.
3. **`local/<phase>-criteria.json`** is VCS-ignored. Use it for complex milestones with multiple acceptance gates, shared handoffs or real-target verification. For simple work outside mandatory UI/live real-target milestone acceptance, record criteria and evidence inline. Preserve immutable criteria and human final milestone sign-off in either format.
4. **Regression Matrix** tracks durable cross-release scenarios as needed. One-off audits and the Direct-Edit Fast Lane create zero ledgers.

### Mode-neutral Compaction Recovery Header

Keep this header hot; reconcile against actual state, never treat it as authority.

| Field | Required meaning |
|---|---|
| `vcs`, `target_ref`, `workspace_identity` | Proven VCS, stable target and owned integration workspace |
| `verified_base` | Last verified commit/revision, not an interim merge |
| `effective_mode`, `host_integrator`, `fallback_reason` | Active resolution and session-only pivot reason; config remains separate |
| `direct_edit_inhibited` | Remains true while frozen/unsettled origin items prevent idleness |
| Per-track `candidate_origin`, `frozen`, `unsettled_items` | Origin enum bridge/native, preserved freeze and unresolved ownership/jobs/locks/reviews |
| Budget/reserves/limits | calls_used, productive_calls, harness_env_retry_calls, call_cap, soft_target, verify_remediation_reserve balance, cycles and explicit limit |
| Re-authorization reminder list | Actions needing FRESH authorization; NEVER persisted turn grants or Auto activation |

Single-origin recovery loads only its active protocol. Post-outage native work
keeps previous-origin candidates FROZEN: no takeover, merge, cleanup or re-approval.
Resettlement occurs in a separate original-mode context under original contracts.
Never interpret a recovery header as approval, GO, exclusivity or sign-off.

### Historical wave compaction

Aim for an active handoff of about 20 KB UTF-8 or less so recovery fits in one read. Treat this as a guideline. Never truncate evidence to meet it. After every `landing_status: landed` settlement and applicable depth-0 cleanup, measure the active handoff in UTF-8 bytes. If **> 25 KB**, compact eligible settled history now using the transaction below. A wave identifies an archive batch only. Never wait for unrelated DAG tracks. If indispensable hot state exceeds 20 KB, retain it and record why. Milestone archival and criteria rotation still require final human sign-off.

- **Hot** — Keep goal, branch, verified baseline, `call_cap`, spend, soft target, reserve balance and limits, active and blocked tracks, dependencies and ownership, pending recovery, approval evidence, open reviews, unresolved findings, first failures, active baseline and flake records, runner and environment facts, accounting breakdown, current acceptance status and evidence pointers, durable decisions and constraints, archive index and next action.
- **Cold** — Move settled dispatch chronology, verbose review rounds, superseded generations, repetitive historical receipts and settled decision rationale to `local/archive/<topic>-YYYYMMDD-waveN.md`. Index by wave, track and decision IDs so each summary leads to its evidence.
- Pass the anti-leak check below and follow the [shared-file lock protocol](./host-local.md#lock-protocol-for-both-modes) for handoff and archive. Re-read under lock. Choose an unused wave number and create exclusively, never overwriting an archive. Write and read back the cold file to verify completeness before atomically replacing the hot handoff with indexed summaries. Preserve other writers’ rows. On failure keep the original handoff intact.

### Regression Matrix placement

One repo-wide Matrix only; record active path. Reuse tracked docs/REGRESSION-MATRIX.md;
otherwise existing local/regression-matrix.md. If both exist tracked wins; leave local
untouched and flag duplicate. Before local writes pass cold-start anti-leak.
Auto may create missing tracked AGENTS/Matrix only for trusted owned ongoing work
warranting them, through normal review/landing; log decision. Never in untrusted
repos/external PRs/one-off audits/fast direct edits/Verify. Other Auto cases use ignored
placement only when writes allowed and neither exists. Interactive asks before new
tracked Matrix/AGENTS; ignored Matrix is default while confirmation absent.

Concurrent init takes BOTH canonical file locks: docs first, local second; re-read
both under both locks, reuse winner and never create duplicate. If absent create only
chosen placement. Recheck at landing, re-review revised candidate if another session
won. Release reverse order. Routine concurrent edits lock only active path, re-read,
preserve other rows byte-for-byte, atomic replace. See HL lock protocol and regress.

### Optional Tier-R Hosts

Enable only for Tier-R remote, multi-host, load or physical-device projects. Reuse legacy `local/<phase>.md` in place or use `local/<phase>-hosts.md`. Keep topology, non-secret connection commands, node redlines and the user-approved test-host allowlist VCS-ignored. Permissions are never self-granted. Never infer authorization from connection commands.

Only outside Auto Mode can saved allowances cover native operations and bounded Leader probes on listed hosts. The active mode protocol may require fresh this-turn authorization. See [host-remote.md](./host-remote.md).

### Conditional Design Brief & Durable Decisions

Agree scope/gates/criteria before slicing; Auto derives reversible choices from actionable goal and records assumptions. Freeze Brief before any shared contract/schema/persistence/critical invariant, hard-to-reverse operation or architectural trade-off. File count alone is irrelevant.

Use five lines in the active handoff or compact record. Aim for 100–200 words and expand for complex decisions. No extra planning agent, mandatory standalone file or extra approval round.

```markdown
### Design Brief — <id>

- Goal / non-goal:
- Decision / rejected alternative:
- Contracts / invariants:
- Compatibility / rollback:
- Acceptance / evidence:
```

Freeze observable module contracts/invariants/compatibility/acceptance; Workers own internals. Bind producer/consumer tracks to canonical exact fields, nesting/types/errors/defaults/examples before splitting; unclear contracts need a contract-first slice. Name real endpoint flow under acceptance. Every initial/rework/replacement brief includes relevant frozen clauses inline, never just a handoff pointer. On conflict Worker pauses affected work and reports clause/location/evidence/blast radius; Leader resolves, updates/re-notifies affected tracks and rechecks old results. Never weaken tests/criteria; independent work may continue.

**6-month rule:** keep only decisions needed to change system safely six months
later: module boundaries, persisted formats, compatibility, ownership/concurrency and
durable trade-offs. Update existing architecture/ADRs/module docs, never scaffold ADRs
by default. Temporary plans, splits/workarounds/rejected options stay ignored local.
Auto resolves reversible product/API/Brief choices and logs them; never weakens frozen
obligations or gates to progress. Human-only needs hand off.

### `Worker Environment` Section

Record Worker Environment once in tracked AGENTS or cold-start handoff: toolchain,
flags, host-only suites, read-only dependencies (never rebuild/install/clean), ignored
Host outputs. Absolute machine paths stay in ignored local/go-work.json.

Document L1 targeted fast checks, risk-triggered L2 and opt-in L3 with canonical commands/IDs and mandatory cheap guards. Define complete suite inventory, isolated shard groups, max_parallel_shards, per-shard caps and serial suites. Profile may only lower concurrency and name registered suite IDs, never command strings. Apply HL sharding/A-01, external workspace preference, all in-repo exclusions and shared handoff locks. Never clean siblings/artifacts.

Record applicable Suite IDs, runner revision and environment facts in the handoff. Across compactions the Leader cites the tracked IDs or points to the canonical handoff commands and directs Host/Verify to read `host_profile` directly per the kernel Runtime Config contract. Never retype flags. Blind Phase 1 sees only the filtered projection.

### Baseline and flake evidence

Keep both exception lists **only in the active handoff**, never in `host_profile`. Withhold them from Step 4.5b Phase 1 until scenarios freeze. Neither list waives a mandatory gate or establishes `passing`. Only a human may approve a distinct `waived` status.

- `known_baseline_failures` — Require `{comparison_ref, suite_id, runner_rev, env_config, test_id, normalized_failure_signature, executed_skipped_failed_inventory, verified_at, log_ref, reason}` per failure. Use the effective pre-landing target SHA for `comparison_ref`, including drift. The Host isolates that baseline and compares both runs with the same suite, runner revision and environment. Verify “only declared baseline failures, 0 new failures” against complete inventories. Block any new failure, changed signature, missing or unexecuted test, or uncertain comparison. Report even matching failures as failures.
- `known_flakes` — Require `{suite_id, test_id, normalized_failure_signature, root_cause, max_retries, evidence_ref}`. Retry only the identified test with the same signature under trusted policy (`max_retries <= 2`, subject to any lower limit). Preserve the first failure and every attempt. Stop on mismatch or exhausted retries. Product assertions, safety checks and unexplained failures always block.

### L1a / L1b shared principles

L1a: initial/high-impact work runs full slice-targeted tests plus fast static and
contract checks. Shared contracts/APIs, concurrency/state machines, process/rollback,
auth/sandbox, persistence/migration/transaction, shared helpers, uncertain impact
or unreliable selectors require L1a. L1b: only bounded localized rework outside
those triggers, with exact Leader-supplied selector; run fixed-defect regression,
directly affected unit tests and fast static/type/contract checks. Report selected
counts (zero never proves closure), deferred Host suites and warm full-diff self-audit.
Both tiers retain Step 4 and full Host joint verification. Avoid over-engineering:
repair demonstrated failures, do not invent abstraction or unsupported edge gates.

### Review Severity Rubric

Optionally add a `Review Severity Rubric` to `AGENTS.md`. Anchor severity in the approved contract. For each finding Reviewers must cite file/location, supported input/environment, violated invariant/criterion, observable consequence and evidence.

For full and delta reviews, before proposing changes to existing functions, state-machine contracts, error semantics or shared DOM/CSS selectors, independent reviewers must search the whole repo by symbol, consumer and behavior. Include colocated tests and DB/PG, Playwright and E2E tests unavailable in the sandbox. Cite the current behavioral contract and consumers, adjacent test locations and expected assertions (or the search and coverage gap), unresolved conflicts for Leader decision before GO, and outstanding Host-only evidence. Reading tests establishes expectations only.

- **P0** — Security defect, data loss, crash or core contract failure on a supported path.
- **P1** — Practically reachable defect, regression, resource or concurrency issue, or missing critical test.
- **P2** — Improvement, unsupported hypothetical or behavior demonstrably permitted by the approved spec or tolerance contract. Never force a real contract or security defect down to P2.

For defensive PTY/UI/state-machine changes require contract or real-stream evidence preserving foreground delivery, hidden states, transitions, interruption/recovery and observable consumer effects. Synthetic hidden examples cannot justify early return. Static supported regression proof suffices for defect review; target acceptance remains separate.

### Multi-Topic / Multi-AI Repositories

Key local files by topic: `local/handoff-<topic>-YYYYMMDD.md`, `local/<topic>-<phase>-hosts.md` (or existing `local/<topic>-<phase>.md`) for Tier-R Hosts, `local/<topic>-criteria.json`, and origin-specific candidate branches (use a session-qualified `<topic>` when concurrent sessions share a topic). The Regression Matrix stays repo-wide. For ownership follow the active mode protocol; shared file/landing locks follow HL §1. Single-topic repos keep plain names.

### Cold-Start Initializer

1. **Anti-leak gate before any `local/` write**: verify `local/` is VCS-ignored and has zero tracked files at the shared main root and current checkout; Git uses kernel checks, other VCS uses its active protocol. Stop and fix if it fails.
2. **One-off audit / evaluation**: create zero ledgers. Keep only explicitly authorized notes in ignored `local/`.
3. **Ongoing multi-round repo**:
   - Unborn Git repo without `HEAD` → create an initial baseline commit via an authorized writer before worktrees.
   - Outside Auto Mode confirm before creating a missing `AGENTS.md` where permitted. Check for existing handoffs, criteria and both matrix placements first. Apply the placement rules above outside verify.
   - Record canonical build/test/race/smoke commands in `AGENTS.md` or the handoff, separating **sandbox-safe subsets** from **full Host commands**, plus `Worker Environment`.
   - POSIX cold start stays unchanged. Only on Windows hosts load [host-windows.md](./host-windows.md), populate `host_profile` in `local/go-work.json` with `python_bin`, `cache_and_temp_root`, `readonly_dep_dirs` and `python_envs`, and add compact `Windows Host Notes` under `AGENTS.md` → `Worker Environment` for shell, junction and cache rules.

### Immutable Phase Criteria (`local/<phase>-criteria.json`)

Choose the smallest durable format per §1. Agree on criteria at kickoff or derive them from the user’s goal in Auto Mode without weakening requirements. Apply the same evidence and waiver rules to inline criteria.

```json
{
  "phase": "<milestone-name>",
  "items": [
    {
      "id": "C1",
      "criterion": "Exact measurable pass condition",
      "status": "pending",
      "evidence": { "ref": "", "env": "", "command": "", "result": "", "verified_at": "" }
    }
  ]
}
```

- **Statuses**: `pending`, `passing`, `blocked`, `waived`.
- **Reversible**: `blocked → pending | passing` when unblocked; **`passing → pending | blocked`** immediately on regression or stale evidence.
- **Evidence-bound `passing`** — Bind exact `ref`, `env` (sandbox/host/device), `command`, `result`, and ISO-8601 UTC `verified_at`. Identify the input, processing chain, effective config, shipped artifact and target where relevant in the existing evidence or linked report. Omit secrets. Changes to inputs, code, config, artifact, environment or deployment invalidate affected evidence even at the same ref.
- On each rolling advance inspect the intervening diff and dependencies. Preserve the original tested ref and record why evidence still applies, for example after unrelated docs-only commits. Path separation alone is insufficient. Mark impacted or uncertain results pending and reverify. Never transfer approval to changed candidate bytes.
- **Waivers**: record human-approved waivers as `waived` with reason—never `passing`. Never delete or weaken `criterion` text without user approval.
- **Rotation & termination**: when all items are fresh `passing` or `waived`, submit a **Milestone Sign-Off Proposal**. Only after **human sign-off**: archive criteria and any active Tier-R Hosts pointer in the handoff, then either open the next authorized milestone or record `No active milestone — awaiting new goal` and stop without inventing a next phase.

If all criteria are `passing` or `waived` and the user introduces a new goal or ad-hoc task in the same chat before sign-off, offer one line outside Auto Mode. In Auto Mode automatically choose Option (2), keep the old milestone open and start a separate topic for the new work. Never overwrite or discard an unarchived milestone.

> (1) Sign off & archive now, or (2) Keep it open and track the new work under a separate topic.

## 2. Step 5 Structured Closeout

Output applicable blocks in order by default. Always give Block 1. Silently omit inapplicable Blocks 2 and 3. Distinguish round handoff from final delivery. Delivery needs Host merge and verification receipts or, for verified Direct-Edit Fast Lane micro-edits, Leader full-surface diff + targeted verification receipts.

When ledgers are active, put the machine audit trail in **the handoff** (`local/master-handoff-YYYYMMDD.md` or the active topic file).

- **Autonomous Decisions:** preserve decision point, choice/rejected alternative,
  reason/reversibility for configuration, budget, assumptions, design, ledgers and
  pivots. Constraints stay hot, settled rationale indexed cold. Buffer until
  anti-leak/locks pass; forbidden ledgers keep session record. Announce kickoff and
  major pivots. Mid-session Auto gives one notice with mode, cumulative limits/spend
  and inherited tracks, without repeating kickoff or resetting state.
- Save baseline/SHAs/job IDs, origin-specific reviewed evidence, scope/drift, receipts,
  commands/results and outstanding gates. Reuse same-objective track with reconciled
  current state; handoff never grants acceptance/GO/approval/sign-off.
- round_metrics reconciles calls_used = productive_calls + harness_env_retry_calls;
  charge each launch once (mixed/cancelled included), pre-launch rejections free.
  Never refund Host prose. Record spend/cap, elapsed, rework/review findings/conflicts,
  measurements, P0/P1/P2 and proven sandbox limits, keeping unverified separate from
  failing baseline. Landing health and acceptance stay independent.
- Update fresh criteria. Increment rounds_since_regress once per normal closeout;
  maintenance follows regress. Suggest once for release/tag, major milestone, major protocol/architecture change, or rounds_since_regress >=5; never auto-run. Concurrent/landing writers use
  canonical file lock, re-read/preserve other rows and atomic replace.
- If the repo already has a tracked status or backlog doc, sync only affected rows on material Landing changes (only your topic's rows in multi-topic repos), never scaffold by default and never edit any tracked doc during `verify`.
- When context grows heavy, recommend a fresh session before forced compaction. Use Block 3 only under its existing conditions below.
- Increment `rounds_since_retro` once per normal round. Reset to zero and record `last_retro_summary` only after completed [retro.md](./retro.md). A milestone sign-off, timeout, blocker, avoidable friction, major model upgrade or `rounds_since_retro >= 5` permits one short retro suggestion in Block 1. Never launch retro automatically.
- Retire obsolete guidance from the active summary using §1 compaction. Preserve historical evidence and decision links.

### Block 1 — Plain-Language Summary / 面向人类

Use user language, concise blocks; include SHAs/metrics/receipts/tables when useful. No secrets.

1. Explain what finished and the core outcome in plain language. Say what was actually verified, landed or released.
2. State risks or open issues needing attention, or “None” in the user's language.
3. Tell the user what to do right now in **one clear sentence**. If nothing is needed, say so.

For external protocols/services separate Local unit/integration counts, Contract version/assertions/gaps, Live target/exact behavior/unauthorized operations and Acceptance. Missing required live evidence is partial; required failure wins as fail. A read proves only exercised reads, not business writes/tenant transactions. Keep criteria open.

In Auto Mode add a concise Autonomous Decisions summary (typically ≤6 bullets, grouped by theme when needed). Explain key choices, reasons and remaining human-only actions such as `git push`, external operations and milestone sign-off. After local landing and real verification mark evidenced criteria `passing` and present the Milestone Sign-Off Proposal here when all qualify. Never auto-sign off or archive the milestone.

Link the active handoff when available. Never create a ledger or invent a link for a chat-only audit.

When only human sign-off remains invite reply right here to sign off/archive;
no fresh session required, omit Blocks 2/3 even at limit. Archive only after explicit
human confirmation.

### Block 2 — Privileged Host Landing Prompt / 宿主收尾

Only when unmerged code or worktrees await landing outside this session's privileges, a Host aborted with work outstanding, or human-only operational steps remain. Skip completed steps. Omit for landed and verified work with no remaining operations, and for pure read-only audits.

Above the copyable prompt, give a **one-line note in the user's language** explaining why and where to paste it. For example, “The changes passed review, but this session cannot merge them. Paste the prompt below into a privileged terminal session.”

Inside prompt warn against parallel cleanup/reset. Cite named handoff checklist and HL §1/§4; keep chat short. Require target/lock ownership, Step 0 before merge/heavy tests, local/artifacts preservation, relevant prerequisite probes, pristine candidate identity/base/scope/review evidence and drift. Separate per-track prechecks from mandatory post-merge gates; prefer canonical Suite/Runner IDs, cold handoff commands if no registry. Never execute profile text or reconstruct review bindings. Active mode/VCS protocol supplies integration, re-approval and cleanup; Tier-R adds conditional shared safety. Preserve normal review of integration edits and actual receipt/ledger/doc updates.

### Block 3 — Next Leader Handoff Prompt / 下一任总控接力

Use Block 3 only with active handoff AND (a) work remains at Auto limit, (b) incomplete
milestone needs fresh context because cap/compaction/blocker/stop, or (c) unmerged or
active tracks need continuation. Stop new dispatches at limits, settle jobs, never
top up. Omission takes priority even at limits: no ledger, clean completion, completed
single-round/retro, no active milestone/work, only human sign-off or external wait
means Block 1 only (plus Block 2 only if actual privileged work). Save state if active;
name wait event or invite sign-off here. Never carry Auto activation to next session.

Use a short continuation prompt with actual baseline/target/handoff and next action;
SKILL loads from /go-work, no duplicated workflow. Omit tracks line if none. Give
one-line plain-language paste guidance above it.

```text
/go-work
Repo <path> | Target branch <branch> | Current baseline SHA <sha>
Handoff → local/master-handoff-YYYYMMDD.md
Unmerged or active tracks → <tracks>
Next round's top priority → <one action>
rounds_since_retro=<count> | last_retro_summary=<summary>
Follow SKILL.md Step 5 closeout rules.
```
