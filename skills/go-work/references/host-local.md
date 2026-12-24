# Local Host Integration (HL)

Load with active protocols for Landing/Verify/locks/Block 2. No Leader recovery in child prompts.

## 1. Local Landing Discipline

### 1.1 Isolation, mutex and review surface

Serialize target integration under `local/locks/landing-<hash>.lock`. Across
branches/checkouts also serialize builds or packaging sharing mutable outputs,
caches or `local/`. During landing/Verify Leader touches neither candidates nor
target. No parallel cleanup/reset. Verify serializes against active nested Workers.

**A-01:** before overlap inspect EVERY sibling workspace/mutable artifact, including
ignored custom roots. Prefer validated external workspaces. EACH in-repo root needs
proven exclusion from ALL AGENTS Host build/test/lint/package/inventory/cleanup
commands; else serialize. Never clean siblings as outputs. External roots need
isolated resources/caches. BOTH landing handoff writers lock canonical file even
in one session. Without proven isolation/`local/` exclusions defer dispatch/row
updates until settlement.

Git full review: `git status --short`, `git diff --no-ext-diff <base>` (committed/
staged/unstaged), ALL untracked files; external drivers disabled. Inspect semantic
drift via `git -C <repo_root> log --oneline <base_sha>..<target_ref>`. Other VCS: active protocol.

### 1.2 Disjoint lock ownership table

| Operation (choose exactly one row) | Owner and duties |
|---|---|
| 1. Confirmed managed named-branch Landing/Verify | Managed executor owns acquisition through release. Never manual lock/unlock or manual stale-lock release |
| 2. Detached Verify or run explicitly holding no active target lock, including Native/Human Detached Verify | No active target lock. Never perform merged cleanup; repository exclusion alone is insufficient |
| 3. Named-branch/target Landing and non-detached Verify requiring manual lock: Native Host, Block 2 human, confirmed legacy manual-lock Host; excludes rows 2, 4, 5 | Executing Host holds manual lock |
| 4. ALL eligible Direct Edits, regardless of execution mode | Leader holds manual lock, rechecks every precondition under lock, holds through verification |
| 5. Merged candidate cleanup | Already-lock-holding owner with cleanup privileges (e.g. Depth-0 Native/Human Host), OR Leader reacquiring after settlement and confirmed release |

Prove ownership via active protocol; missing flags/uncertainty STOP. Even idle merged
cleanup needs target lock. Resolve shared root with `git worktree list --porcelain`;
verify ignored/untracked `local/`, clean owned target branch/HEAD and candidates.
Never switch/reset another session's checkout. Hold through checks, ledger/docs and owned cleanup.

### Lock protocol for both modes

Manual locks only; NEVER manually stale-unlock managed locks.

1. Resolve canonical shared main root; anti-leak before `local/locks/` creation.
2. Target slug: SHA-256 exact bare branch UTF-8, lowercase 64-hex. Preserve bare names
   EVEN starting `refs/heads/`; only fully qualified ref sources strip one namespace.
   No normalization/case-fold/newline/truncation.
3. File slug: hash canonical repo-relative POSIX path; resolve symlinks against root,
   reject escapes, strip leading `./` or `/`, use `/`. Same identity across topics/sessions.
4. Shared-root paths: `local/locks/landing-<hash>.lock` (target),
   `local/locks/<canonical-file-slug>.lock` (file). Atomic `mkdir <lock-dir>`, never
   mix `flock`. Non-atomic CLI (e.g. uutils <0.11): direct `mkdir(2)` via
   `python3 -c 'import os,sys; os.mkdir(sys.argv[1])' <lock-dir>` or proven GNU.
5. Atomic temp+rename INSIDE lock publishes `owner`: unique `owner_token=<token>`,
   session/PID/time/checkout. Bare single-line tokens remain compatible.
6. Verify token, checkout/base/drift, ALL preconditions under lock. Handoff/criteria/
   counters/shared-doc writers lock, re-read, preserve other rows byte-for-byte,
   safely modify and atomically replace. Skip unnecessary file locks otherwise.
7. Contention: wait/pause or blocked/env. Manual stale removal requires inactivity
   proof or human confirmation. Never clear uncertain/managed locks by age.
8. Trap/finally releases only matching acquisition token: verified owner then empty
   dir, never recursively. Preserve state on mismatch/failure.

Hash exact input from its typed source:

