# Handoff, Milestone Criteria & Step 5 Closeout

## 1. 4 Core Ledgers + Optional Tier-R Hosts

### Scale the four ledger roles to the task

1. Tracked `AGENTS.md` holds durable rules, redlines, canonical commands and
   Worker Environment. Keep machine paths in ignored `local/go-work.json`.
2. Ignored `local/master-handoff-YYYYMMDD.md` or `local/handoff-<topic>-YYYYMMDD.md`
   carries the recovery header and track records below. Qualify concurrent
   topics by session, including criteria, hosts and candidate names.
3. Use ignored `local/<phase>-criteria.json` for complex milestones, shared
   handoff and UI/live acceptance. For simple tasks inline the same evidence rules.
4. One repo-wide Regression Matrix keeps durable cross-release scenarios.

Reuse compact session records for bounded work. One-off audits and standalone
Direct Edit create no ledgers. Avoid empty files and duplicate reports.

### Mode-neutral Compaction Recovery Header

Reconcile this active header against reality before dispatch or recovery.

| Fields | Evidence |
|---|---|
| `vcs`, `target_ref`, `workspace_identity` | Stable target and proven owned workspace |
| `last_full_base`, `verified_base`, `fast_since_full` | Last Full pass, latest verified revision, Fast count, plus any pending external-gate SHA/inventory |
| `owned_scratch_roots` | Exact owned run paths, repo outputs absent from baseline and pending GC |
| `effective_mode`, `host_integrator`, `fallback_reason` | Resolution and session-only pivot |
| `direct_edit_inhibited` | True with frozen or unsettled work |
| Budget & fuses | `calls_used`, productive/retry split, cap, soft target, reserve, cycles, frozen Round-1 baseline churn, logical review/rework counts, dismissed non-goals |
| Reminders | Actions needing fresh authorization. Never save grants or Auto activation |

Record each `logical_track_id`, `depends_on`, `allowed_paths`, `candidate_origin`
(bridge/native), `candidate_generation`, `frozen` and `unsettled_items`. Track
queued, running, in_review, rework, go_ready, landing, landed or blocked.
Log job, branch, workspace, base, author, review coverage and settlement.
Replacements increment generation and retain attempts, findings and spend.
With three or more slices list ready work, dependencies and A-01 capacity.

Use one active origin. During post-outage native work freeze previous candidates
without takeover, merge, cleanup or re-approval. Resettle separately under
original contracts. No header grants authority or GO.

### Two-speed verification ledger

