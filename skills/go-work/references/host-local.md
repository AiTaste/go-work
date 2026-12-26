# Local Host Integration (HL)

Apply with active protocols. Keep Leader recovery out of child prompts.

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

Record HEAD and index cleanliness. Precheck in target or integration copy.
Land staged edits from a copy. Commit in place only at merge. On pre-effect
block restore and prove both target and candidates. Mixed reset to recorded
HEAD requires initially clean index and proven unchanged files/modes.
If still committed record HEAD and renew origin evidence and approval.

For drift B0→M1 prove B0 ancestor of both tips and inspect intervening changes.
Use ancestry-preserving three-way merge (prefer no-ff, valid fast-forward allowed).
Never rebase candidates in place. Copy on ORIGINAL base includes all committed,
staged, unstaged and untracked changes. Prove reviewed equivalence and landed
contribution separately from drift and integration edits before reconciling the
original. Failed proof blocks cleanup. M1-only failures require restoration.
After settlement replace on verified M1 with fresh full review, retaining logical
track, findings, attempts and spend. Prove carry-over and ownership before discard.

### 1.4 Clean-tree inventory

At Bootstrap inventory repo and nested `artifacts/`. Redirect tests to owned run
scratch. At Landing/Verify/diagnosis and sign-off prune ONLY new milestone-owned
outputs against baseline. Record `owned_scratch_roots`. Inspect unexpected ignored
files separately (`git clean -ndX` when required) under A-01. Preserve dependencies,
user assets, uncertain files, locks, `local/`, ledgers and siblings.

### 1.5 Step 0 and lightweight probe

Before each landing/retry under lock verify clean target and index, ownership,
branch/HEAD, drift, isolation and pristine candidates. **Stage 0 (<10s)** is
a read-only prerequisite probe with command-specific deadlines. Check active
runtime, environment, hooks, cache, installed definitions, arguments, signing,
locale and SDK. DB/PG needs writable temp, socket/path bounds and binaries.
Never run profile text or assume help is harmless. Failure/timeout blocks before
merge or heavy tests. Report blocked/env with no remote effects. Claim restoration
only with proof.

Smoke risky commands on minimal owned samples. Use tracked `devtools/` or ignored
`local/harness/` with offline proof and version, never artifact copies. Before
remote effects a proven invocation defect allows ONE bounded wrapper/harness
fix within authority. Preserve candidates, tests, gates and first failure.
Record `harness_fixes` and rerun the affected gate. Log `skipped_env` and continue
independent checks unless prerequisites, candidate, redlines or external failure
block. No blind retries.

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

Local tests use disposable owned fixtures, clean child environment, no remotes,
credentials or services. Bare VCS fixtures target temp only. Close all sockets
and fixtures. Verify uses fixtures outside target. Local app/IPC/loopback
observation requires an explicitly local subject without external relay. PTY/UI
also excludes delegated AI. Set and record terminal settings, build and stream.
Preserve Host HOME. Registered tools may isolate child HOME internally.

Canonical tests may use ephemeral `127.0.0.1` / `::1` or default in-process
test sockets such as WebRTC/ICE `QueryOnly` mDNS without targeting LAN peers.
External discovery via mDNS, multicast or link-local needs separate current-turn
LAN consent for native/Block 2 outside Auto. None of the six grants covers it.
Skip and explain unsafe tests or unproven isolation. Required gaps cap acceptance
at partial. Never infer access from names or wrap canonical commands in ad hoc
network sandboxes.

### 1.7 Dispatch and merged cleanup

For auto/subagent use fresh isolated native Host else Block 2. Manual always
gets Block 2 after GO. Supply kind, rules, canonical gate IDs, authority and
receipt format. Read profile facts at source. Use registered runners or cold
handoff commands and native exit codes/summaries. Never reconstruct bindings or
parse stdout with improvised regex. Origin controls cleanup under §1.2. Remove
only owned idle clean merged work. Preserve unresolved candidates. Record once.

Landing and Verify require Stage 0 and fresh evidence. Exercise changed producers
through real consumers/UI. Mock only unaffected externals. Algorithm, preprocessing,
filter or gate changes need fresh normal AND failing raw inputs through the
entire chain. Trace config migrations with nonsecret sentinels to each affected
child at use. Observe named local readiness read-only. Persistent changes need
separate authority. Verify shipped artifact and actual interactions/effects.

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
Keep owned roots and blockers recorded.

## 2. Landing (4.5a)

### Rolling DAG dispatch and long-tail backfill

After GO checkpoint the [active handoff](./handoff-and-tables.md), obtain origin
approval and recheck each candidate natively. Land once per track or compatible
batch. Prioritize queued dependencies under A-01. Always verify jointly.

