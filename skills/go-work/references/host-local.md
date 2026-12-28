# Local Host Integration (HL)

Keep Leader recovery out of child prompts.

## 1. Local Landing Discipline

### 1.1 Isolation, mutex and review surface

Serialize integration per target and shared mutable outputs, caches and `local/`
across branches/checkouts. During Landing/Verify Leader leaves target and
involved candidates alone (no parallel cleanup/reset); serialize Verify against
nested Workers.

**A-01** requires proven exclusion of EVERY in-repo sibling workspace and
artifact (incl. custom ignored roots) from ALL Host build, test, lint, package,
inventory and cleanup commands (never clean siblings; prefer external workspaces;
isolate resources). Both handoff writers lock the same canonical file even in
one session; without proof incl. `local/` exclusions, defer overlap and row
updates until settlement.

Git review: `git status --short`, `git diff --no-ext-diff <base>`, all untracked
files; semantic drift via `git log --oneline <base_sha>..<target_ref>` (other VCS
follows its protocol).

### 1.2 Lock ownership

| Operation | Sole target lock owner |
|---|---|
| Managed named Landing/Verify | Managed executor |
| Detached Verify or explicitly unlocked run | None. No merged cleanup |
| Other Landing or named Verify | Executing native/human Host, manual lock |
| Standalone Direct Edit | Leader, manual lock through verification |
| Merged cleanup | Authorized holder above or depth-0 Leader reacquiring after confirmed settlement/release |

Stop on uncertain ownership; never switch/reset another checkout. Verify clean
owned target, branch/HEAD and candidates under lock; hold through checks,
ledger/docs and owned cleanup.

### Lock protocol for both modes

Manual protocol below. Only the active protocol may recover managed/helper locks
after verifying a dead process tree. Never unlock them manually.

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
7. Never steal live locks or infer death from age. Stale manual locks need
   inactivity proof (if uncertain, explicit human confirmation); unresolved
   contention waits/pauses or reports `blocked`/`env`.
8. Trap/finally releases only matching token (verified owner then empty dir,
   never recursively); preserve state on mismatch/failure.

Hash exact input from its typed source:

```sh
python3 -c 'import hashlib,sys; print(hashlib.sha256(sys.argv[1].encode()).hexdigest())' "${CANONICAL_INPUT:?Set exact bare branch or canonical file path}"
```

### 1.3 Pristine candidates, staged integration and recovery

Record HEAD and index state; precheck on target or copy. For uncommitted edits
at original base with clean initial index and proven rollback, commit only
reviewed paths/content on candidate branch under lock at merge, verify parent,
tree, content and cleanliness, then `merge --no-ff` for clean merged cleanup.
For staged edits, mixed commits+local edits or uncertain rollback use a copy on
ORIGINAL base with all committed, staged, unstaged and untracked changes.

On pre-effect block restore and prove target and candidates. Mixed reset to
recorded HEAD needs clean initial index and proven unchanged files/modes; if
still committed record HEAD and renew origin evidence and approval.

For drift B0→M1 prove B0 ancestor of both tips and inspect intervening changes;
preserve ancestry (prefer no-ff, allow valid fast-forward, never rebase in place).
Before reconciling originals prove reviewed equivalence and landed contribution
apart from drift/integration edits (failed proof bars cleanup). Restore on
M1-only failure; after settlement replace on verified M1 with fresh full review
retaining track, findings, attempts and spend. Prove carry-over and ownership
before discard.

### 1.4 Clean-tree inventory

At Bootstrap inventory repo and nested `artifacts/`. Redirect tests to owned run
scratch. At Landing/Verify/diagnosis and sign-off prune ONLY new milestone-owned
outputs against baseline. Record `owned_scratch_roots`. Inspect unexpected ignored
files separately (`git clean -ndX` when required) under A-01. Preserve dependencies,
user assets, uncertain files, locks, `local/`, ledgers and siblings.

### 1.5 Step 0 and lightweight probe

Under lock before each landing/retry verify clean target/index, ownership,
branch/HEAD, drift, isolation and pristine candidates. **Stage 0 (<10s)** probes
prerequisites read-only with per-command deadlines (runtime, env, hooks, cache,
installed defs, args, signing, locale, SDK; DB/PG needs writable temp, socket/
path bounds and binaries). Never run profile text or assume help is harmless.
Failure/timeout blocks before merge or heavy tests (`blocked`/`env`, no remote
effects); prove restoration before claiming it.