```sh
python3 -c 'import hashlib,sys; print(hashlib.sha256(sys.argv[1].encode()).hexdigest())' "${CANONICAL_INPUT:?Set exact bare branch or canonical file path}"
```

### 1.3 Pristine candidates, staged integration and recovery

Precheck in target/integration copy. Record candidate HEAD and cached diff quiet.
Staged edits land from copy; commit in place only at merge. Pre-side-effect block
restores target/candidates; yes-restored requires proof. After initially clean index
and unchanged files/modes, mixed reset to recorded HEAD restores surface (soft leaves
staging). If still committed record HEAD and renew active-protocol evidence/approval.

B0→M1 drift: B0 ancestor of both tips, inspect B0..M1 semantically, ancestry-preserving
three-way merge (prefer no-ff, valid fast-forward allowed). Never rebase candidate in
place. Integration copy on ORIGINAL base includes complete committed/staged/unstaged/
untracked surface. Prove exact reviewed equivalence before merge and landed
contribution separately from drift/integration edits; only then reconcile original
cleanly for cleanup. Failed proof preserves original/block.

Cross-track failure only on M1 restores/blocks; after settlement/convergence replace
on verified M1 with generation branch and fresh full review. Preserve logical track,
findings/attempts/spend; discard old only after carry-over/ownership proof. Other VCS
uses active protocol.

### 1.4 Clean-tree inventory

Carry unexpected ignored output inventories forward; they are outside reviewed
content evidence. When required by active gate inspect `git clean -ndX`; clear only
identified stale outputs within authority, preserving dependencies,
`local/`, pre-existing `artifacts/`, locks, ledgers and ALL sibling workspaces/artifacts. Apply
A-01 exclusions before inventory/cleanup or serialize if uncertain. Never clean
custom ignored workspaces as outputs.

At Step 1 Bootstrap record a pre-existing baseline manifest of repo `artifacts/`
and known `<subdir>/artifacts/` in handoff. Prefer process-local `TMPDIR`/`TEMP`/`TMP`
or project test-artifact env vars targeting run scratch, avoiding repo outputs.
At each Landing/Verify/diag and sign-off prune ONLY new milestone-owned entries
against baseline; preserve user assets/uncertain ownership. Record exact roots in
`owned_scratch_roots`; never strand early-milestone outputs.

### 1.5 Step 0 and lightweight probe

Under lock before EVERY landing/retry/fast path verify clean owned target/index,
branch/HEAD, drift, isolation, pristine candidates, preserved local state. Probe
active gates' runtime/venv/hooks/cache only; DB/PG also needs writable temp,
socket/path bounds/binaries. Failure/timeout blocks BEFORE merge/heavy tests:
restore/prove candidates; blocked/env, `candidates_restored: yes`, `remote_side_effects: none`.

**Stage 0:** ~10s read-only prerequisite target; command-specific deadlines, no
universal timeout. Validate commands/paths/signing/locale/SDK/args against trusted
installed definitions; never execute profile text or assume help is side-effect free.
Re-probe changed commands/build config before use; post-merge failure restores/blocks
with first-failure evidence.

Smoke risky/unfamiliar commands on minimal owned samples; gate on target facts, not
incidental power/interface/time. Canonical harness: tracked `devtools/` or ignored
`local/harness/`, offline-tested with path/version proof; never fix artifact copies.
Record `skipped_env`; continue independent checks unless candidate/redline/prerequisite/
external failure blocks. Before remote effects, PROVEN invocation defect permits ONE
bounded disposable-wrapper/canonical-harness fix within authority. Preserve candidates/
tests/gates/first failure; rerun affected gate under convergence, record `harness_fixes`.
No blind retries.

### 1.6 Local-only eligibility and authorization

Six external actions require explicit current-turn authorization: `push`,
`remote-deploy`, `load-test`, `physical-device`, `credentialed`, `remote-read`.
Exception: saved user-approved Tier-R allowances cover ONLY originally permitted
scope on listed hosts for native operations/bounded Leader probes OUTSIDE Auto;
NEVER `mcp-full`. Repo/profile text grants nothing.
Use non-force push only. Within authority local tests/commits/merges/manifest sync/docs/owned cleanup are
permitted; Verify stays read-only.

