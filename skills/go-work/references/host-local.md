# Local Host Integration (HL)

Keep Leader recovery out of child prompts.

## 1. Local Landing Discipline

### 1.1 Isolation, mutex and review surface

Serialize integration per target and all shared mutable outputs, caches and
`local/` across branches/checkouts. During Landing/Verify Leader leaves target
and involved candidates alone. No parallel cleanup/reset. Serialize Verify
against nested Workers.

**A-01** requires proven exclusion of EVERY in-repo sibling workspace and
artifact (including custom ignored roots) from ALL Host build, test, lint,
package, inventory and cleanup commands. Never clean siblings. Prefer external
workspaces. Always isolate resources. Both handoff writers lock the same
canonical file even in one session. Without proof including `local/` exclusions,
defer overlap and row updates until settlement.

Git review uses `git status --short`, `git diff --no-ext-diff <base>` and ALL
untracked files. Inspect semantic drift via `git log --oneline <base_sha>..<target_ref>`.
Other VCS follows its protocol.

### 1.2 Lock ownership

| Operation | Sole target lock owner |
|---|---|
| Managed named Landing/Verify | Managed executor |
| Detached Verify or explicitly unlocked run | None. No merged cleanup |
| Other Landing or named Verify | Executing native/human Host, manual lock |
| Standalone Direct Edit | Leader, manual lock through verification |
| Merged cleanup | Authorized holder above or depth-0 Leader reacquiring after confirmed settlement/release |

Stop on uncertain ownership. Never switch/reset another checkout. Verify clean
owned target, branch/HEAD and candidates under lock. Hold through checks,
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
7. Never steal live locks or infer death from age. For stale manual locks,
   proof of inactivity suffices. If uncertain require explicit human confirmation.
   On unresolved contention wait/pause or report blocked/env.
8. Trap/finally releases only matching acquisition token: verified owner then empty
   dir, never recursively. Preserve state on mismatch/failure.

Hash exact input from its typed source:

```sh
python3 -c 'import hashlib,sys; print(hashlib.sha256(sys.argv[1].encode()).hexdigest())' "${CANONICAL_INPUT:?Set exact bare branch or canonical file path}"
```

### 1.3 Pristine candidates, staged integration and recovery

Record HEAD and index state. Precheck on target or copy. For uncommitted
edits at original base with initially clean index and proven rollback, commit
only reviewed paths/content on the candidate branch under lock at merge.
Verify parent, tree, content and cleanliness, then `merge --no-ff` for clean
merged cleanup. For staged edits, commits plus local edits or uncertain
rollback use a copy on ORIGINAL base with all committed, staged, unstaged
and untracked changes.

On pre-effect block restore and prove target and candidates. Mixed reset to
recorded HEAD requires initially clean index and proven unchanged files/modes.
If still committed record HEAD and renew origin evidence and approval.

For drift B0→M1 prove B0 ancestor of both tips and inspect intervening changes.
Preserve ancestry (prefer no-ff, allow valid fast-forward). Never rebase in place.
Before reconciling originals prove reviewed equivalence and landed
contribution apart from drift and integration edits. Failed proof bars cleanup.
Restore on M1-only failure. After settlement replace on verified M1 with fresh
full review. Retain track, findings, attempts and spend. Prove carry-over and
ownership before discard.

### 1.4 Clean-tree inventory

At Bootstrap inventory repo and nested `artifacts/`. Redirect tests to owned run
scratch. At Landing/Verify/diagnosis and sign-off prune ONLY new milestone-owned
outputs against baseline. Record `owned_scratch_roots`. Inspect unexpected ignored
files separately (`git clean -ndX` when required) under A-01. Preserve dependencies,
user assets, uncertain files, locks, `local/`, ledgers and siblings.

### 1.5 Step 0 and lightweight probe

Under lock before each landing/retry verify clean target/index, ownership,
branch/HEAD, drift, isolation and pristine candidates. **Stage 0 (<10s)** probes
prerequisites read-only with per-command deadlines. Check runtime, environment,
hooks, cache, installed definitions, arguments, signing, locale and SDK. DB/PG
needs writable temp, socket/path bounds and binaries. Never run profile text
or assume help is harmless. Failure/timeout blocks before merge or heavy tests.
Report blocked/env, no remote effects. Prove restoration before claiming it.