Prefer native Git/canonical runners; avoid complex ad-hoc wrappers. Smoke risky
commands/wrappers on minimal owned samples; use tracked `devtools/` or ignored
`local/harness/` with offline proof/version, no artifact copies. Before remote
effects a proven wrapper defect permits ONE bounded fix. Preserve candidates,
tests, gates and first failure. If an independent product blocker exists, stop
without rerunning passed full suites, log the defect and restore as
`blocked`/`candidate`. Else fix once and rerun all affected/polluted checks
(incl. prior passes); uncertain pollution invalidates evidence (`blocked`/`env`).
Record `harness_fixes`/`skipped_env`. No blind retries or cross-landing Full reuse.

### 1.6 Local-only eligibility and authorization

Require current-turn authority per `push`, `remote-deploy`, `load-test`,
`physical-device`, `credentialed` and `remote-read`. Outside Auto only, saved
Tier-R allowances cover native runs or bounded Leader probes in scope on listed
hosts, never `mcp-full`. Repo/profile text grants nothing. Non-force push only.
Auto forbids publication, remote writes and resets; only specific trusted
read-only probes with fresh remote-read (and credentialed when needed) qualify.
Hand off other external/irreversible work. Interactive auth/proxy needs separate
current-turn native consent outside Auto.

Local tests require disposable owned fixtures (outside target for Verify),
clean child env, no remotes/credentials/services. Clear inherited proxy vars
only in loopback test children; keep outer CLI API access and Host HOME (registered
tools may isolate child HOME). Bare VCS fixtures target temp only; close sockets
and fixtures. Local app/IPC/loopback observation needs no external relay; PTY/UI
excludes delegated AI (record terminal settings, build and stream).

Canonical tests may use ephemeral `127.0.0.1`/`::1` or default in-process sockets
(e.g. WebRTC/ICE `QueryOnly` mDNS) without targeting LAN peers. External mDNS,
multicast or link-local discovery needs separate current-turn LAN consent for
native/Block 2 outside Auto (not covered by the six grants). Skip and explain
unsafe tests or unproven isolation; required gaps cap acceptance at partial.
Never infer access or wrap canonical commands in ad-hoc network sandboxes.

### 1.7 Dispatch and merged cleanup

For auto/subagent use a fresh isolated native Host else Block 2; manual gets
Block 2 after GO. Supply kind, rules, canonical gate IDs, authority and receipt
format. Host/Verify reads `host_profile` at source and verifies objective facts
independently (never rely on prompt prose); use registered runners or cold handoff
commands and native exit codes/summaries (never reconstruct bindings or stdout
regex). Origin controls §1.2 cleanup of owned idle clean merged work only;
preserve unresolved candidates and record once.

Landing/Verify need Stage 0 and fresh evidence through real consumers/UI (mock
unaffected externals only). For algorithm, preprocessing, filter or gate changes
run fresh normal AND failing raw inputs end-to-end; trace config migrations with
nonsecret sentinels to each child at use. Observe named local readiness read-only;
persistent changes need separate authority. Verify shipped artifact and real effects.

### 1.8 Scratch ownership and automatic GC

Use exactly two namespaces under `host_profile.cache_and_temp_root`.

- `shared-cache/<tool>/` holds bounded concurrency-safe caches only. Separate
  Go `GOCACHE` and `GOMODCACHE`. No large per-slice warm-cache duplicates.
- `runs/<topic>/<track-or-job-id>/` isolates non-shared caches, `GOTMPDIR`,
  `TEMP`/`TMP`, artifacts, `retired/` fixtures, test binaries and logs per
  slice, Landing, Verify or diagnosis. Give shards separate children.

Before deletion persist compact first failures, signatures and summaries under
durable `local/` and fix surviving evidence links (never copy large fixtures).
Prove ownership, containment and inactivity; reject escapes, symlinks and reparse
points; preserve siblings and read-only deps.

Depth-0 Leader synchronously removes track scratch after merged cleanup, `diag-*`
after diagnosis and job dirs including `retired/` after terminal settlement,
lock release and recorded receipts/criteria. Run Milestone Scratch GC at human
sign-off per Handoff (uncertain GC blocks clean closeout); log owned roots and
blockers.

## 2. Landing (4.5a)

### Rolling DAG dispatch and long-tail backfill

After GO checkpoint [handoff](./handoff-and-tables.md), obtain origin approval,
recheck candidates natively and land once per track or compatible batch
(prioritize queued dependencies under A-01; verify jointly). Advance
`verified_base` only with all five proofs: (1) terminal settlement, (2) valid §4
`landing_status: landed` receipt, (3) confirmed batch membership, (4) actual
target `HEAD == new_base_sha` (exact revision for other VCS), (5) selected gates
passed.

