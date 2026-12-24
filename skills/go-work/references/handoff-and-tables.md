# Handoff, Milestone Criteria & Step 5 Closeout

## 1. 4 Core Ledgers + Optional Tier-R Hosts

### Scale the four ledger roles to the task

Keep decisions/ownership/review/acceptance in minimal records; bounded slices reuse
handoff/session. Kernel hotfix rules apply; UI/live retains criteria.json/target
gates. No empty files/duplicate reports.

1. **`AGENTS.md`**: fixed/tracked durable rules, canonical commands, redlines,
   `Worker Environment`.
2. **Ignored cross-session handoff**: `local/master-handoff-YYYYMMDD.md` (single topic)
   or `local/handoff-<topic>-YYYYMMDD.md`. Record verified baseline, each track's
   `logical_track_id`, `depends_on`, `allowed_paths`, state
   (`queued|running|in_review|rework|go_ready|landing|landed|blocked`).
   - Dispatch: job/branch/workspace/base; settlement: summary/review/origin evidence.
     Replacements increment candidate_generation; retain logical_track_id, attempts,
     prior batch/spend. >=3 slices list ready work/dependencies/A-01 capacity.
   - Rework: fingerprint, files/state machine, closed/new findings, convergence,
     escalation Brief; preserve generation limits/history per active protocol.
   - Checkpoint before landing. Host alone writes receipts/criteria/Matrix then;
     Leader buffers Briefs, revalidates/persists after settlement. Concurrent Leader
     dispatch/row writes require A-01, explicit local/sibling exclusions and BOTH
     canonical file locks even in one session/external workspaces; else defer.
   - Keep relevant round_metrics, retro/regress counters, summaries/refs, Matrix/
     Tier-R paths, milestone/priorities.
3. **Ignored `local/<phase>-criteria.json`**: complex milestones with multiple gates,
   shared handoff or real-target Verify. Simpler non-UI/live work may use inline
   evidence. Both retain immutable criteria/human final sign-off.
4. **Regression Matrix**: durable cross-release scenarios as needed. One-off audits/
   Direct-Edit Fast Lane create zero ledgers.

### Mode-neutral Compaction Recovery Header

Keep this header hot; reconcile against actual state, never treat it as authority.

| Field | Required meaning |
|---|---|
| `vcs`, `target_ref`, `workspace_identity` | Proven VCS, stable target and owned integration workspace |
| `verified_base` | Last verified commit/revision, not an interim merge |
| `owned_scratch_roots` | Exact owned `runs/<topic>/...` paths under the temp root and milestone-created repo test-artifact dirs absent from the pre-existing baseline; retain pending GC ownership across resets |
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

Aim for <=20 KB UTF-8 active handoff, never truncate evidence. After EACH
`landing_status: landed` settlement and depth-0 cleanup measure UTF-8 bytes;
**> 25 KB** triggers the transaction below now. Waves identify archive batches, never
barriers for unrelated DAG tracks. Retain indispensable hot state above 20 KB with
reason. Milestone archival/criteria rotation still need human sign-off.