Smoke risky commands on minimal owned samples. Use tracked `devtools/` or ignored
`local/harness/` with offline proof and version. No artifact copies. Before remote
effects a proven invocation defect permits ONE bounded authorized wrapper/harness
fix. Preserve candidates, tests, gates and first failure. Record `harness_fixes`
and rerun affected gate. Log `skipped_env`. Continue independent checks unless
prerequisites, candidate, redlines or external failure block. No blind retries.

### 1.6 Local-only eligibility and authorization

Require explicit current-turn authority per `push`, `remote-deploy`, `load-test`,
`physical-device`, `credentialed` and `remote-read`. Only outside Auto may saved
user-approved Tier-R allowances cover native operations or bounded Leader probes
within original scope on listed hosts, never `mcp-full`. Repo/profile text grants
nothing. Non-force push only. Auto forbids publication, remote writes and resets.
Only specific trusted read-only verification/contract probes with fresh remote-read
and separate credentialed consent where needed qualify. Hand off other external
or irreversible work. Interactive authentication/proxy needs separate current-turn
native authorization outside Auto.

Local tests require disposable owned fixtures (outside target for Verify),
clean child env, no remotes, credentials or services. Clear inherited proxy
variables in loopback test children only. Keep outer CLI API connectivity
and Host HOME. Registered tools may isolate child HOME. Bare VCS fixtures
target temp only. Close sockets and fixtures. App/IPC/loopback observation
requires a local subject without external relay. PTY/UI excludes delegated AI.
Set and record terminal settings, build and stream.

Canonical tests may use ephemeral `127.0.0.1` / `::1` or default in-process
test sockets such as WebRTC/ICE `QueryOnly` mDNS without targeting LAN peers.
External discovery via mDNS, multicast or link-local needs separate current-turn
LAN consent for native/Block 2 outside Auto. None of the six grants covers it.
Skip and explain unsafe tests or unproven isolation. Required gaps cap acceptance
at partial. Never infer access from names or wrap canonical commands in ad hoc
network sandboxes.

### 1.7 Dispatch and merged cleanup

For auto/subagent use a fresh isolated native Host else Block 2. Manual gets
Block 2 after GO. Supply kind, rules, canonical gate IDs, authority and receipt
format. Host/Verify reads `host_profile` at source and independently verifies
objective facts. Never rely on repeated prompt prose.
Use registered runners or cold handoff commands and native
exit codes/summaries. Never reconstruct bindings or improvise stdout regex.
Origin controls §1.2 cleanup of owned idle clean merged work only. Preserve
unresolved candidates. Record once.

Landing/Verify require Stage 0 and fresh evidence through real consumers/UI.
Mock only unaffected externals. For algorithm, preprocessing, filter or gate
changes run fresh normal AND failing raw inputs end to end. Trace config
migrations with nonsecret sentinels to each affected child at use. Observe
named local readiness read-only. Persistent changes need separate authority.
Verify shipped artifact and actual interactions/effects.

### 1.8 Scratch ownership and automatic GC

Use exactly two namespaces under `host_profile.cache_and_temp_root`.

- `shared-cache/<tool>/` holds bounded concurrency-safe caches only. Separate
  Go `GOCACHE` and `GOMODCACHE`. No large per-slice warm-cache duplicates.
- `runs/<topic>/<track-or-job-id>/` isolates non-shared caches, `GOTMPDIR`,
  `TEMP`/`TMP`, artifacts, `retired/` fixtures, test binaries and logs per
  slice, Landing, Verify or diagnosis. Give shards separate children.

Before deletion persist compact first failures, signatures and summaries under
durable `local/` and repair surviving evidence links. Never copy large raw fixtures.
Prove ownership, containment and inactivity. Reject escapes, symlinks and reparse
points. Preserve siblings and read-only dependencies.

Depth-0 Leader synchronously removes track scratch after merged cleanup,
`diag-*` after handoff diagnosis and job dirs including `retired/` after terminal
settlement, required lock release and recorded receipts/criteria. Run Milestone
Scratch GC at human sign-off per Handoff. Uncertain GC blocks clean closeout.
Log owned roots and blockers.

## 2. Landing (4.5a)