Checkpoint under [Host locks](./host-local.md#lock-protocol-for-both-modes)
before each landing. Host owns receipts, criteria and Matrix during integration;
Leader buffers updates until settlement unless A-01 exclusions and canonical
locks are proven. Follow [Host gate selection](./host-local.md#two-speed-verification-gate)
for triggers, stages, affected-layer scoping and external-gate freezes. Record
prior refs/count, tracks, closure, gate, reason, suite IDs, runner rev, env,
outcomes, receipt and target; reconcile each settled batch once against all five
proofs (never count interim merges, failures, replays or Verify). Keep
`last_full_base`, `verified_base`, `fast_since_full` and any pending
external-gate SHA/inventory hot across handoffs; on Full failure after Fast,
freeze downstream dispatch, record first failure and invalidate affected
evidence until Full passes.

### Historical wave compaction

Target <=20 KB UTF-8; measure after each landed settlement and depth-0 cleanup,
compacting immediately above 25 KB without truncating evidence. Keep goal,
header, artifacts baseline, ownership, active/blocked tracks, deps, open
reviews, approvals, failures, flakes, gate history, accounting, acceptance,
decisions, constraints, counters, index and next action hot. Move settled
chronology, verbose reviews, superseded generations and repetitive receipts to
an exclusive new `local/archive/<topic>-YYYYMMDD-waveN.md` indexed by track and
decision; verify cold contents under anti-leak and canonical locks before
atomic hot replacement (preserve original on failure; rotation needs sign-off).

### Regression Matrix placement

Prefer tracked `docs/REGRESSION-MATRIX.md`, else ignored
`local/regression-matrix.md` (flag duplicates and leave local untouched; record
active path). Ask before new tracked Matrix/AGENTS; Auto creates tracked files
only for trusted owned ongoing work through normal review/landing (never during
Verify, audits or Direct Edit). Concurrent init locks docs then local, re-reads
both, reuses winner or creates one, releases in reverse; routine writers lock
active path, preserve unrelated rows byte-for-byte and atomically replace.

### Optional Tier-R Hosts

Keep topology, nonsecret connection commands, node redlines and approved hosts
in ignored `local/<phase>-hosts.md` or existing `local/<phase>.md`. Never infer
permission; [Tier-R](./host-remote.md) governs saved allowances outside Auto.

### Conditional Design Brief & Durable Decisions

Agree scope/gates/criteria before slicing (Auto logs reversible choices).
Freeze a ~100–200-word five-line Brief in handoff for shared contracts, schema,
persistence, critical invariants, hard-to-reverse ops or architectural trade-offs
(no standalone file or extra agent):

```markdown
### Design Brief — <id>

- Goal / non-goal:
- Decision / rejected alternative:
- Contracts / invariants:
- Compatibility / rollback:
- Acceptance / evidence:
```

Freeze observable contracts/invariants/compatibility/acceptance; bind
producer/consumer fields, nesting, types, errors, defaults and real endpoint
flow before splitting (unclear→contract-first). Inline frozen clauses in EVERY
initial/rework/replacement brief. On conflict Worker pauses and reports clause,
evidence and blast radius; Leader resolves and updates affected tracks. Never
weaken tests/criteria.

**6-month rule:** retain only durable module/format/compatibility/concurrency
decisions in existing architecture/module docs (never scaffold ADRs by default);
ephemeral splits/workarounds stay in ignored `local/`. Auto resolves reversible
choices without weakening obligations or gates; human-only needs hand off.

### `Worker Environment` Section

Record Worker Environment once in tracked AGENTS or cold-start handoff: toolchain,
flags, host-only suites, read-only dependencies (never rebuild/install/clean), ignored
Host outputs. Absolute machine paths stay in ignored local/go-work.json.

Document targeted checks (with bounded isolated parallel runner flags for large
slices), Fast and Full gates, opt-in L3 commands/IDs and mandatory cheap guards.
Define complete suite inventory, isolated shard groups, max_parallel_shards,
per-shard caps, serial suites and any external authoritative gate policy.
Profile may only lower concurrency and name registered suite IDs, never
commands. Apply HL sharding/A-01, prefer external workspaces, enforce all
in-repo exclusions/shared handoff locks. Never clean siblings/pre-existing
artifacts.

Record Suite IDs/runner revision/environment facts in handoff. After compaction cite
tracked IDs/canonical handoff commands; Host/Verify reads kernel's `host_profile`
source, never retypes flags. Blind Phase 1 gets only filtered facts.

### Baseline and flake evidence

Keep both lists **only in the active handoff**, never in `host_profile`; withhold
from Step 4.5b Phase 1 until scenarios freeze. Neither waives mandatory gates or
establishes `passing`. Only humans may approve a distinct `waived` status.

- `known_baseline_failures`: per failure require `{comparison_ref, suite_id,
  runner_rev, env_config, test_id, normalized_failure_signature,
  executed_skipped_failed_inventory, verified_at, log_ref, reason}`. comparison_ref
  is effective pre-landing SHA including drift. Host isolates baseline, compares
  identical suite/runner/environment and full inventories: declared failures only,
  zero new. New failures, changed failure signatures, missing/unexecuted baseline
  tests or uncertain comparison BLOCK.
  Matching failures remain failures.
- `known_flakes`: `{suite_id, test_id, normalized_failure_signature, root_cause,
  max_retries, evidence_ref}`. Trusted same-test/signature retries ONLY, `max_retries <= 2` or lower
  policy cap. Retain first failure/ALL attempts; mismatch/exhaustion STOP. Product/
  safety assertions and unexplained failures always block.

### Review Severity Rubric

Treat protocol, security, concurrency, process, persistence, accounting,
platform, remote, architectural and major business logic changes as >= medium
risk. Review the complete candidate before GO.

Every blocking P0/P1 needs a unique ID, location, `introduced_or_preexisting`,
`disposition` (`confirmed | needs_evidence | dismissed`) and four elements:
(1) supported input or actual threat/trust model (crafted inputs block on
security boundaries/untrusted parsers, not as synthetic stunts against
trusted-input heuristics), (2) realistic reachable path under real platform
capabilities (no impossible assumptions like browser storage hardware CAS),
(3) violated invariant/contract, and (4) material observable consequence
proportional to risk (no disproportionate parser/compiler rewrites). Check
consumers and repo-wide tests; name gaps.

- **P0**: security/sandbox/credential flaw, data loss/corruption, realistic
  crash/deadlock or broken core contract/main flow (never auto-dismissed).
- **P1**: material, practically triggerable functional defect, race, resource
  leak or missing critical test within the threat model.
- **P2 (non-blocking, never NO-GO)**: style, polish, low-probability edge cases,
  synthetic stunts outside the threat model, disproportionate defensive bloat
  and runtime/browser checks outside static review (Host owns runtime
  acceptance unless static review proves a code defect).
- **`needs_evidence`**: blocks ONLY when naming the specific missing fact,
  decisive check and realistic core security/data-loss/contract path; never
  speculative doubts or unavailable runtime tests, and never auto-dismissed
  before decisive counterevidence.

Leader rational triage (Worker code only; Leader patches need strict
independent GO): fix confirmed real P0/P1 only, never bundle P2 into rework,
inline finding ledger/closures/counterevidence/frozen non-goals into Round 2,
and audit dismissed contrived P1s in handoff and Block 1. Deltas check closures
and cumulative-delta regressions (narrow exception only for newly demonstrated
realistic blockers). Enforce the kernel's 2-round, 1-rework-small, bloat-churn
and Design Brief fuses across replacements, landings and compaction; pause Auto
on exhaustion (never convert exhaustion into GO).

### Cold-Start Initializer

Prove ignored, untracked `local/` at working/shared roots before writes;
inventory repo/nested `artifacts/` per HL §1.4; find existing handoffs,
criteria and Matrix paths. Worktrees need an authorized baseline commit. Record
sandbox-safe and full Host commands separately.
Only on Windows hosts load [host-windows.md](./host-windows.md), record
shell/junction/cache rules and keep `python_bin`, `cache_and_temp_root`,
`readonly_dep_dirs` and `python_envs` in ignored `host_profile`.

### Immutable Phase Criteria (`local/<phase>-criteria.json`)

Use minimal durable criteria (§1), agreed at kickoff or derived from user goal in
Auto without weakening it. Inline criteria retain evidence/waiver rules.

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

- **Statuses**: `pending`, `passing`, `blocked`, `waived`. Unblocked:
  `blocked → pending | passing`; regression/stale evidence immediately demotes
  `passing → pending | blocked`.
- **Evidence-bound passing**: exact `ref`, `env` (sandbox/host/device), `command`,
  `result`, ISO-8601 UTC `verified_at`; relevant input/chain/effective config/shipped
  artifact/target in evidence or linked report, no secrets. Changed inputs/code/
  config/artifact/environment/deployment invalidate affected evidence even at same ref.
- Each rolling advance: inspect intervening diff/dependencies. Keep original tested
  ref plus reuse proof (e.g. unrelated docs); paths alone insufficient. Pending and
  reverify affected/uncertain results. No approval transfer to changed bytes.
- **Waivers**: human-approved `waived` + reason, never passing. Never delete/weaken
  `criterion` without user approval.

- **Rotation & termination — HARD GATE**: fresh `passing`/`waived` items permit a
  **Milestone Sign-Off Proposal**, never auto-sign-off. Upon **human sign-off**,
  alongside archiving `criteria.json` and Tier-R pointers, Depth-0 Leader executes
  **Milestone Scratch GC**: delete ALL remaining files/dirs under
  `<cache_and_temp_root>/runs/<topic>/`, remove the empty topic dir, and prune repo
  test artifacts ONLY by Bootstrap baseline/ownership. Keep/prune bounded
  `shared-cache` per recorded policy. Verify `owned_scratch_roots`: report before/after
  file count & MB, files/MB reclaimed, 0 orphan `runs/<topic>/` dirs, and remaining
  `cache_and_temp_root` footprint (files & MB). No "clean closeout" before GC and
  metrics complete; failures keep ownership/blockers hot. Then open the next
  authorized milestone or record `No active milestone — awaiting new goal` and stop.

For new work before sign-off offer archive with human confirmation or keep
the milestone open and start a separate topic. Auto always separates.

## 2. Step 5 Structured Closeout

Always give Block 1; omit inapplicable blocks. Delivery needs Host merge and
verification receipts or verified Direct Edit.

- Log Autonomous Decisions (choice, alternative, reason, reversibility); give
  one mid-session Auto notice (mode, limits, spend, inherited tracks); use
  session notes if ledgers are forbidden.
- Reconcile `round_metrics` per HL §5; record launch IDs, SHAs, scope, drift,
  evidence, elapsed time, failures, review outcomes, dismissed contrived P1s,
  conflicts and remaining gates. Keep integration health separate from acceptance.
- Update fresh criteria; sync existing tracked status/backlog rows only for
  material landings in topic (never edit tracked docs during Verify).
- Increment `rounds_since_regress` and `rounds_since_retro` once per normal
  round. Suggest regress once for release/tag, major milestone/protocol/arch
  change or count >=5; suggest retro once for sign-off, timeout, blocker,
  avoidable friction, major model upgrade or count >=5 (never auto-run). Reset
  counters only per regress/retro rules; record `last_retro_summary`.

### Block 1 — Plain-Language Summary / 面向人类

Summarize outcomes, actual checks/delivery, remaining risk, dismissed contrived
P1s (if any), scratch metrics/blockers and one immediate action in the user's
language; link active handoff. Separate local counts, contracts, live target
behavior, unauthorized ops and acceptance (missing live evidence = partial;
any required failure wins). Summarize Auto decisions and human-only actions; if
only sign-off remains invite reply here, omit Blocks 2/3 and never auto-archive.

### Block 2 — Privileged Host Landing Prompt / 宿主收尾

Only for outstanding privileged integration/ops (skip completed steps/audits).
Give one-line paste guidance plus checklist, HL §§1–4, target lock, Step 0,
artifact preservation, candidate identity/base/scope/review/drift, per-track
prechecks, joint gate, canonical runner IDs/cold commands, origin cleanup,
Tier-R limits, no parallel reset/cleanup and required receipts/ledger updates.

### Block 3 — Next Leader Handoff Prompt / 下一任总控接力

Only for active unfinished handoff needing continuation (limits, compaction,
blocker or outstanding tracks; stop and settle at limits). Omit for external
wait/sign-off alone, no work, clean completion or completed single-round/retro;
never carry Auto activation. One-line paste guidance; drop tracks line if none:

```text
/go-work
Repo <path> | Target branch <branch> | Current baseline SHA <sha>
Handoff → local/master-handoff-YYYYMMDD.md
Unmerged or active tracks → <tracks>
Next round's top priority → <one action>
rounds_since_retro=<count> | last_retro_summary=<summary>
Follow SKILL.md Step 5 closeout rules.
```
