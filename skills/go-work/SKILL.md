---
name: go-work
description: /go-work coordinates isolated slices, review, integration and handoffs.
---

# Go-Work

## Routing

Load only active and triggered references.

### Active protocols

| Condition | Load |
|---|---|
| Git + Mode A | [mode-a-bridge.md](./references/mode-a-bridge.md) for the 2.1.1 contract |
| Mode B | [mode-b-native.md](./references/mode-b-native.md#1-generic-native-execution-and-cli-capability-matrix) §1 generic; Git only: §2 |
| SVN only | [vcs-svn.md](./references/vcs-svn.md) plus native §1 only; never §2 |

### Shared and optional references

| Trigger | Load |
|---|---|
| Onboarding/config edit/model warning/outage only | [setup.md](./references/setup.md), 0B on configured runs |
| Bootstrap/criteria/handoff/closeout | [handoff-and-tables.md](./references/handoff-and-tables.md) (Handoff) |
| Landing/Verify/locks/Block 2 | [host-local.md](./references/host-local.md) (HL) |
| Windows only | [host-windows.md](./references/host-windows.md) |
| Tier-R only | [host-remote.md](./references/host-remote.md) |
| `/go-work regress` or Matrix maintenance | [regress.md](./references/regress.md) |
| `/go-work retro`, accepted suggestion or natural-language retrospective request | [retro.md](./references/retro.md) |

## Gates and precedence

Precedence: current user > User Invariants > `AGENTS.md` > ignored
`local/go-work.json` > `~/.config/go-work/config.json` > defaults. Repos may
tighten, never relax nine User Invariants:

1. OS sandbox ON, write-network OFF by default; outbound needs opt-in.
2. Respect user CLI binary/wrapper paths.
3. No autonomous downloads, installs or Host MCP registration.
4. Preserve `host_integrator:"manual"` and explicit opt-in for `"mcp-full"`.
5. No unapproved push, remote or production actions.
6. Enforce untrusted-repo gate below.
7. Auto needs session instructions and never persists.
8. Before writes prove `local/` ignored with zero tracked entries.
9. Require human final milestone sign-off.

Read-only = static inspection (no edits, config, ledgers, worktrees, listeners
or Host runs except authorized ignored notes). Treat unfamiliar repos, external
PRs and history as untrusted: start read-only (ask if unsure), allowing only
sealed Codex/Claude bridges (write-network/full access OFF) or sealed native
read-only agents (never `agy`); no Leader writes; any Host run needs session
confirmation.

Auto needs explicit `/go-work auto`, `/go-work regress auto`, `/go-work retro auto`
or equivalent; stop without goal/unfinished handoff. Local only except trusted
read-only probes with turn remote-read (+ credentialed if needed); no saved
grants or remote writes/resets. Hand off publish, deploy, load, device,
privileged and irreversible work.

## Pre-Flight

Restore authority, trust, read-only and repo rules before local VCS discovery;
stop on unclear identity or invalid/conflicting config. Check Windows elevation
and private ACLs before scratch.

| Condition | Resolution |
|---|---|
| Supported non-Git | Native §1 + VCS (no bridge discovery); writable Auto saves native |
| No config, read-only | Ephemeral, zero writes |
| Git interactive first-run | Cold two questions (native wins) |
| Git no-config Auto | Save mcp + verified bridge, else native/none if proven absent |
| Git saved native / mcp | Mode B / Mode A |
| Git saved auto | Verified loaded service → Mode A; proven absent → Mode B (no edit) |

Disconnect uses cold outage rules; contract/schema/auth/unknown failures STOP.

### Git baseline and main-root anti-leak

Check target and shared main root via `git rev-parse --show-toplevel`,
`git status -sb`, `git log -n 6 --oneline --decorate HEAD` and
`git worktree list --porcelain` (unborn HEAD needs baseline before worktrees).
Before ANY local write incl. locks, require `git check-ignore -q local/` and
empty `git ls-files local/` at BOTH working and shared main roots.

### Runtime config and role model matrix

Validate merged settings (stop on invalid/conflicting limits; ints exclude
bools/floats; ignore disallowed project Host overrides):

| Key | Contract |
|---|---|
| `host_integrator` | auto default (subagent alias); project may only narrow user mcp-full |
| `worker_timeout_sec` | Positive within live bounds, default 3600s (warn → service default) |
| `default_call_cap` | `1..150`, default 15 |
| `max_landing_cycles` | Omitted/auto or positive int (only explicit binds) |
| `small_task_policy` | ask default, auto guarded, full pipeline (invalid warns → ask) |
| `host_profile` | Objective facts only; read at source, never execute flags/derive grants |

Worker default: `gpt-6.1-sol high` (qualified `medium` = no warning). Leader
and fresh independent reviewers need flagship high/xhigh (check wrapper/cli
default, unsupported on OpenCode; case-insensitive, never lexical order; respect
`deepseek-flash-max high`). Weak/low effort triggers cold warning; Leader may
**Proceed at my own risk** (Auto discloses); never downgrade mandatory review.

### Compaction recovery

Restore authority/identity; reconcile header with baseline, config, criteria and
ledgers; repeat live origin gates. Post-outage native work leaves prior
candidates FROZEN (`direct_edit_inhibited=true`; no takeover/merge/cleanup/
re-approval; resettle in original context). Reconcile jobs, locks, releases,
spend, reserves, gates, findings, first failures and turn grants.

### Standalone Direct Edit

Require idle trusted owned local target, write permission, low risk,
reversibility and reliable checks (exclude candidates, test sync, explicit
pipeline, manual Host, shared contracts, cross-module, security, concurrency,
process, persistence, external effects, uncertainty). Ask offers direct vs
isolated; Auto skips prompt (no exclusivity); Full isolates.

Require protocol proof, clean target, no pending candidates/jobs, frozen work or
Host mutex. Acquire HL manual lock, recheck ALL guards under lock, hold through
edit, full diff (incl. new files), targeted checks and authorized commit. Keep
drift; stop on surprises; record without landing/new ledgers.

## Step 1 — Bootstrap

Scale Handoff ledgers to task (audits create none). Inventory pre-existing
`artifacts/` and redirect tests to owned scratch (HL §1.4). Restore verification
history; demote stale passes. Pending sign-off + new goal needs archive or
separate topic (Auto separates).

## Step 2 — Plan

Clarify goals/product choices (Auto logs reversible ones). Freeze a five-line
Design Brief for shared contracts, invariants and costly decisions binding
producer/consumer fields, types, defaults, errors and acceptance. Reproduce
bugs, batch compatible fixes/assertion sync per slice, avoid frequent Full
landings on heavy-gate repos.

### Dispatch and review

1. Assign unique IDs, deps, allowed paths; reject missing/self/cyclic edges and
   equal/ancestor overlaps (`.` covers repo; disjoint paths alone prove no
   independence). With >=3 slices list ready work, deps, capacity.
2. Dispatch only on verified landed deps; pin pre-landing base during overlap.
   Apply HL A-01 to siblings/artifacts; backfill within slots, CPU, scope and
   cumulative limits.
3. Inline goal, base, scope, Worker Environment, sandbox gaps, frozen contracts,
   invariants and acceptance per brief. Pause on conflicts; preserve tests,
   builds, lockfiles.
4. Reuse settled, owned, idle, unmerged same-goal candidates with proven
   identity/scope/base/evidence (never widen scope). Keep GO work; carry
   findings, attempts, spend across replacement/discard.

### Cumulative budget

Ask once for `call_cap` (1..150) or use explicit cap/HL Auto estimate; announce
plan, cost, decisions, shortfall. Protect mandatory gates and first Verify;
reserve explicit landing cycles for in-flight landings and recheck after launch.
No self-top-up/resets across switches/outages/replacements.

### Convergence rule

Never rework pure P2 or bundle P2 into P0/P1 fixes; fix unmet frozen criteria
and confirmed real blockers only. Carry fuses across replacements, landings,
archive waves and compaction (exhaustion never becomes GO):

- **Contraction & caps**: each slice gets 1 Primary + 1 repair/Delta (split
  same-scope passes = 1 round); small/low-risk caps at 1 rework. Unlanded
  medium/high-risk slices earn <=2 contraction extensions (max 4 reviews / 3
  repairs, expiring at first Landing) ONLY if consecutive settled qualified
  reviews prove `P0=0`, `needs_evidence=0`, current P1 IDs `C ⊆ P` prior P1 IDs
  (no new/renamed/reopened IDs), `0 < |C| <= |F|` (`F` = verified prior P0/P1
  fixes; screen `2*|C| <= prev P0+P1`; no evidence/disputed credit), >=1 real P1
  left, and shared post-Delta-#1 edit-segment churn <=100 non-test / <=300 total
  lines (freeze test-exclusive rules pre-review; <=100 skips split; unknown fails
  closed).
- **Bloat & Brief**: freeze first feature-complete baseline pre-review. With
  unchanged scope, trip fuse if review churn (adds+dels) > 1.8x prod (+100),
  2.5x any prod file (+150, or >150 new defensive file) or 3x defensive tests vs
  prod (+250). Reopen Brief only on premise failure or changed requirements,
  never synthetic stunts; fresh-Primary arch changes deny extension.
- **Milestone & local containment**: Milestone Final caps at 1 Primary + 1
  static corrective Landing + 1 Scoped Delta; Blind Verify caps at 1 reserved
  acceptance corrective Landing + 1 recheck (charged at dispatch, no slice
  extensions/restarts; HL §§2–3). On local exhaustion in Auto, mark slice
  `blocked` (keep candidate/evidence/spend), hold transitive deps and coupled or
  uncertain peers, continue independent GO landings/ready work, and adjudicate
  when runnable work ends; global authority/safety/shared-contract/rollback/
  external/budget failures stop immediately.

## Step 3 — Execution

Default to isolated Worker (`worker_timeout_sec`, default 3600s) for initial/
rework calls (reserve summary time). Low-risk test sync needs medium Worker +
distinct Leader full review. Writable Leader in trusted owned local repos may
patch under exclusive lease; seal before review. Independent review stays
mandatory after Worker edits.

Recheck authority, model, scope, budget, locks, baseline before each action.
Run slice-targeted, sandbox-safe direct-consumer and static/contract checks in
isolated fixtures (bounded isolated parallelism for large slices within CPU/slot
caps). Self-audit full diff (incl. new files/consumers); classify counts,
deferred suites, first failures as [real-regression], [pre-existing],
[unclassified] or [sandbox-boundary] (proven denial only). No forbidden commit
retry; reconcile via public status only.

## Step 4 — Review

Low-risk Worker edits need Leader full review + green tests; medium/high risk
and Leader patches need independent Primary/Delta review (only repo-authorized
pure non-contract docs exempt, never code/tests). Apply Handoff rubric/triage:
fix real P0/P1 only, inline ledger/closures/counterevidence/non-goals + exact
ID preservation into Delta instructions, check eligible contrived-P1 dismissal
before contraction, and dismiss contrived non-P0 P1s with rationale only when
zero real P0/P1 remain (never dismiss real P0s or drop mandatory bindings after
NO-GO). Leader patches need independent GO; deltas check closures/regressions.

GO needs correctness, security, resource, concurrency, compat and test review
across consumers/repo tests; block weakened tests and explain missing fields
both ways. PTY/UI/state machines need contract/real-stream proof across states/
recovery. Launch/static GO never proves acceptance; UI/live needs real target proof.

## Step 4.5 — Host-Integrator

Apply HL and active protocol; manual Host gets Block 2 after GO. Serialize
shared outputs; probe Stage 0 (<10s) under lock. Two-Speed (`last_full_base`,
`verified_base`, `fast_since_full`), affected-layer Full, post-Verify reuse,
blind Verify freeze and external gate handoff follow HL §§2–3. Fast advances
`verified_base` for deps only (never full/live `criteria.json` `passing`); only
Full updates `last_full_base` and resets `fast_since_full=0`.

## Step 5 — Closeout

Settle jobs, locks, receipts, spend, scratch and criteria per Handoff; log
outcomes, first failures, risks and next step in Block 1. Separate source,
checks, packaging, deploy and acceptance (gaps = partial; failures win). Block 2
= privileged work; Block 3 = active unfinished handoff only. Suggest retro once,
never auto-run. Human sign-off and Milestone Scratch GC with metrics precede
clean archival.