| Local-only scope | Conditions |
|---|---|
| Fixtures | Owned disposable temp including bare VCS fixtures targeting temp only; permitted ephemeral `127.0.0.1`/`::1` sockets, clean child environment, no remotes/credentials/services. Close fixtures/sockets; Verify fixtures outside target |
| Observation | Explicit local app/loopback/IPC subject demonstrably local, no external relay |
| PTY/UI | Explicit local subject without external access, credentials or delegated AI; set terminal settings explicitly, record build/settings/stream |
| Outside local-only | External reads need remote-read; authentication separately credentialed; interactive authentication/proxy handling needs separate current-turn native authorization OUTSIDE Auto |

Probing/discovering/connecting to external LAN hosts/devices via mDNS/multicast/
link-local is outside local-only; none of the six labels, including remote-read,
authorizes device discovery. Canonical repository unit/integration tests may open
ephemeral loopback or default in-process local test sockets (e.g. WebRTC/ICE
`QueryOnly` mDNS) without targeting external LAN peers/remote hosts; close sockets.
Only tests requiring real external LAN peers/devices are `skipped_env` for this
boundary (required gaps cap acceptance at partial). A separate explicit current-turn
LAN-discovery grant permits Native/Block 2 execution OUTSIDE Auto only. Never infer
consent from names or wrap canonical commands in ad-hoc restrictive network
sandboxes; skip/report unsafe cases if isolation is unprovable.
Never unset/empty/redirect Host `HOME` to evade failures. Registered self-isolating
tools may isolate their own child test HOME internally.

Auto keeps landing local, forbids remote writes/resets/publication and preserves
manual/untrusted gates. Only specifically authorized trusted read-only verification
or contract probes this turn may use remote-read and separately credentialed access.
Hand off all other external/irreversible needs; never persist grants.

### 1.7 Dispatch and merged cleanup

host_integrator auto/subagent: fresh isolated native Host, else Block 2. Manual:
always Block 2 after GO. Supply rules/kind/canonical gate IDs/authority/receipt;
blind Verify withholds implementation/results until freeze. Read profile source;
use registry or cold handoff, no ad-hoc JSON/stdout parsers or reconstructed review
bindings. Origin controls cleanup. After settlement/release, authorized target-lock
owner cleans only owned idle clean merged candidates; unavailable cleanup preserves
them. Never bypass ownership/leases. Record once; check handoff size.

Both kinds require Stage 0/freshness. Changed producers must reach real consumers/UI;
mock only unaffected externals. Algorithm/preprocessing/filter/gate changes need fresh
normal AND failing raw inputs through complete chain, no cached intermediates. Config
migrations pass nonsecret sentinel via real launch to EACH affected child at use.
Verify may observe named local readiness read-only; persistent service changes need
separate authority. Check shipped artifact/target/interactions/effects; source/build/
start alone never acceptance. Gaps follow receipt semantics.

### 1.8 Scratch ownership and automatic GC

`host_profile.cache_and_temp_root`: exactly two namespaces; no flat dumping:

- `<cache_and_temp_root>/shared-cache/<tool>/`: bounded concurrency-safe warm cache ONLY.
  Separate Go `GOCACHE` from `GOMODCACHE`; no 500 MB–1 GB per-slice/diag
  duplicates (`s1-gocache`, `diag-gocache`). Non-concurrent caches live/die in run dirs.
- `<cache_and_temp_root>/runs/<topic>/<track-or-job-id>/`: isolated slice/Landing/
  Verify/diag `GOTMPDIR`, `TEMP`/`TMP`, artifacts, moved `retired/` fixtures,
  `.test.exe`, logs; distinct shard children.

BEFORE deleting any run/`diag-*` dir, persist required evidence (first-failure
logs, failing signatures, key summaries) in durable `local/` paths; validate/update
surviving handoff/criteria/receipt references: no dangling required pointers.
Keep compact text/logs, never raw tens-of-MB/multi-GB fixtures in `local/`.

Depth-0 Leader MUST synchronously auto-GC, never defer to user:

1. On merged candidate cleanup, immediately delete `runs/<topic>/<track>/` and
   per-slice non-shared caches.
2. Log diagnosis conclusions in handoff, then delete `runs/<topic>/diag-*`.
   After terminal Host settlement, protocol-required lock release and recorded
   receipts/criteria, reclaim `runs/<topic>/<job>/` (including approval-blocked
   moved `retired/` fixtures).
3. Human sign-off archival: Handoff Rotation & termination Milestone Scratch GC.

