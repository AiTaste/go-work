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
| Git + Mode A | [mode-a-bridge.md](./references/mode-a-bridge.md) for the 2.1.0 contract |
| Mode B | [mode-b-native.md](./references/mode-b-native.md#1-generic-native-execution-and-cli-capability-matrix) §1 generic; Git only: §2 |
| SVN only | [vcs-svn.md](./references/vcs-svn.md) plus native §1 only; never §2 |

### Shared and optional references

| Trigger | Load |
|---|---|
| Onboarding/config edit/model warning/outage only | [setup.md](./references/setup.md), zero bytes on normal configured runs |
| Bootstrap/criteria/handoff/closeout | [handoff-and-tables.md](./references/handoff-and-tables.md) (Handoff) |
| Landing/Verify/locks/Block 2 | [host-local.md](./references/host-local.md) (HL) |
| Windows only | [host-windows.md](./references/host-windows.md) |
| Tier-R only | [host-remote.md](./references/host-remote.md) |
| `/go-work regress` or Matrix maintenance | [regress.md](./references/regress.md) |
| `/go-work retro`, accepted suggestion or natural-language retrospective request | [retro.md](./references/retro.md) |

## Gates and precedence

Precedence: current user > User Invariants > `AGENTS.md` > ignored
`local/go-work.json` > `~/.config/go-work/config.json` > defaults. Repos may
tighten but never relax the nine User Invariants:

1. OS sandbox ON, write-network OFF by default; outbound network needs opt-in.
2. Respect user CLI binary and wrapper paths.
3. No autonomous downloads, installs or Host MCP registration.
4. Preserve `host_integrator:"manual"` and explicit user opt-in for `"mcp-full"`.
5. No unapproved push, remote or production actions.
6. Enforce the untrusted-repo gate below.
7. Auto requires session instructions and never persists.
8. Before writes prove `local/` ignored with zero tracked entries.
9. Require human final milestone sign-off.

Read-only means static inspection (no edits, config writes, ledgers, worktrees,
listeners or Host runs except authorized ignored notes). Treat unfamiliar repos,
external PRs and history as untrusted; start read-only (ask if unsure), allowing
only sealed Codex/Claude bridges (write-network/full access OFF) or sealed
native read-only agents (never `agy`). No Leader writes; ANY Host run needs
session confirmation.

Auto needs explicit `/go-work auto`, `/go-work regress auto`, `/go-work retro auto`
or equivalent; stop without goal or unfinished handoff. Local only except
trusted read-only probes with this-turn remote-read (and credentialed when
needed); no saved grants or remote writes/resets. Hand off publication, deploy,
load, device, privileged and irreversible work.

## Pre-Flight

Restore authority, trust, read-only and repo rules before local VCS discovery;
stop on unclear identity or unreadable/corrupt/conflicting config. Check
Windows elevation and private ACLs before scratch.

| Condition | Resolution |
|---|---|
| Supported non-Git | Native §1 + VCS (no bridge discovery); writable Auto saves native |
| No config, read-only | Ephemeral, zero writes |
| Git interactive first-run | Cold two questions (native wins) |
| Git no-config Auto | Save mcp + verified bridge, else native/none if proven absent |
| Git saved native / mcp | Mode B / Mode A |
| Git saved auto | Verified loaded service → Mode A; proven absent → Mode B (no edit) |

Disconnection uses cold outage rules; contract/schema/auth/unknown failures STOP.

### Git baseline and main-root anti-leak

Check target and shared main root via `git rev-parse --show-toplevel`,
`git status -sb`, `git log -n 6 --oneline --decorate HEAD` and
`git worktree list --porcelain` (unborn HEAD needs an authorized baseline
before worktrees). Before ANY local write incl. locks, require successful
`git check-ignore -q local/` and empty `git ls-files local/` at BOTH working
and shared main roots. Other VCS uses its protocol.

### Runtime config and role model matrix

Validate merged settings (stop on invalid/conflicting limits; integers exclude
bools/floats; ignore disallowed project Host overrides):

| Key | Contract |
|---|---|
| `host_integrator` | auto default (subagent alias); project may only narrow user mcp-full |
| `worker_timeout_sec` | Positive within live bounds, default 3600s (warn & use service default if unavailable) |
| `default_call_cap` | `1..150`, default 15 |
| `max_landing_cycles` | Omitted/auto or explicit positive integer (only explicit binds) |
| `small_task_policy` | ask default, auto guarded, full pipeline (invalid warns → ask) |
| `host_profile` | Objective facts only; read at source, never execute flags or derive grants/verdicts |

Worker default: `gpt-6.1-sol high` (qualified `medium` needs no warning).
Leader and fresh independent reviewers need flagship high/xhigh (check actual
wrapper/cli-default, unsupported on OpenCode; case-insensitive tokens, never
lexical order; respect `deepseek-flash-max high`). Weak/low effort triggers
cold warning; Leader may **Proceed at my own risk** (Auto discloses); never
downgrade mandatory review (hand off if unavailable).

### Compaction recovery

Restore authority/identity; reconcile neutral header with baseline, config,
criteria and ledgers; repeat live gates for active origin. Post-outage native
work leaves prior candidates FROZEN (`direct_edit_inhibited=true`; no takeover,
merge, cleanup or re-approval; resettle in original context). Reconcile jobs,
locks, releases, spend, reserves, gate history, findings, first failures and
fresh turn grants.

### Standalone Direct Edit

Require proven idle trusted owned local target, write permission, low risk,
reversibility and reliable checks (exclude candidates, test sync, explicit
pipeline, manual Host, shared contracts, cross-module, security, concurrency,
process, persistence, external effects and uncertainty). Ask offers direct vs
isolated; Auto skips prompt without granting exclusivity; Full always isolates.

Require protocol proof, clean target, no pending candidates/jobs, frozen work
or Host mutex. Acquire HL manual target lock, repeat ALL guards under lock,
and hold through edit, full diff (incl. new files), targeted checks and
authorized commit. Preserve drift; stop on surprises; record without landing or
new ledgers.

## Step 1 — Bootstrap

Scale Handoff ledgers to task (audits create none). Inventory pre-existing
`artifacts/` and redirect test outputs to owned scratch (HL §1.4). Restore
verification history and demote stale passes. Pending sign-off plus new goal
needs archive choice or separate topic (Auto separates).

## Step 2 — Plan

Clarify goals and product decisions (Auto logs reversible choices). Freeze a
five-line Design Brief for shared contracts, critical invariants and costly
decisions binding producer/consumer fields, types, defaults, errors and
acceptance. Reproduce bugs, batch compatible fixes and assertion sync in one
vertical slice, and avoid frequent Full landings on heavy-gate repos.

### Dispatch and review

1. Assign unique IDs, dependencies and allowed paths; reject missing/self/cyclic
   edges and concurrent equal/ancestor overlaps (`.` covers repo). Disjoint
   paths alone prove no independence. With >=3 slices list ready work, deps and
   capacity.
2. Dispatch only on verified landed dependencies; pin exact verified
   pre-landing base during overlap. Apply HL A-01 to siblings and artifacts;
   backfill within slots, CPU, scope and cumulative limits.
3. Inline goal, base, scope, Worker Environment, sandbox gaps, frozen contracts,
   invariants and acceptance in every initial, rework and replacement brief.
   Pause on conflicts; preserve tests, builds and lockfiles.
4. Reuse only settled, owned, idle, unmerged same-goal candidates with proven
   identity, scope, base and evidence (never widen scope). Preserve GO work and
   carry findings, attempts and spend before replacement or discard.

### Cumulative budget

Ask once for cumulative `call_cap` (1..150) or use explicit cap/HL Auto estimate;
announce plan, cost, decisions and shortfall. Protect mandatory gates and first
Verify; reserve explicit landing cycles for in-flight landings and recheck after
each launch. No self-top-up or resets across switches, outages or replacements.

### Convergence rule

Never open rework for pure P2 or bundle P2 polish into P0/P1 fixes; repair
unmet frozen criteria and confirmed real blockers only. Enforce hard logical
fuses across replacements, landings, archive waves and compaction (pause Auto
for human adjudication on exhaustion; never convert exhaustion into GO):

- **Review & rework cap**: max 2 Auto rounds per logical slice (1 Primary + 1
  Delta; split passes on identical scope/candidate = 1 round) and per milestone
  final review (1 Primary + 1 Scoped Delta Closure). Small/low-risk slices cap
  at 1 rework before triage/stop; architecture changes needing fresh primary
  pause Auto.
- **Bloat fuse**: freeze first feature-complete baseline before review. With
  unchanged requirements, pause Auto if review-driven churn (additions +
  deletions) exceeds 1.8x total prod (+100 lines), 2.5x any prod file (+150
  lines, or >150-line new defensive file), or 3x defensive tests vs prod
  (+250 test lines).
- **Brief discipline**: reopen the Design Brief only on premise failure or
  changed requirements, never for synthetic contrivances. External failure or
  rollback stops retries.

## Step 3 — Execution

Default to an isolated Worker with configured `worker_timeout_sec` (default
3600s) for initial and rework calls (reserve summary time). Low-risk test sync
needs a medium Worker and distinct Leader full review. Only a writable Leader
in a trusted owned local repo may patch candidates under an active exclusive
lease; seal before review. Independent review remains mandatory after Worker
edits.

Recheck authority, model, scope, budget, locks and baseline before each action.
Run slice-targeted, cheap sandbox-safe direct-consumer and fast static/contract
checks in isolated fixtures (use bounded isolated parallelism for large slices
within CPU/slot caps). Self-audit full diff (incl. new files/consumers); report
counts, deferred suites and first failures as [real-regression], [pre-existing],
[unclassified] or [sandbox-boundary] (proven denial only). No forbidden commit
retry; reconcile via public status only.

## Step 4 — Review

Low-risk Worker changes need Leader full review and passing tests; medium/high
risk and Leader patches need independent primary and delta review (only
repo-authorized pure non-contract docs exempt, never code/tests). Apply
Handoff's evidence-gated rubric and Leader rational triage: fix confirmed real
P0/P1 only, inline finding ledger/closures/counterevidence/frozen non-goals
into Round 2, and dismiss contrived non-P0 P1s with audit rationale only when
zero real P0/P1 remain (never dismiss real P0s or drop a mandatory binding
after NO-GO). Leader patches always require independent GO; deltas check
closures and cumulative-delta regressions.

GO requires correctness, security, resource, concurrency, compatibility and
test-review across consumers and repo-wide tests; block weakened tests and
explain missing-field behavior both ways. PTY/UI/state machines need contract
or real-stream proof across states/recovery. Launch or static GO never proves
acceptance; UI/live milestones need real target proof.

## Step 4.5 — Host-Integrator

Apply HL and active protocol. Manual Host gets Block 2 after GO. Serialize
shared outputs; probe Stage 0 (<10s) under lock. Gate selection, Two-Speed
advancement (`last_full_base`, `verified_base`, `fast_since_full`),
affected-layer Full scoping, post-Verify reuse, blind Verify freeze and
external authoritative gate handoff follow HL §§2–3. Fast advances
`verified_base` for dependencies only, never full/live `criteria.json`
`passing`; only complete authoritative Full updates `last_full_base` and resets
`fast_since_full=0`.

## Step 5 — Closeout

Settle jobs, locks, receipts, spend, scratch and criteria per Handoff; record
outcomes, first failures, risks and next action in Block 1. Separate source,
checks, packaging, deploy and target acceptance (gaps mean partial; failures
win). Use Block 2 for outstanding privileged work and Block 3 for active
unfinished handoff only. Suggest triggered retro once, never auto-run. Human
sign-off and Milestone Scratch GC with footprint metrics precede clean archival.