Advance `verified_base` only on ALL five proofs together.

1. Terminal settlement.
2. Valid §4 `landing_status: landed` receipt.
3. Confirmed batch membership.
4. Actual target `HEAD == new_base_sha` (exact revision for other VCS).
5. Passing integration gates for the selected speed.

Backfill on verified M1 within limits. Independently recheck acceptance and
criteria freshness. Package only from immutable verified refs with isolated
outputs, caches and CPU after relevant tracks land. Never package during Verify.

### Two-speed verification gate

Under target lock reconcile `last_full_base`, `verified_base` and `fast_since_full`
with actual history. Select the gate for the entire batch and reassess after
merge. Missing evidence forces Full. Never fall back to Fast after Full fails.

If mandatory Full fails after Fast landings, immediately freeze downstream
dispatch and backfill from the unverified Fast baseline. Record the first failure
and invalidate affected dependent evidence. Keep dispatch frozen until Full
passes, then revalidate dependencies before reuse.

**Rolling Fast Gate** is only for intermediate rolling landings with proven
local, low-coupling, reversible impact, complete dependency closure and
`fast_since_full < 3`. Run all three stages in order.

- Stage 0 (<10s) follows §1.5 before merge.
- Stage 1 serially merges reviewed work, syncs deferred manifests, reviews
  integration edits, re-probes changed commands/config and builds or generates
  once. Probe failure restores and blocks.
- Stage 1.5 runs impacted-package and reverse-importer fast tests plus static
  and contract checks. Record closure, selectors, counts and results. Trace
  transitive consumers including generated and runtime dependencies. Missing
  selectors or uncertain coverage require Full.

Increment the counter once per settled Fast landing. Fast advances `verified_base`
only to unblock downstream work. Never mark full-suite or live `criteria.json`
items `passing` from Fast.

**Mandatory Full Heavy Gate** retains prerequisites, merge/build where applicable
and required focused checks, then runs the full Stage 2/3 suite. Never bypass
it using earlier runs, harness-only changes, timing, budget or batch splits.
Any one trigger suffices.

- Three consecutive Fast landings make the fourth Full.
- First cross-track integration.
- Shared contracts, security/auth/sandbox, filter/policy, config, process/locks,
  persistence/migrations, build/codegen/CI/test-harness, shared UI or cross-platform
  infrastructure. Include shared DOM/templates/CSS/selectors/accessibility.
- Uncertain dependency closure, integration edits during landing or broken
  ledger continuity.
- Milestone final landing, blind Verify or `AGENTS.md` full gate.

Only a passing Full on the proven target updates `last_full_base` and resets
`fast_since_full=0`. Restarts, session switches, model changes and batch splits
never reset it. Record gate, reason, refs and evidence in the active handoff.

### Full suite execution

Stage 2 permits parallel registered groups only with proven isolation and max
parallel >=2. Validate complete mandatory inventory, IDs, unique assignments
and serial coverage. Invalid manifest requires complete canonical serial run
or block. Use lower repo/profile limit. Shards × workers must fit CPU remaining
after jobs. Prefer canonical sharded runner. Run sequentially within groups.
Each shard owns short temp, cache, output, coverage, optional loopback port and
private PG data/socket/port/log. Register teardown first, drain gracefully and
prove zero leaked processes. Apply Windows rules where relevant.

Stage 3 runs timing/perf, CPU-sensitive, GPU, browser/GUI, Simulator, shared-lock
and declared serial suites one at a time. For shared UI inspect consumers and
strict-mode ambiguity and run full affected DOM coverage. Include deferred
sandbox checks. L3 regress stays opt-in.