Prove exact ownership/inactivity/containment; reject escapes/symlinks/reparse points;
preserve siblings/read-only dependencies. Failed/uncertain GC blocks clean closeout:
record owned roots/blocker, never abandon scratch.


## 2. Landing (4.5a)

### Rolling DAG dispatch and long-tail backfill

Every landing needs Step 0 under lock (§1.5); failure blocks before merge/heavy work.

After GO/required independent review, land each Worker once or compatible go_ready
batch. Reconcile each settlement; prioritize queued dependencies during sibling
work within A-01/Host/budget/CPU. External workspaces still share handoff locks.

Checkpoint per [handoff-and-tables.md](./handoff-and-tables.md); obtain origin-specific approval immediately before batching. Landing verifies GO candidates natively before merge. Undrifted base + passing Step 4 evidence may skip duplicate pre-merge full suites; post-merge joint verification remains mandatory.

Advance baseline ONLY with all five: terminal settlement, valid §4
`landing_status: landed` receipt, confirmed batch, target `HEAD == new_base_sha`
(other VCS: exact revision), passing integration gates. Backfill verified `M1` within
limits. Assess `acceptance_verdict` separately; recheck criteria freshness. Reuse
unaffected evidence with original ref/impact proof; rerun affected/uncertain checks.

Independent platform packaging may overlap unrelated downstream work only after
its tracks landed/verified, from immutable verified ref with isolated outputs,
caches and CPU. Serialize shared mutable state; never package during Verify.

#### Parallel sharded post-merge verification

Preserve Step 0, reviews and all mandatory coverage; omit only inapplicable stages.

0. Stage 0: precheck/probe under lock.
1. Stage 1 serial: merge reviewed changes, sync deferred manifests, review ALL
   integration edits, re-probe changed commands/config, compile/build/codegen once.
2. Stage 2: proven-isolated registered groups parallel when max parallel >=2 and CPU
   permits. Validate full mandatory inventory, known IDs, unique assignments and
   serial coverage; profile supplies no commands. Sequential within groups. Invalid
   manifest→canonical complete serial run, or block uncertain coverage. Cap by lower
   repo/profile limit; shards × workers <= CPU left after jobs. Prefer canonical
   sharded runner; harness follows §1.5. Each shard owns short temp/cache/output/
   coverage, optional ephemeral loopback port, private PG data/socket/port/log.
   Prefer no bytecode. Register teardown first; gracefully drain/stop and prove zero
   leaked processes. Failure/timeout/missing summary/unproven teardown fails Verify.
   Before remote effects restore target/candidates, blocked not rolled_back. Cause:
   candidate for assertions/product, harness for proven bounded-fix defect, env for
   infrastructure/unproven teardown. Windows loads OS rules.

3. Stage 3 serial: timing/perf/CPU-sensitive, GPU, Chromium/GUI, Simulator, shared
   lock and all declared serial suites one at a time.

Summarize counts/outcomes in checks; link logs in artifact_paths. Before run-dir GC,
retain required logs (e.g. first-failure logs) in durable `local/` paths.

#### Evidence and gate selection

Record outcomes in handoff/criteria; maintain Matrix only on regress triggers, existing status docs only on material changes.

- Tier-L runs canonical post-merge/native/deferred sandbox checks; Workers retain
  targeted L1. L2 runs immediately for shared contracts, policy/filter/config/process,
  algorithm/gate changes or first cross-track integration. Shared DOM/templates/global
  CSS/selectors/a11y/cross-module UI also trigger L2; inspect consumers/strict-mode
  ambiguity, run full affected lightweight UI/DOM suite, browser/GUI serial Stage 3.
  Else choose routine L2 cadence by accumulated impact/dependencies/freshness, record
  last run. L3 full regress stays opt-in. Use canonical command or smallest equivalent.