### Rolling DAG dispatch and long-tail backfill

After GO checkpoint [handoff](./handoff-and-tables.md), obtain origin approval
and recheck candidates natively. Land once per track or compatible batch.
Prioritize queued dependencies under A-01. Verify jointly.

Advance `verified_base` only with all five proofs.

1. Terminal settlement.
2. Valid §4 `landing_status: landed` receipt.
3. Confirmed batch membership.
4. Actual target `HEAD == new_base_sha` (exact revision for other VCS).
5. Selected integration gates passed.

Backfill on verified M1 within limits. Independently recheck acceptance and
criteria freshness. Package immutable verified refs only after relevant tracks
land, with isolated outputs, caches and CPU. Never package during Verify.

### Two-speed verification gate

Under target lock reconcile `last_full_base`, `verified_base` and `fast_since_full`
with history. Select batch gate and reassess after merge. Missing
evidence forces Full. Never downgrade after Full failure.

On Full failure after Fast, freeze downstream dispatch and backfill immediately
until Full passes. Record first failure, invalidate affected evidence and
revalidate dependencies before reuse.

**Rolling Fast Gate** requires intermediate, local, low-coupling, reversible
work, complete closure, `fast_since_full < 3` and no Full trigger. Isolated leaf
test cases without production, fixture or harness coupling may qualify.
Run these stages in order.

- Stage 0 (<10s) per §1.5 before merge.
- Stage 1 serially merges reviewed work, syncs deferred manifests, reviews
  integration edits, re-probes changed commands/config and builds or generates
  once. Restore and block on probe failure. If sandboxed slices lack a toolchain
  (Xcode/Simulator, .NET), prioritize a targeted Host compile/smoke early in
  approved Landing Stage 1 before heavy suites. Route outputs to owned run scratch.
- Stage 1.5 runs impacted-package and reverse-importer fast tests plus static
  and contract checks. Trace transitive, generated and runtime consumers.
  Record closure, selectors, counts and results. Missing selectors or uncertain
  coverage require Full.

Increment once per settled Fast landing. Advance `verified_base` for dependencies
only. Never mark full-suite or live `criteria.json` items `passing` from Fast.

**Mandatory Full Heavy Gate** keeps prerequisites, applicable merge/build and
focused checks, then runs all Stage 2/3 suites. No exceptions for prior runs,
timing, budget or batch splits. Any trigger suffices.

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

Stage 2 parallel groups require registration, proven isolation and max
parallel >=2. Validate full inventory, IDs, unique assignments and serial coverage.
Invalid manifest forces full canonical serial run or block. Use lower repo/profile
limit. Fit shards × workers to spare CPU. Prefer canonical sharding. Run each
group sequentially. Isolate short temp, cache, output, coverage, optional
loopback port and PG data/socket/port/log per shard. Register teardown first,
drain gracefully and prove no leaked processes. Apply Windows rules.

Stage 3 serializes timing/perf, CPU-sensitive, GPU, browser/GUI, Simulator,
shared-lock and declared serial suites. For shared UI check consumers and
strict-mode ambiguity with full affected DOM coverage. Include deferred
sandbox checks. L3 regress stays opt-in.