- **Hot** — Keep goal, branch, verified baseline, `call_cap`, spend, soft target, reserve balance and limits, active and blocked tracks, dependencies and ownership, pending recovery, `owned_scratch_roots`, artifact baseline, approval evidence, open reviews, unresolved findings, first failures, active baseline and flake records, runner and environment facts, accounting breakdown, current acceptance status and evidence pointers, durable decisions and constraints, archive index and next action.
- **Cold** — Archive settled dispatch chronology, verbose reviews, superseded generations, repetitive receipts and settled rationale in `local/archive/<topic>-YYYYMMDD-waveN.md`. Index by wave/track/decision IDs; each summary links evidence.
- Pass anti-leak and [shared-file locks](./host-local.md#lock-protocol-for-both-modes)
  for handoff/archive; re-read under lock. Exclusive unused wave creation, no
  overwrite. Write/read back cold file for completeness BEFORE atomic hot replacement
  with indexed summaries. Preserve other rows; failure keeps original intact.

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

Document canonical L1 targeted fast checks, risk-triggered L2, opt-in L3 commands/IDs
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

Full/delta reviewers proposing function/state-machine/error/shared DOM/CSS changes
MUST search whole repo by symbol/consumer/behavior, including colocated, DB/PG,
Playwright/E2E tests unavailable locally. Cite current contract/consumers, adjacent
tests/assertions (or search/coverage gap), conflicts needing Leader decision before
GO, and outstanding Host evidence. Reading tests proves expectations only.

- **P0** — Security defect, data loss, crash or core contract failure on a supported path.
- **P1** — Practically reachable defect, regression, resource or concurrency issue, or missing critical test.
- **P2** — Improvement, unsupported hypothetical or behavior demonstrably permitted by the approved spec or tolerance contract. Never force a real contract or security defect down to P2.

For defensive PTY/UI/state-machine changes require contract or real-stream evidence preserving foreground delivery, hidden states, transitions, interruption/recovery and observable consumer effects. Synthetic hidden examples cannot justify early return. Static supported regression proof suffices for defect review; target acceptance remains separate.

### Multi-Topic / Multi-AI Repositories

Key local files by topic: `local/handoff-<topic>-YYYYMMDD.md`, `local/<topic>-<phase>-hosts.md` (or existing `local/<topic>-<phase>.md`) for Tier-R Hosts, `local/<topic>-criteria.json`, and origin-specific candidate branches (use a session-qualified `<topic>` when concurrent sessions share a topic). The Regression Matrix stays repo-wide. For ownership follow the active mode protocol; shared file/landing locks follow HL §1. Single-topic repos keep plain names.

### Cold-Start Initializer

Step 1 Bootstrap: record a pre-existing baseline manifest of repo `artifacts/` and
known `<subdir>/artifacts/` in the handoff. Prefer `TMPDIR`/`TEMP`/`TMP` or project
test-artifact env vars into `<cache_and_temp_root>/runs/<topic>/...`. Track new
outputs in `owned_scratch_roots`; each Landing/Verify/diag and sign-off prunes ONLY
new milestone-owned entries relative to baseline, preserving pre-existing assets.

1. **Anti-leak gate before any `local/` write**: verify `local/` is VCS-ignored and has zero tracked files at the shared main root and current checkout; Git uses kernel checks, other VCS uses its active protocol. Stop and fix if it fails.
2. **One-off audit / evaluation**: create zero ledgers. Keep only explicitly authorized notes in ignored `local/`.
3. **Ongoing multi-round repo**:
   - Unborn Git repo without `HEAD` → create an initial baseline commit via an authorized writer before worktrees.
   - Outside Auto Mode confirm before creating a missing `AGENTS.md` where permitted. Check for existing handoffs, criteria and both matrix placements first. Apply the placement rules above outside verify.
   - Record canonical build/test/race/smoke commands in `AGENTS.md` or the handoff, separating **sandbox-safe subsets** from **full Host commands**, plus `Worker Environment`.
   - POSIX cold start stays unchanged. Only on Windows hosts load [host-windows.md](./host-windows.md), populate `host_profile` in `local/go-work.json` with `python_bin`, `cache_and_temp_root`, `readonly_dep_dirs` and `python_envs`, and add compact `Windows Host Notes` under `AGENTS.md` → `Worker Environment` for shell, junction and cache rules.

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

If all criteria are `passing` or `waived` and the user introduces a new goal or ad-hoc task in the same chat before sign-off, offer one line outside Auto Mode. In Auto Mode automatically choose Option (2), keep the old milestone open and start a separate topic for the new work. Never overwrite or discard an unarchived milestone.

> (1) Sign off & archive now, or (2) Keep it open and track the new work under a separate topic.

## 2. Step 5 Structured Closeout

Give applicable blocks in order, always Block 1; silently omit inapplicable 2/3.
Distinguish handoff from delivery: delivery needs Host merge/verification receipts,
or verified Direct-Edit micro-edits with Leader full-surface diff/targeted checks.

Active ledgers keep the machine audit trail in **the handoff**.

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

Use concise user-language blocks; useful SHAs/metrics/receipts/tables, no secrets.

1. Explain outcomes and actual verification/landing/release. Verify/report
   `owned_scratch_roots` GC: files/MB reclaimed, 0 orphan `runs/<topic>/` dirs.
   Sign-off archival requires Milestone Scratch GC and before/after plus remaining
   temp-root footprint (files & MB); pending sign-off is never clean closeout.
2. State risks or open issues needing attention, or “None” in the user's language.
3. Tell the user what to do right now in **one clear sentence**. If nothing is needed, say so.

For external protocols/services separate Local unit/integration counts, Contract version/assertions/gaps, Live target/exact behavior/unauthorized operations and Acceptance. Missing required live evidence is partial; required failure wins as fail. A read proves only exercised reads, not business writes/tenant transactions. Keep criteria open.

Auto: concise Autonomous Decisions (typically <=6 grouped bullets): choices/reasons
and human-only push/external/sign-off actions. After local landing/real verification
mark evidenced criteria passing; propose sign-off when all qualify. Never auto-sign
or archive. Link active handoff; never create ledger/fake link for chat-only audit.

Only sign-off remains: invite reply here, no fresh session, omit Blocks 2/3 even at
limit. Archive only after explicit human confirmation and Scratch GC gate.

### Block 2 — Privileged Host Landing Prompt / 宿主收尾

Only when unmerged code or worktrees await landing outside this session's privileges, a Host aborted with work outstanding, or human-only operational steps remain. Skip completed steps. Omit for landed and verified work with no remaining operations, and for pure read-only audits.

Above the prompt, give a **one-line note in the user's language** explaining why
privilege is needed and where to paste it.

Prompt: no parallel cleanup/reset; cite handoff checklist and HL §1/§4. Require
target/lock ownership, Step 0 before merge/heavy tests, local/pre-existing-artifact
preservation, prerequisite probes, pristine candidate identity/base/scope/review/drift.
Separate per-track prechecks/post-merge gates; use canonical Suite/Runner IDs or cold
handoff commands without registry. Never execute profile text/reconstruct bindings.
Active protocols govern integration/re-approval/cleanup; Tier-R adds safety. Retain
integration-edit review and actual receipt/ledger/doc updates.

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
