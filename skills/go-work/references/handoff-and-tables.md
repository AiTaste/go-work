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
| `last_full_base`, `verified_base`, `fast_since_full` | Last Full pass, latest verified revision, Fast landings since Full |
| `owned_scratch_roots` | Exact owned run paths, repo outputs absent from baseline and pending GC |
| `effective_mode`, `host_integrator`, `fallback_reason` | Resolution and session-only pivot |
| `direct_edit_inhibited` | True with frozen or unsettled work |
| Budget | `calls_used`, productive and harness/env retry calls, cap, soft target, reserve balance, cycles and limits |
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
before each landing. Host owns receipts, criteria and Matrix during integration.
Leader buffers updates until settlement unless A-01 exclusions and both writers'
canonical file locks are proven. Re-read under lock and preserve unrelated rows.

For each batch record prior refs and count, track IDs, dependency closure,
gate and reason, suite IDs, runner revision, environment, outcomes, receipt
and resulting target. Apply [Host gate selection](./host-local.md#two-speed-verification-gate).
Reconcile each settled batch exactly once against all five advancement proofs.
Never count an interim merge, failed gate or replayed receipt.

- **Rolling Fast Gate** requires an intermediate, local, low-coupling, reversible
  landing, complete closure, `fast_since_full < 3` and no Full trigger. Record
  Stage 0 (<10s), Stage 1 merge/build, Stage 1.5 impacted-package and reverse-importer
  fast tests plus static/contract checks. Increment once per Fast landing.
  Advance `verified_base` for downstream work only. Leave `last_full_base`
  unchanged. NEVER mark full-suite or live `criteria.json` items `passing` from Fast.
- **Mandatory Full Heavy Gate** runs the full Stage 2/3 suite on the fourth landing
  after three Fast, first cross-track integration, milestone final, blind Verify
  or `AGENTS.md` mandate. Also require Full for shared contracts, security/auth/
  sandbox, filter/policy, config, process/locks, persistence/migrations, build/
  codegen/CI/test-harness, shared UI, cross-platform infrastructure, integration
  edits, uncertain closure or broken ledger continuity.
- Only a proven Full pass sets `last_full_base` to its tested ref and resets
  `fast_since_full=0`. Verify never fabricates a landing. Missing history means
  Full. Restarts, session switches, model changes, batch splits and compaction
  NEVER reset this counter. Keep the three fields hot across handoffs.

For example, a Full pass on R0 followed by Fast landings on R1, R2 and R3
leaves `last_full_base=R0`, `verified_base=R3` and `fast_since_full=3`.
If mandatory Full fails on R4, keep those values for history only. Immediately
freeze downstream dispatch from R3, record the first failure and invalidate
affected dependent evidence. Carry the freeze across restarts until Full
passes. A successful Full landing on R4 advances both refs and resets the count.

### Historical wave compaction

Aim for <=20 KB UTF-8. Measure after each landed settlement and depth-0 cleanup.
Above 25 KB compact immediately. Never truncate evidence. Keep indispensable
hot state over target with reason. Waves organize archives only.

- Keep goal, header, artifacts baseline, ownership, active/blocked tracks,
  dependencies, open reviews, approvals, failures, flake records, gate history,
  accounting, acceptance, decisions, constraints, counters, index and next action.
- Move settled chronology, verbose reviews, superseded generations and repetitive
  receipts to `local/archive/<topic>-YYYYMMDD-waveN.md`. Index by track and
  decision with evidence links.
- Apply anti-leak and canonical locks to both files. Re-read under lock. Create
  an unused wave exclusively, verify cold contents before atomic hot replacement.
  Preserve unrelated rows and original on failure. Rotation needs human sign-off.

### Regression Matrix placement

Prefer tracked `docs/REGRESSION-MATRIX.md` then existing ignored
`local/regression-matrix.md`. If both exist flag duplicate and leave local
untouched. Record active path. Ask before new tracked Matrix/AGENTS. Auto
may create tracked files only for trusted owned ongoing work warranting them
through normal review and landing. Log choice. Otherwise default to ignored
Matrix when authorized. No creation during Verify, audits or Direct Edit.

For concurrent initialization lock docs then local, re-read both, reuse winner
or create one, release in reverse. Recheck at landing and re-review changed
candidate if another session won. Routine writers lock active path, re-read,
preserve unrelated rows byte-for-byte and atomically replace.

### Optional Tier-R Hosts

Keep topology, nonsecret connection commands, node redlines and approved hosts
in ignored `local/<phase>-hosts.md` or existing `local/<phase>.md`. Never infer
permission. [Tier-R](./host-remote.md) governs saved allowances outside Auto.

### Conditional Design Brief & Durable Decisions

Agree scope/gates/criteria before slicing; Auto records reversible choices/assumptions.
Freeze Brief for shared contracts/schema/persistence/critical invariants, hard-to-reverse
operations or architectural trade-offs, regardless of file count.

Use five lines in handoff/compact record, ~100–200 words; expand for complexity.
No extra planning agent, standalone file or approval round.

```markdown
### Design Brief — <id>

- Goal / non-goal:
- Decision / rejected alternative:
- Contracts / invariants:
- Compatibility / rollback:
- Acceptance / evidence:
```

Freeze observable contracts/invariants/compatibility/acceptance; Workers own internals.
Before splitting bind producer/consumer tracks to exact fields/nesting/types/errors/
defaults/examples; unclear→contract-first slice. Name real endpoint acceptance flow.
Inline relevant frozen clauses in EVERY initial/rework/replacement brief, never
pointer-only. Conflicts: Worker pauses affected work, reports clause/location/evidence/
blast radius; Leader resolves, updates/notifies affected tracks, rechecks old results.
Never weaken tests/criteria; independent work may continue.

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

Document targeted checks, Fast and Full gates, opt-in L3 commands/IDs
and mandatory cheap guards. Define complete suite inventory, isolated shard groups,
max_parallel_shards, per-shard caps, serial suites. Profile may only lower concurrency
and name registered suite IDs, never commands. Apply HL sharding/A-01, prefer external
workspaces, enforce all in-repo exclusions/shared handoff locks. Never clean siblings/
pre-existing artifacts.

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
platform, remote, architectural and major business logic changes as at least
medium risk. Review the complete candidate before GO.

For every blocking P0/P1 record location, violated invariant, evidence and
three elements. Compare `introduced_or_preexisting` with the pinned base.
Trace `production_reachability` on supported paths including CLI, install/upgrade,
test gates, CI, Windows and crash recovery. Describe `concrete_failure_mode`
with observable consequences. Check consumers and adjacent assertions repo-wide
including unavailable DB/PG, browser and E2E tests. Name coverage gaps.

P0 covers security, data loss, crash or core contract failure. P1 covers
reachable regressions, resource/concurrency defects or missing critical tests.
P2 covers improvements and unsupported hypotheticals. Separate severity from
disposition (`confirmed | needs_evidence | dismissed`). Missing proof requires
clarification and re-check, never automatic P2. Preserve unresolved items.
Log dismissal reasons. No Resume for style or P2 alone.

Track fingerprint, changed files, closed/new findings and attempts. Deltas
verify closures, direct effects and new regressions. No contradictory demands
or reopening unchanged contracts without new evidence of a reachable blocker.
Two unconverged rework rounds on one mechanism require stopping patches and
rewriting the five-line Brief.

### Cold-Start Initializer

Before writes prove ignored and untracked `local/` at working and shared roots.
Inventory existing repo and nested `artifacts/` per HL §1.4 and record ownership.
Find existing handoffs, criteria and both Matrix paths first. New Git worktrees
need an authorized baseline commit. Record sandbox-safe and full Host commands
separately in AGENTS or handoff. Only on Windows hosts load [host-windows.md](./host-windows.md),
record shell, junction and cache rules under Worker Environment and keep
`python_bin`, `cache_and_temp_root`, `readonly_dep_dirs` and `python_envs` in
ignored `host_profile`.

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

Always give Block 1. Omit inapplicable blocks. Delivery needs Host merge and
verification receipts or verified standalone Direct Edit with full diff and checks.

- Record Autonomous Decisions with choice, alternative, reason and reversibility.
  Announce kickoff and major pivots. Mid-session Auto gives one notice with
  mode, cumulative limits, spend and inherited tracks. Use session notes where
  ledgers are forbidden.
- Reconcile `round_metrics` per HL §5. Record launch IDs, SHAs, scope, drift,
  evidence, elapsed time, failures, review outcomes, conflicts and remaining
  gates. Distinguish sandbox denials from failing baselines. Keep integration
  health separate from acceptance.
- Update fresh criteria. Sync existing tracked status/backlog rows only for
  material landing changes in your topic. Never edit tracked docs during Verify.
- Increment `rounds_since_regress` and `rounds_since_retro` once per normal round.
  Suggest regress once for release/tag, major milestone, major protocol or
  architecture change or count >=5. Suggest retro once for sign-off, timeout,
  blocker, avoidable friction, major model upgrade or count >=5. Never auto-run.
  Reset counters only per the respective regress and retro procedures.
  Record `last_retro_summary` after completed retro.

### Block 1 — Plain-Language Summary / 面向人类

Explain outcomes, actual checks and delivery, remaining risk and one immediate
action in the user's language. Link active handoff when present. Report scratch
metrics and blockers. Separate local counts, contract versions/assertions,
live target behavior, unauthorized operations and acceptance. Reads prove only
exercised reads. Missing live evidence means partial, any required failure wins.

Summarize Auto decisions and human-only actions. If only sign-off remains
invite reply here, omit Blocks 2/3 and never auto-archive.

### Block 2 — Privileged Host Landing Prompt / 宿主收尾

Only for outstanding privileged integration or operational work. Skip completed
steps and pure audits. Explain why and where to paste in one line. Include
handoff checklist, HL §§1–4, target lock, Step 0, artifact preservation,
candidate identity/base/scope/review/drift, per-track prechecks, joint gate,
canonical runner IDs or cold commands, origin cleanup and Tier-R limits.
Forbid parallel reset/cleanup. Require receipts and ledger updates.

### Block 3 — Next Leader Handoff Prompt / 下一任总控接力

Only with active unfinished handoff needing continuation for limits, compaction,
blocker or outstanding tracks. At limits stop dispatch and settle. Omit for
external wait alone, sign-off alone, no ledger/work, clean completion or
completed single-round/retro. Never carry Auto activation. Give one line of
paste guidance. Drop the tracks line if none.

```text
/go-work
Repo <path> | Target branch <branch> | Current baseline SHA <sha>
Handoff → local/master-handoff-YYYYMMDD.md
Unmerged or active tracks → <tracks>
Next round's top priority → <one action>
rounds_since_retro=<count> | last_retro_summary=<summary>
Follow SKILL.md Step 5 closeout rules.
```