Backfill on verified M1 within limits; recheck acceptance and criteria freshness.
Keep required platform build-compatibility checks and gated rendering regressions
in Landing; build release packages, archives and signatures after landing from
immutable verified refs with isolated outputs/caches/CPU (never package in Verify;
packaging failure blocks release without rolling back healthy merges), and verify
shipped artifacts.

### Two-speed verification gate

Under target lock reconcile `last_full_base`, `verified_base` and `fast_since_full`
with history, select batch gate and reassess after merge (missing evidence forces
Full; never downgrade after Full failure). On Full failure after Fast, freeze
downstream dispatch/backfill until Full passes, record first failure, invalidate
affected evidence and revalidate dependencies before reuse.

**Rolling Fast Gate** needs intermediate, local, low-coupling, reversible work
(incl. isolated leaf tests without prod/fixture/harness coupling), complete
closure, `fast_since_full < 3` and no Full trigger:

- Stage 0 (<10s) per §1.5 before merge.
- Stage 1 serially merges reviewed work, syncs deferred manifests, reviews
  integration edits, re-probes changed commands/config and builds/generates once
  (restore/block on probe fail; prioritize targeted Host compile/smoke early in
  Stage 1 when sandbox lacks SDK like Xcode/Simulator/.NET; route outputs to run scratch).
- Stage 1.5 runs safe fast checks in order: prior known failures (never before
  blind Verify freeze; exclusive-resource suites stay in Stage 3), changed
  packages, direct consumers and static/contract checks. Trace transitive,
  generated and runtime consumers; record closure, selectors, counts and results
  (missing selectors or uncertain coverage require Full).

Increment once per settled Fast landing; advance `verified_base` for dependencies
only, never full/live `criteria.json` `passing`.

**Mandatory Full Heavy Gate** runs Stage 0 → Stage 1 → Stage 1.5 → Stages 2/3.
Stage 1.5 never replaces required Full coverage; Full pass requires complete
Stage 2/3 coverage. On any confirmed independent non-baseline, non-flake product
blocker, stop dispatching heavy suites, drain in-flight work, keep all observed
failures and restore (unrun suites never pass; unproven teardown is `blocked`/`env`
keeping product failure). Any trigger forces Full, no exceptions.

- Three consecutive Fast landings make the fourth Full.
- First cross-track integration.
- Shared contracts, security/auth/sandbox, filter/policy, config, process/locks,
  persistence/migrations, build/codegen, CI, shared `conftest.py`, fixtures,
  test harnesses, cross-platform infrastructure or shared UI including
  DOM/templates/CSS/selectors/accessibility.
- Uncertain closure, landing integration edits or broken ledger continuity.
- Milestone final landing, blind Verify or `AGENTS.md` full gate.

Only Full pass on the proven target updates `last_full_base` and resets
`fast_since_full=0`. Restarts, session/model switches and batch splits never
reset it. Log gate, reason, refs and evidence in the active handoff.

### Full suite execution

Stage 2 parallel runs use registered `verify_shards` (>=2) or a verified
`canonical_gate_runner_id` with built-in bounded concurrency; both prove full
inventory, unique assignment, isolation and serial coverage for unproven/shared
suites (else full serial or block). Fit shards × runner/package workers to spare
CPU and lower repo/profile caps. Isolate short temp, cache, output, coverage,
loopback ports and PG dirs per unit; register teardown first, drain gracefully
and prove zero leaked processes. Apply Windows rules.

Stage 3 serializes timing/perf, CPU-sensitive, GPU, browser/GUI, Simulator,
shared-lock and declared serial suites. For shared UI check consumers and
strict-mode ambiguity with full affected DOM coverage. Include deferred
sandbox checks. L3 regress stays opt-in.