- **Baseline and flake checks** — Apply full [baseline/flake contract](./handoff-and-tables.md#baseline-and-flake-evidence) from active ledger only: identical conditions, effective pre-landing SHA, complete inventory/signatures, zero new failures. Block mismatches/missing tests/uncertainty. Matching known failure is still failure. Only declared same-signature flake retries (<=2), all attempts retained; never waive gates or product/safety assertions.
- Fast Landing requires full diff proving low risk, reversible isolated well-tested
  impact. Run focused joint checks, relevant scripts/docs/links/contracts, preserving
  required gates. Unclear/security/contract impact broadens checks. NEVER hand-write
  unittest stdout regex parsers; use exit code/native final summary. Authoritative
  repo release playbook/layout wins; use native/Block 2 if generic Host cannot comply.
- **Tier-R** — For remote, multi-host, load, deploy or physical-device operations, also follow [host-remote.md](./host-remote.md) §§1–4. Verify the merged build before authorized packaging, installation or deployment.

## 3. Verify / diagnose (4.5b)

- `run_kind: verify` works without prior landing. Budget **1 call, 0 landing cycles, 0 candidates, 0 approvals**. Apply §1.2 lock ownership and retain the audit log and current authorized scope. Apply §1.6 to local observations and each authorized read-only probe. A read proves only the protocol operations exercised.
- Merged cleanup requires active target lock and the owner/privileges in §1.2; never remove active/unmerged work.
- Permit diagnostics and retesting. Keep the Regression Matrix unchanged in either placement. No merge, commit, branch change, package, install, tracked edit or remote write. Keep disposable temporary test fixtures outside the target repository (§1.6). Keep ignored verification reports in `local/` after the anti-leak check. Tracked harness and doc edits require separate landing or local commits.
- Record pre/post HEAD/revision, branch, index entries/flags (including assume-unchanged/skip-worktree), tracked bytes and full status/diff. Unsafe snapshots or any mutation fail closed. Apply active VCS equivalents.
- Zero-business-diff fast path: harness-only with zero runtime diff vs healthy
  deployed build and reusable baseline tests may skip rebuild/redeploy/duplicate
  heavy suites. Record deployed fingerprint, zero-diff proof, baseline and targeted
  checks. Older refs need unaffected-behavior justification or reverify. Only authorized
  read-only smoke; writeful smoke is separate action.
- Requirements-first Verify for critical UI/user-flow milestones, not ordinary slices,
  docs/refactors/bug fixes. Reuse planned independent Verify/qualifying regress (zero
  extra calls), otherwise one call, zero cycles/candidates/approvals. No new tool/step/
  schema or broader authority. All unchanged-state/read-only restrictions remain.

  **Phase 1** — Give a fresh verifier only the left column. The Leader must also strip claims embedded in criterion text. Include all applicable safety limits in the allowed instructions.

  | Objective Runtime & Architecture Facts (Allowed) | Withheld Claims (Strictly Excluded until scenarios freeze) |
  |---|---|
  | Original user goal, stripped `{id, criterion}`, target ref, authorized startup and access instructions and safety limits | Full handoff, full `criteria.json`, `status`, `evidence`, `known_baseline_failures` and `known_flakes` |
  | Module/binary dependency boundaries and filtered claim-free facts from `AGENTS.md` and `host_profile` — `env_facts`, `readonly_host_dependencies`, `self_isolating_tools`, canonical runner IDs and controlled prerequisites for `skipped_env` | Worker and Reviewer self-reports, GO decisions, implementation tricks or rationale, prior results, skips and pass claims |

  Prior conclusions/context leakage means “requirements-oriented review (limited
  independence)”, never strict blind. Derive happy/failure/boundary/transition/recovery
  scenarios from goal/criterion, freeze outcomes/evidence BEFORE reports/results,
  execute authorized target actions, compare claims, return §4 receipt with criterion
  IDs/checks/evidence/gaps. Verifier reports to Leader, never directs Workers or
  starts another repair loop; Leader confirms/classifies/routes findings.

#### Tiny-fix re-verification after Verify

Tiny reversible localized low-risk defects (e.g. 1–3 line CSS/selector/copy fixes) use isolated slices, Step 4 review and controlled Landing. Never edit in `run_kind: verify`. Heavy-suite reuse requires ALL conditions plus mandatory reruns:

1. Record exact previous verified/current integrated refs.
2. Verify ancestry; inspect the entire intervening diff.
3. Prove unchanged suite inputs/environment/toolchain/packaging/generated and embedded assets/artifact dependencies; path separation alone is insufficient.
4. Record per-suite impact/reuse justification; rerun affected/uncertain suites.
5. Run full affected layer/applicable cross-module smoke; fresh real-target evidence for affected criteria.
6. Retain original evidence ref; never report historical passes as run on the new SHA.


## 4. Receipt

Return one final receipt, nonempty `field: value` per line; commentary/unknown keys outside. Validate native/manual reports equally; structure never proves acceptance.

Required except inapplicable `shared_manifest_sync`, `harness_fixes`, `key_metrics`,
`artifact_paths`, `harness_source`, `docs_updated` (default `n/a`). Conflicting
duplicates/enums/kind/outcomes fail. Verify: landed/blocked only. Verify/blocked:
`remote_side_effects: none`; blocked needs cause. External failure cannot pass.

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

`landing_status` records integration/operational health. Gate failure before remote side effects: `blocked` + `block_cause`, restore target/candidates (§1), `remote_side_effects: none`. Healthy integration or unchanged successful Verify is `landed`; assess acceptance separately.

| `acceptance_verdict` | Evidence and action |
|---|---|
| `pass` | ALL required scenarios ran/passed with fresh real-target evidence for this ref; update criteria per [evidence rules](./handoff-and-tables.md) §1. |
| `partial` | Required scenarios limited by environment/auth, or missing/stale evidence. Missing checks: `skipped_env` + reasons; unreachable required target: zero coverage + why. Keep criteria `blocked`/`pending`; no milestone sign-off. |
| `fail` | Real evidence: ANY required criterion unmet. Healthy landing remains `landing_status: landed`, `acceptance_verdict: fail`. |
| `n/a` | Diagnostics without acceptance targets ONLY; never unreachable/unverified requirements. |

`fail` overrides `partial`; list gaps separately. Unreachable required target is never `pass`, even with zero failed assertions. Structure never proves acceptance.


## 5. Accounting


In `round_metrics`, `calls_used = productive_calls + harness_env_retry_calls`. Charge every launch once, including cancellations/mixed outcomes. Dedicated harness/environment retries use `harness_env_retry_calls`; all others use `productive_calls`. Pre-launch rejection costs zero. Host prose never refunds; reconcile uncertain launches via owning public status before dispatch.

Each Host launch costs one cumulative `call_cap` (1..150) call. Only
`run_kind: landing` + `landing_status: landed` consumes a cycle, regardless of verdict.
Cycles limit only by explicit request. Dispatch/backfill reserves explicit
`max_landing_cycles` for ALL in-flight landings: landed + reserved <= limit. Landed
settlement consumes reservation; ONLY blocked/unlanded settlement releases it. At
limits stop dispatch, settle, record spend/next cost, Step 5 handoff. No self-top-up;
offer top-up only outside Auto.

Estimate rolling landings/Verify below. Protect initial 4.5b Verify before discretionary rework. Stop ordinary rework at `soft_target` or lost convergence. Preserve spend/reserve through switches/fallbacks/replacements/compaction.

Release in-cap `verify_remediation_reserve` ONLY for independently confirmed NEW acceptance-critical P0/P1 from Verify/real-target integration, with convergence and calls for repair/independent review/landing/re-verification. Never fund unrelated improvements/new goals. Announce once; log finding/cost/balance in Autonomous Decisions.

Both tiers use [convergence](../SKILL.md#convergence-rule). Candidate blocks→Step 4; harness/env blocks need diagnosis and focused readiness proof before another expensive run. Verify costs one call, zero cycles. `rolled_back`/`remote_failed`: STOP, zero retries; escalate with cleanup status.

Auto estimates use comparable observed costs first: 3–4 calls/low-risk track; 7–10 for medium/high-risk cross-module/UI/real-target work. Include review/rework/deltas/rolling landings/Verify/mandatory calls once.

```text
ordinary_estimate = sum(track_estimates) + planned_landings + planned_verifies + other_known_mandatory_calls
estimated_cap = ceil(ordinary_estimate / (1 - reserve_fraction))
call_cap = explicit_user_cap or min(150, estimated_cap)
reserve = floor(call_cap * reserve_fraction)
soft_target = call_cap - reserve
```

`reserve_fraction`: 15%–25% for multi-track/real-target milestones, else zero
(including low-risk single slices/tight caps). If `estimated_cap` exceeds 150 or
explicit cap, disclose shortfall/reduce authorized scope, never gates. Announce before dispatch; estimates/
reserves stay in session/handoff, not config. Auto switch preserves goal/tracks/jobs/
calls_used/reserves/cycles/limits; new cap stays cumulative. Resolve reversible
prompts, announce once; no privilege/allocation/manual-Host bypass/sign-off.