Timeout, failure, missing summary or unproven teardown fails the gate. Restore
target/candidates before remote effects. Report blocked with candidate cause for
product assertions, harness for proven invocation defects or env for infrastructure
and uncertain teardown. Apply [baseline/flake rules](./handoff-and-tables.md#baseline-and-flake-evidence).
Retain every attempt. Follow [Tier-R](./host-remote.md) for remote, multi-host,
load, deploy or device work. Verify merged build before authorized distribution.

## 3. Verify / diagnose (4.5b)

`run_kind: verify` costs one call, zero cycles, candidates and approvals. No prior
landing required. Apply §§1.2, 1.5 and 1.6. Preserve audit and actual scope.
No merge, commit, branch change, tracked edit, package, install or remote write.
Both Matrix placements stay read-only. Authorized ignored reports require
anti-leak. Compare pre/post HEAD/revision, branch, index entries and flags,
tracked bytes, full status and diff. Unsafe snapshots or mutation fail closed.

For critical UI/user-flow milestones use fresh requirements-first blind Verify.
Reuse a qualifying planned independent Verify or regress only if it meets these
conditions. Always run Full without merging. Freeze scenarios before exposure
to claims.

| Give verifier in Phase 1 | Withhold until freeze |
|---|---|
| Original goal, stripped `{id, criterion}`, target ref, authorized startup/access and safety limits | Handoff, full criteria, status, evidence, baseline failures and flakes |
| Claim-free module boundaries, environment, read-only dependencies, self-isolating tools, runner IDs and prerequisites | Worker/Reviewer reports, GO, implementation rationale, results and skips |

Leaked context limits independence. Derive happy, failure, boundary, transition
and recovery scenarios. Freeze expected outcomes and evidence, execute authorized
actions, then compare claims. Report criterion IDs, checks, evidence and gaps via
§4 to Leader. Only Leader classifies and routes repairs.

Never edit during Verify. Route fixes through isolated review and controlled
Landing. Outside mandatory Full, reusing unaffected evidence requires exact
original and integrated refs, ancestry, full intervening diff and unchanged suite
inputs, environment, tooling, packaging, generated assets and dependencies.
Justify per suite. Rerun affected/uncertain layers and cross-module smoke,
refresh affected target evidence and retain original evidence refs.

## 4. Receipt

Return a final nonempty field per line. Keep diagnostics outside. Six optional
fields default to `n/a` when inapplicable (manifest sync, harness fixes, metrics,
artifacts, harness source, docs). Validate native/manual equally. Reject conflicting
duplicates, enums, kind or outcomes. Verify allows landed/blocked only. Verify
and blocked runs require no remote effects. Blocked needs cause.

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
docs_updated: <landing: criteria.json + active Regression Matrix (docs/REGRESSION-MATRIX.md or local/regression-matrix.md) or existing repo status/backlog docs if synced | none; verify: local/ only>
blockers_or_anomalies: <none | exact blocker needing Leader or human decision>
```

Pre-effect gate failure means blocked. Restore and prove state. Healthy
integration or successful unchanged Verify is landed. Assess acceptance separately.

- `pass` requires all required scenarios passed with fresh real-target evidence.
- `partial` covers missing, stale, unauthorized or unreachable evidence. Explain
  zero coverage and `skipped_env`. Keep affected criteria pending/blocked.
- `fail` for ANY unmet required criterion overrides partial even when landed.
  List gaps separately. External failure can never pass.
- `n/a` only for diagnostics without acceptance targets.

## 5. Accounting

In `round_metrics` record `calls_used = productive_calls + harness_env_retry_calls`.
Only dedicated harness/env retries count in the latter. Charge each launch once,
even mixed/cancelled. Pre-launch rejection is free. Reconcile uncertainty via
origin status. No refunds from prose.

Each Host launch costs one cumulative `call_cap` (1..150) call. Only landing
kind plus landed consumes a cycle regardless of verdict. Reserve explicit
`max_landing_cycles` for all in-flight landings. Landed plus reserved cannot
exceed limit. Convert reservation on success, release only on blocked/unlanded
settlement. At limits stop dispatch, settle and hand off spend and next cost.
Never self-top-up. Offer top-up only outside Auto.

Protect first Verify. Stop discretionary rework at `soft_target` or loss of
[convergence](../SKILL.md#convergence-rule). Release in-cap
`verify_remediation_reserve` only for independently confirmed NEW acceptance-critical
P0/P1 from Verify or real integration with capacity for repair, review, landing
and re-verification. Announce and log finding, cost and balance once. Candidate
blocks return to review. Harness/env needs diagnosis and readiness proof.
`rolled_back` or `remote_failed` stops retries immediately. Escalate with cleanup facts.

Auto uses observed costs first, else 3–4 calls per low-risk track and 7–10 for
medium/high cross-module/UI/real-target work. Include mandatory calls once.

```text
ordinary_estimate = sum(track_estimates) + planned_landings + planned_verifies + other_known_mandatory_calls
estimated_cap = ceil(ordinary_estimate / (1 - reserve_fraction))
call_cap = explicit_user_cap or min(150, estimated_cap)
reserve = floor(call_cap * reserve_fraction)
soft_target = call_cap - reserve
```

Use `reserve_fraction` 15%–25% for multi-track/real-target milestones, zero
otherwise or with tight caps. If `estimated_cap` exceeds 150 or the explicit
cap, disclose shortfall before launch. Reduce authorized scope only, never gates.
Keep estimates in session/handoff. Preserve goal, jobs,
tracks, spend, reserves and cumulative limits across pivots and compaction.