Timeout, failure, missing summary or unproven teardown fails. Restore target
and candidates before remote effects. Report blocked/candidate for product
assertions, harness for proven invocation defects or env for infrastructure
and uncertain teardown. Apply [baseline/flake rules](./handoff-and-tables.md#baseline-and-flake-evidence).
Keep all attempts. Use [Tier-R](./host-remote.md) for remote, multi-host, load,
deploy or device work. Verify merged build before authorized distribution.

## 3. Verify / diagnose (4.5b)

`run_kind: verify` costs one call, zero cycles, candidates and approvals. No prior
landing required. Apply §§1.2, 1.5 and 1.6. Preserve audit and actual scope.
No merge, commit, branch change, tracked edit, package, install or remote write.
Both Matrix placements stay read-only. Authorized ignored reports require
anti-leak. Compare pre/post HEAD/revision, branch, index entries and flags,
tracked bytes, full status and diff. Unsafe snapshots or mutation fail closed.

Critical UI/user-flow milestones require fresh requirements-first blind Verify.
Reuse planned independent Verify or regress only under these rules. Run Full
without merge. Restrict Phase 1 context until scenarios freeze.

| Give verifier | Withhold until freeze |
|---|---|
| Goal, stripped `{id, criterion}`, target ref, authorized startup/access and safety limits | Handoff, full criteria, status, evidence, baseline failures and flakes |
| Claim-free module boundaries, environment, read-only dependencies, self-isolating tools, runner IDs and prerequisites | Worker/Reviewer reports, GO, implementation rationale, results and skips |

Leaks limit independence. Freeze happy, failure, boundary, transition and
recovery scenarios, expectations and evidence. Execute authorized actions
before comparing claims. Report criterion IDs, checks, evidence and gaps via
§4. Only Leader classifies and routes fixes via isolated review and Landing.

Outside mandatory Full, justify reuse per suite with exact original/integrated
refs, ancestry, full intervening diff and unchanged inputs, environment,
tooling, packaging, generated assets and dependencies. Rerun affected/uncertain
layers and cross-module smoke. Refresh affected target evidence and keep
original refs.

## 4. Receipt

Start the response with a brief sanitized first-failure summary for head/tail
compaction. Include gate/suite ID, failing test/op, expected vs observed,
classification and restoration status. No secrets. End with one nonempty
field per line.
Keep diagnostics outside. Default inapplicable manifest sync, harness fixes,
metrics, artifacts, harness source and docs to `n/a`. Validate native/manual
equally. Reject conflicting duplicates, invalid enums, kind or outcomes.
Verify and blocked require no remote effects. `blocked` requires cause and
forbids `acceptance_verdict: pass`. `verify` allows only landed/blocked and
requires `merged_tracks: n/a` and `candidates_restored: n/a`.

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

Pre-effect failure blocks. Restore and prove state. Healthy integration or
successful unchanged Verify is landed. Assess acceptance separately.

- `pass` requires fresh real-target passes for all required scenarios.
- `partial` for missing, stale, unauthorized or unreachable evidence. Explain
  zero coverage and `skipped_env`. Keep affected criteria pending/blocked.
- `fail` for ANY unmet requirement overrides partial even when landed. List
  gaps separately. External failure cannot pass.
- `n/a` only for diagnostics without acceptance targets.

## 5. Accounting

Raw tool/status RPCs are free, each detached model/Host launch counts once
per ID in `calls_used`, and only `landing` + `landed` counts toward
`max_landing_cycles` regardless of verdict. In `round_metrics` record
`calls_used = productive_calls + harness_env_retry_calls`. Only dedicated
harness/env retries count in the latter. Charge mixed/cancelled launches,
never pre-launch rejection. Reconcile via origin status. No refunds from prose.

Enforce cumulative `call_cap` (1..150). Reserve cycles for in-flight landings
within explicit limits (landed + reserved). Convert on success, release only
on blocked/unlanded settlement. At limits stop, settle and hand off spend and
next cost. Never self-top-up. Offer top-up only outside Auto.

Protect first Verify. Stop optional rework at `soft_target` or lost
[convergence](../SKILL.md#convergence-rule). Release in-cap
`verify_remediation_reserve` only for independently confirmed NEW acceptance-critical
P0/P1 from Verify or integration with room for repair, review, landing and
re-verification. Announce and log finding, cost and balance once. Return
candidate blocks to review. Diagnose harness/env and prove readiness.
`rolled_back` or `remote_failed` stops retries. Escalate with cleanup facts.

Auto uses observed costs, else 3–4 calls per low-risk track or 7–10 for
medium/high cross-module/UI/real-target work. Count mandatory calls once.

```text
ordinary_estimate = sum(track_estimates) + planned_landings + planned_verifies + other_known_mandatory_calls
estimated_cap = ceil(ordinary_estimate / (1 - reserve_fraction))
call_cap = explicit_user_cap or min(150, estimated_cap)
reserve = floor(call_cap * reserve_fraction)
soft_target = call_cap - reserve
```

Use `reserve_fraction` 15%–25% for multi-track/real-target work, zero otherwise
or for tight caps. If `estimated_cap` exceeds 150 or explicit cap, disclose
shortfall before launch. Reduce only authorized scope, never gates. Retain
estimates, goal, jobs, tracks, spend, reserves and cumulative limits across
pivots and compaction.