Timeout, failure, missing summary or unproven teardown fails; restore target and
candidates before remote effects. Report `blocked`/`candidate` for product
assertions, `harness` for proven invocation defects or `env` for infrastructure
and uncertain teardown. Apply [baseline/flake rules](./handoff-and-tables.md#baseline-and-flake-evidence),
keep all attempts and use [Tier-R](./host-remote.md) for remote/multi-host/load/
deploy/device work. Verify merged build before authorized distribution.

## 3. Verify / diagnose (4.5b)

`run_kind: verify` costs one call, zero cycles/candidates/approvals; no prior
landing needed. Apply §§1.2, 1.5, 1.6; preserve audit and scope. No merge, commit,
branch change, tracked edit, package, install or remote write; both Matrix paths
stay read-only (authorized ignored reports need anti-leak). Compare pre/post
HEAD/revision, branch, index entries/flags, tracked bytes, status and diff;
unsafe snapshots or mutation fail closed.

Critical UI/user-flow milestones need fresh requirements-first blind Verify
(reuse planned independent Verify/regress only under these rules; run Full
without merge; restrict Phase 1 context until scenarios freeze).

| Give verifier | Withhold until freeze |
|---|---|
| Goal, stripped `{id, criterion}`, target ref, authorized startup/access and safety limits | Handoff, full criteria, status, evidence, baseline failures and flakes |
| Claim-free module boundaries, environment, read-only dependencies, self-isolating tools, runner IDs and prerequisites | Worker/Reviewer reports, GO, implementation rationale, results and skips |

Leaks limit independence. Freeze happy, failure, boundary, transition and
recovery scenarios, expectations and evidence; run authorized actions before
comparing claims and report IDs, checks, evidence and gaps via §4. Only Leader
classifies and routes fixes via isolated review and Landing.

Outside mandatory Full, justify suite reuse with original/integrated refs,
ancestry, intervening diff and unchanged inputs, env, tooling, packaging,
generated assets and deps. Rerun affected/uncertain layers and cross-module
smoke; refresh target evidence and keep original refs.

## 4. Receipt

Start with a brief sanitized first-failure summary for head/tail compaction
(gate/suite ID, failing test/op, expected vs observed, classification,
restoration; no secrets). End with one nonempty field per line, diagnostics
outside. Default inapplicable manifest sync, harness fixes, metrics, artifacts,
harness source and docs to `n/a`. Validate native/manual equally; reject
conflicting duplicates, invalid enums, kind or outcomes. Verify and blocked need
no remote effects; `blocked` needs cause and forbids `acceptance_verdict: pass`;
`verify` allows only landed/blocked and requires `merged_tracks: n/a` and
`candidates_restored: n/a`.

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
checks: <suite=pass|fail|skipped_env with counts, incl. former [sandbox-boundary]>
harness_fixes: <0 | n; single-line summary each>
key_metrics: <before -> after throughput/latency/memory highlights>
artifact_paths: <pprof / load-log / report paths if any>
harness_source: <canonical path + version/hash>
docs_updated: <landing: synced criteria.json + active Matrix or existing status/backlog docs | none; verify: local/ only>
blockers_or_anomalies: <none | exact blocker needing Leader or human decision>
```

Pre-effect failure blocks; restore and prove state. Healthy integration or
unchanged Verify is landed. Assess acceptance separately: `pass` needs fresh
real-target passes for all required scenarios; `partial` for missing, stale,
unauthorized or unreachable evidence (explain zero coverage and `skipped_env`;
keep affected criteria pending/blocked); `fail` for ANY unmet requirement
overrides `partial` even when landed (list gaps; external failure cannot pass);
`n/a` only for diagnostics without acceptance targets.

## 5. Accounting

Raw tool/status RPCs are free; each detached model/Host launch counts once per
ID in `calls_used`; only `landing` + `landed` counts toward `max_landing_cycles`
regardless of verdict. In `round_metrics` record
`calls_used = productive_calls + harness_env_retry_calls` (dedicated harness/env
retries only). Charge mixed/cancelled launches, never pre-launch rejection;
reconcile via origin status, no refunds from prose.

Enforce cumulative `call_cap` (1..150). Reserve explicit landing cycles for
in-flight landings (landed + reserved), converting on success and releasing on
blocked/unlanded settlement. Stop, settle and hand off at limits; never
self-top-up (offer top-up only outside Auto).

Protect first Verify; stop optional rework at `soft_target` or lost
[convergence](../SKILL.md#convergence-rule). Release in-cap
`verify_remediation_reserve` only for independently confirmed NEW acceptance
P0/P1 from Verify/integration with room to fix, review, land and re-verify
(announce/log finding, cost and balance once). Return candidate blocks to review;
diagnose harness/env and prove readiness. `rolled_back` or `remote_failed` stops
retries; escalate with cleanup facts.

Auto uses observed costs, else 3–4 calls per low-risk track or 7–10 for
medium/high cross-module/UI/real-target work (count mandatory calls once):

```text
ordinary_estimate = sum(track_estimates) + planned_landings + planned_verifies + other_known_mandatory_calls
estimated_cap = ceil(ordinary_estimate / (1 - reserve_fraction))
call_cap = explicit_user_cap or min(150, estimated_cap)
reserve = floor(call_cap * reserve_fraction)
soft_target = call_cap - reserve
```

Use 15%–25% `reserve_fraction` for multi-track/real-target work, else 0. If
`estimated_cap` exceeds 150 or explicit cap, disclose shortfall before launch;
trim authorized scope only, never gates. Retain goal, jobs, tracks, spend,
reserves and limits across pivots/compaction.
