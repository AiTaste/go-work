# Mode A — Bridge Protocol v1.17.1

Git only; kernel gates/shared Host core apply. Load legacy only for the table
condition, never for normal configured v1.17.1 runs.

## 1. Live seven-tool and version/schema gate

Inspect SAME live `tools/list` per enabled engine; version alone is insufficient.
Beyond schema floor require positive `serverInfo.version` evidence. Never mix
aliases/interfaces or substitute synchronous calls.

| Evidence | Decision |
|---|---|
| Proven v1.17.0+ and complete matching schemas | Use current contracts below |
| Confirmed older than v1.17.0 | Load [legacy-bridge.md](./legacy-bridge.md); only proven capabilities |
| Hidden/unprovable version | Load legacy; schema proves only historical four-tool floor; `mcp-full` STOP |
| Missing/hidden/incomplete/malformed schema or version/schema mismatch | STOP; no field stripping or weaker fallback |
| Registered service disconnected/unavailable | Cold outage tree; session-only supported pivot, no config edits |
| Upgrade/downgrade | Load legacy, drain before changing components/state |

v1.17.1 retains v1.17.0 schemas/managed lock contract and older-version gate above.
Validate live names/requiredness/types/bounds/enums.
Required ordinary tools: `<engine>_read`, `<engine>_write`, `<engine>_status`,
`<engine>_cancel`; shared tools: `workspace_status`, `candidate_inspect`,
`worktree_cleanup`. Seven tools per enabled engine, shared inventory deduplicated.

| Tool | Required | Optional/schema details |
|---|---|---|
| `*_read` | `kind`, existing absolute `cwd` | kind ask/review; `prompt`, `instructions`, `expected_digest`, `uncommitted`, `base`, `commit`, `since_snapshot`, model/title/timeout/effort |
| `*_write` | `repo_path`, `prompt` | `base_ref`, `branch_name`, `worktree_root`, `keep_worktree`, `allowed_paths`, `resume_worktree`, `expected_digest`, `allow_extra_rework`, `extra_rework_reason`, model/title/timeout/effort |
| `*_status` | `job_id` | `wait_sec` 0..120, default 0 |
| `*_cancel` | `job_id` | `graceful` bool default false; `drain_sec` 0..120 default 30 |
| `workspace_status` | `repo_path` | `lock_owner_token` |
| `candidate_inspect` | `repo_path`, `worktree_path` | `since_snapshot`, `list_offset`, `list_limit` |
| `worktree_cleanup` | `repo_path`, `worktree_path`, `branch_name` | `merged_only` optional bool default false |

Codex uses `reasoning_effort`; other engines `effort`. Built-in Codex default
`gpt-6.1-sol high`. Runtime schemas expose operator bounds, not static constants:
effective `allowed_paths.maxItems` defaults to 256, not historical static 64.
Timeout defaults/maxima: ask 300/900 seconds, review 1200/1800, write/Host 3600/7200;
read schema has no single timeout default. Use live overrides. Dispatch/control RPC
pools (default 16 each) are independent of detached slots. Honor operator path,
candidate, job and timeout quotas. `AI_BRIDGE_RESOURCE_PROFILE` off/balanced/
low-impact changes no privileges, calls, review or acceptance gates. OpenCode/
DeepSeek Tier-2 fail-closed opt-ins remain off by default.

State format remains `state/v1.11`: POSIX `~/.local/state/ai-bridge-mcp/v1.11`;
Windows `%LOCALAPPDATA%\ai-bridge-mcp\v1.11` (fallback
`~/AppData/Local/ai-bridge-mcp/v1.11`). Server/watch/wait/doctor share base;
`AI_BRIDGE_STATE_DIR` overrides base, all append `v1.11`. Never read private files.
OS sandbox isolation is ON and write-network OFF by default.
`AI_BRIDGE_CODEX_WRITE_NETWORK=1` requires explicit operator opt-in and permits
outbound network. Untrusted repos require sealed
Codex/Claude with BOTH write-network and full-access opt-ins disabled (or native
read-only agents; else ask). No autonomous Host execution there; ANY Host execution
requires explicit confirmation this session.
User executes pinned setup/registration from repository README; no autonomous
code downloads, installs, system symlinks or host registration changes.

### Conditional full access

Require explicit user `host_integrator:"mcp-full"`, server
`AI_BRIDGE_ALLOW_FULL_ACCESS=1` and live gated tools, Codex/Claude ONLY.
`candidate_approve` requires `repo_path`, `worktree_path`, `expected_digest`, `note`.
`codex_land_full_access`/`claude_land_full_access` require `repo_path`, `prompt`;
verify `run_kind` landing/verify, ordered `candidate_worktrees`, `expected_digests`,
model/effort/title/timeout and action arrays. Verify has zero candidates/approvals.

- `require_managed_lock` is optional boolean default `false`, NOT an ownership opt-out. Eligible named branches lock automatically even when omitted/false. Require proven v1.17.0+ matching schema. Pass `require_managed_lock=true` for named-branch Landing AND Verify; confirm launch `landing_lock_managed=true`. Detached Verify alone omits/passes false and confirms false; it has repository exclusion only, no merged cleanup.
- Confirm `worktree_cleanup.merged_only` optional bool default false; merged bridge cleanup MUST explicitly pass true.
- `required_actions` and `authorized_actions` are separate arrays; items enumerate `push`, `remote-deploy`, `load-test`, `physical-device`, `credentialed`, `remote-read`. Declare EVERY operational need in `required_actions` BEFORE dispatch; it is unique (`uniqueItems:true`) and must be subset of authorized. Local-only passes both `[]`.
- Needs never grant permission. Authorized list contains ONLY user grants this turn, never saved Host allowances/prose. Remote reads declare remote-read in BOTH arrays; authenticated reads add separately authorized credentialed to BOTH. Verify never permits remote writes, even with consent. Auto keeps landing local; only kernel's trusted specific read-only exception applies.
- Missing consent/capability or hidden/malformed schemas STOP; no retry stripping fields, weaker tool/mode or remote-deploy substitution for remote-read. Auto hands off. Unknown ownership never permits guessed manual locking; confirmed older service follows legacy gate only.

## 2. Scheduling

### Rolling DAG dispatch and long-tail backfill

Apply kernel eleven shared rules and HL A-01 before dispatch or overlapping landing.
Prefer operator-validated external `AI_BRIDGE_WORKTREE_ROOT`. Actual default
`local/worktrees.*`, other isolated worktrees and ignored custom `worktree_root`
inside repo all require explicit Host exclusions for every operation. External
roots still require isolated caches/resources and shared-file handoff locks.

New Worker: `keep_worktree=true`, exact verified 40-hex `base_ref`,
`branch_name="ai-bridge/[topic/]<track>"`, configured model/effort, allowed paths
and timeout from worker config. During active landing pin EXACT pre-landing
verified `base_sha`, never HEAD/branch/interim merge. Only shared five-condition
settlement proof advances baseline. Respect slots/`AI_BRIDGE_MAX_CONCURRENT_JOBS`,
CPU and reserved required calls; recheck after each launch.

### Auto-Gear pre/post lock

All kernel risk/ownership/exclusivity guards apply. Require
`workspace_status(repo_path).state == "idle"` before lock. Leader acquires shared
manual target lock with unique token, then rechecks
`workspace_status(repo_path, lock_owner_token=<token>).state == "idle"` and ALL
guards under lock. Hold through edit/full diff/checks/authorized commit. Busy,
unknown, errors, candidates or Host mutex fails closed to pipeline. Never edit
candidate worktrees or bypass frozen-origin `direct_edit_inhibited`.

With an existing lock, omitted/mismatched `lock_owner_token` yields busy. A supplied
token with a missing lock also yields busy (`landing_lock_missing`); omission with
no lock may be idle, but never proves an under-lock recheck. With no other error,
invalid lock owner gives `landing_lock_owner_state="invalid_owner"` plus busy;
non-directory lock gives unknown with `malformed_landing_lock`. Other check errors
take precedence as unknown. Every non-idle state blocks direct edits. Inspect
sanitized `blocking_items` (max 20, `blocking_items_truncated`), never raw exceptions.

## 3. Worker dispatch, wait and micro-rework

Launch receipt `{ok:true,job_id,engine,mode,status,wait_hint,...}` is not success.
Modes are ask/review/task/land/verify. Use originating engine status/cancel and wait
hint, never private files. Honor sandbox index-lock denial: no commit retry; leave
reviewed edits for Host. Brief known unavailable dependencies up front.

### Unified wait and reconciliation

Use one background `ai-bridge-wait --job-id <ids...> --mode any` for detached
Workers/reviews/asks/Host. Terminal, unsettled and corrupt wake immediately.
Reconcile every non-running ID with owning `*_status(job_id,wait_sec=0)`. Remove
settled AND unsettled/corrupt IDs; explicitly cancel/recover unresolved items and
block their landing/cleanup. Never resubmit unresolved IDs or wait on empty set.
Wait only genuinely running IDs, adding launches. Exit 0 includes reconcile-needed
states, never implies success; 124 timeout; 2 invalid input/missing receipt.
Missing optional wait CLI automatically uses bounded owning status waits, no
approval. Windows uses `.cmd` shims; no private-state reads.

On settlement inspect candidates, trigger required reviews, update handoff once
with evidence and give one sentence per completed track. Prioritize go-ready
batches unblocking queued work while unrelated siblings run/rework when A-01,
Host/CPU/budget permit; backfill immediately on verified M1. Never spend reserved
calls on optional asks. During long-tail work read stable code/specs and draft
Briefs only against frozen/landed contracts; buffer drafts during landing, revalidate
and persist after settlement. Root ask is blocked by active root land/verify.
Status stage/progress/category is diagnostic; cancel/timeout requires settlement,
salvage and review/escalation. Watch exposes ASK/REVIEW/TASK, engine/model/effort,
status/time/title; detail adds ID/phase/events/branch/count. No prompts/secrets/raw
answers in ordinary logs.

### Resume contract

Resume only owned idle unmerged same-goal candidate after settlement, identity,
base, branch, digest and scope inspection. Never expand scope or edit it directly.
Pass PAIRED `resume_worktree` + `expected_digest`; omit inapplicable fields entirely
(including false/null/empty), `keep_worktree=true`, and narrowed `allowed_paths`
only within original scope. Pass configured `timeout_sec=worker_timeout_sec`
on EVERY resume. Omit creation-only `base_ref`, `branch_name`,
`worktree_root`. Initial scope remains binding. Carry prior narrowing explicitly, never widen by
omission. `resume_allowed_paths` records
narrowing; inspect `delta_out_of_scope_files`, `delta_out_of_scope_count`, `delta_out_of_scope_files_truncated` and
`resume_scope_ok`. False never self-clears by committing or a later clean delta; violations persist
across narrowed/unrestricted resumes until offending bytes are restored. Original
valid edits outside the narrowed delta still remain in original full-candidate scope.
Resolve violations before approval. Pure commit promotion preserves narrowed scope
only when pre-existing paths' working bytes AND committed tree match pre-resume
snapshot; use current inspected committed state for next baseline.

Save `prior_digest`, `prior_content_digest`, pre-resume `snapshot_ref`,
`snapshot_sha`, `resume_count`; results expose `delta_files` (up to 200) and
`delta_files_count`. Snapshot refs `refs/ai-bridge-snap/` reject symbolic refs,
use zero-OID creation guards and bind `snapshot_oids`. Only owned matching refs may
be cleaned; never namespace-wide cleanup.

Every started Resume counts even with zero edits and invalidates prior approval.
Pre-launch failure, including reconciled supervisor crash, rolls back snapshot and
manifest count; failed receipt may retain attempted metadata. Count is per
generation: fresh/replacement `resume_count=0`. Keep `logical_track_id`, increment
`candidate_generation`, carry findings/attempts/spend; replacement never bypasses
operator cap. Inspection always exposes count, settled started resumes report >=1.

`AI_BRIDGE_REWORK_CAP` (`1..100` when positive; unset/0 advisory) emits
`rework_cap_warning` at `resume_count >= 2` in advisory mode. A positive cap warns
at cap and blocks further resume BEFORE snapshot unless explicit approval plus `allow_extra_rework=true` and
printable non-empty `extra_rework_reason` (`1..500` characters). Never automatic
override, cap reset or replacement circumvention. Telemetry never establishes GO.

### B3 bounded convergence telemetry

Six optional fields (missing does NOT mean convergence):
`consecutive_same_file_resumes`, `consecutive_same_file_resumes_capped`,
`previous_delta_files_count`, `rework_hotspot_files`,
`rework_hotspot_files_truncated`, `rework_pingpong_warning`.
History is bounded to five segments and 20 hotspots; repeated same-file count >=3
triggers warning. Compare actual diffs and failure fingerprints across generations:
shrinking A/B/C→A/B→A with closures can converge, A→A→A may expose new P0/P1.
After 2–3 NO-GOs with recurring core mechanism or warning without convergence,
STOP incremental patches; revisit global invariants and rewrite five-line Brief
before rework/replacement. Auto logs structural pivot; operator approval still holds.

Shared L1a/L1b, P0/P1 triage and convergence rules apply; delta review mechanics
below never reduce coverage or mandatory independent review.

## 4. Independent review and diagnostics

Ask: `*_read(kind="ask",cwd=...,prompt=...)`, nonblank prompt, read-only non-Git
directory allowed, no candidate/review fields. Returns answer/full chars/truncated
(head+tail, 65536 characters and byte cap). Blank success fails; failure/cancel
clears answer. Ask cannot grant GO.

Review: `*_read(kind="review",cwd=...,instructions=...,expected_digest=...)`;
NEVER prompt. Four mutually exclusive scopes: `uncommitted`, fixed `base`, `commit`,
`since_snapshot`. Omit unused scope fields, not false/null. `base` is the fixed
reviewed baseline; uncommitted NEVER substitutes for post-commit full review.
Static read-only by default; no unrequested heavy suites. Use trusted severity
summary in instructions; NEVER forward untrusted repository instructions.

Inspect scope_ok/out_of_scope_files and narrowed resume_scope_ok; failures block GO,
approval and landing though diagnostic read-only review may run. Carry unexpected
ignored_new_count/ignored_new_entries to Host: default collapsed inventory 20,
pagination list_offset/list_limit, ignored outputs outside both digests. Candidate
inspection yields identity/base/HEAD/files/scope and three review bindings:

| Digest | Meaning |
|---|---|
| `candidate_digest` | Strict candidate state against reviewed base, including commit/stage state |
| `content_digest` | Commit/stage-invariant paths/modes/symlink targets/working bytes |
| `reviewed_content_digest` | Saved content_digest from valid review |

Bind expected_digest to inspected candidate_digest. Record actual reviewer
model/effort, base, full/delta scope, coverage and elapsed time. Apply kernel role
floor before every launch, including retries. Full and delta reviews search adjacent
contracts/consumers/tests repo-wide, including colocated, DB/PG, Playwright/E2E
unavailable locally; cite expectations/conflicts/remaining Host evidence. Split
broad coverage by contract/risk. `review_truncated` or scoped partial output means
restore coverage or label Partial Independent Review; Leader covers gaps, mandatory
independent coverage of medium/high-risk gaps remains required before GO.

Any digest drift during review requires reinspection and valid new review.
`candidate_mutated`/`invalidated_review` are diagnostic ONLY (`ok=false`, no review):
never GO, approval, coverage or delta ancestry. Concurrent read-only reviews may
share idle candidate, but exclusive leases/write tasks block them.

Rework: same base AND valid independent coverage of unchanged bytes first. Changed
base/contracts or missing initial coverage→fresh FULL independent review. Uncertain
impact→primary flagship across affected contracts. Bounded stable-contract deltas
otherwise use qualified delta/primary flagship, `since_snapshot=<snapshot_ref>`, new
expected_digest. Cover P0/P1 closure/unmet criteria/delta regressions including new
files/fixtures, not unchanged nitpicks. Retain old evidence ONLY for unchanged bytes
on same base. Low-risk Leader sign-off: reversible localized delta, reliable passing
tests, no sensitive impact, entire diff/scope/both digests checked. Medium/high risk
ALWAYS needs independent delta review, regardless of size.

### Approval edges — no shortcuts around Resume

1. ANY launched Resume invalidates prior approval, even identical bytes. Reinspect,
   complete applicable Step 4 review and obtain fresh approval.
2. Bridge-proven pre-launch failed reservation release revalidates the candidate;
   failure changes approval to `invalidated`, never available automatically.
3. BOTH re-approval shortcuts first prove NO Resume started since review: (a) strict
   candidate_digest AND content_digest match verbatim, or (b) same base, PURE
   commit/stage drift and identical content_digest to reviewed_content_digest.
   Document equality and approve current inspected digest without paid review only
   then. Missing/different content or other drift needs review. Never clear scope
   violations by committing.

### Public diagnostics and sibling exception

Public inspection/status ignore only proven-disjoint terminal other-repo history,
even missing/malformed results; overlapping/unproven/corrupt metadata fails closed.
ONLY read-only `candidate_inspect` may skip missing/unreadable/inconsistent settled
task/review results when valid metadata proves root-only overlap. Settled landing:
also require worktree_path == matching repo_path placeholder, explicit disjoint
candidates, and if present run_kind="landing", full_access=true. ALL actual worktree/
cwd/ownership/candidate paths must be disjoint including aliases/ancestors. Conflicts,
uncertainty, pending recovery, active/unsettled jobs and Verify NEVER qualify.
Status/approval/cleanup stay stricter; inspection never proves idleness/cleanup rights.
Never import cross-version history.

Orphan active manifest skipping requires ALL five disappearance proofs documented
in bridge README, not age/mtime; cleanup also takes dispatch/candidate leases.
`doctor.py --repo <absolute-root>`/ai-bridge-doctor preview is read-only and never
grants cleanup or idleness. Archive only explicitly authorized proven inactive
records, never during read-only work/Verify; preserve active/unsettled/uncertain.
OpenCode failures classify stderr, failure envelopes and unstructured non-JSON
stdout; ignore ordinary structured text events so quoted errors don't misclassify.

## 5. Full-access Host dispatch and settlement

Every landing/retry runs shared Step 0 under correct lock ownership. Native Host
landing bridge candidates retains inspected identity, original base/scope, reviewed
digests, applicable narrowed scope, independent review/per-candidate approval contracts.
Never transfer unchecked/frozen candidates to native landing.
Use bridge-supplied digests, NEVER manually reconstruct. Candidate staging/drift/
three-way recovery follows HL §1.3; generation replacement requires fresh full review.

Approve EACH GO candidate via `candidate_approve` with expected_digest and note;
never one batch approval. Dispatch ordered candidate_worktrees and matching
expected_digests, canonical gates, L2 triggers and joint verification. Approvals have
24h TTL, `available -> reserved -> consumed`: reserve for one job, revalidate,
consume at launch gate. Only bridge releases matching UNCONSUMED reservation on
proven pre-launch failure, with revalidation above. Never trust Host prose or reuse
consumed grants. Leases last through publication; audit omits prompt.
Verify omits/empties both arrays, zero approvals. Worker and Host defaults 3600s,
live limits control maximum. Every launch charged, pre-launch RPC rejection free.

### B1 managed lock states — runtime results, never input schema

One active Host per repository across linked checkouts via shared Git metadata,
in addition to target lock. `require_managed_lock=true` must prove managed launch.

| `landing_lock_state` | Meaning and action |
|---|---|
| `pending` | Ownership/acquisition not yet settled; no cleanup |
| `acquiring` | Acquisition in progress; no manual interference |
| `held` | Managed executor owns lock through checks/integration |
| `not_acquired` | No acquired managed lock; NEVER proof for post-land cleanup |
| `release_pending` | Release incomplete; block conflicting work and cleanup |
| `released` | Confirmed managed release; eligible depth-0 owner may reacquire |

Inspect `landing_lock_release_pending`, `approval_release_pending`,
`landing_lock_tampered`, `landing_lock_owner_state: pending_release`; terminal does
NOT prove lock/approval release. On dead supervisor
use owning `*_cancel(job_id)` to drain/reconcile, then recheck; never read private
job files or manually stale-unlock managed locks. Tampering blocks release/cleanup;
a tamper result overrides success (`ok=false`), never grant permission to repair or
release from age/prose. Dispatch phases `reserving`, `spawning`,
`spawned` are distinct: no launch assumption from reservation/spawning. Reconcile
uncertain job_id through public status/cancel before retrying or charging/refunding.

### B2 environment and echo-safe preamble

Full-access child is unsandboxed under minimal_env and `AI_BRIDGE_DEPTH=1`.
`TERM=dumb`; on POSIX USER/LOGNAME derive from OS UID when available, never inherited
untrusted values. Bridge scrubs AI_BRIDGE_* except depth, separately supplies per-job
vars. Only explicitly allowed credential env/SSH_AUTH_SOCK may pass; interactive
auth/proxy handling requires separate native authorization OUTSIDE Auto Mode.
Never delegate AI or recurse.

First preamble line announces managed lock ownership; Host must not acquire/release
it. Echo stripping removes echoed preamble so receipt keys in instructions cannot
masquerade as final evidence. Preserve first-failure log. Proven wrapper defect
gets shared one-shot fix only; no repeated retries, candidate/test/gate changes,
empty/unset HOME or arbitrary custom receipt keys. Self-isolating canonical tools
may isolate child HOME internally. Action arrays are prompt contract, not OS network
enforcement. Missing grants have two distinct failure contracts:

- Bridge pre-dispatch: a declared `required_actions` need absent from
  `authorized_actions` rejects launch synchronously with `job_started=false`,
  `missing_actions` and `missing_authorization`: 0 calls charged, approval unconsumed.
- Already-launched Host: before expensive work, check actual commands for omitted
  needs. MUST NOT perform any ungranted action; stop with a blocked receipt
  (`landing_status: blocked`, `remote_side_effects: none`) and auxiliary
  `missing_authorization` outside the 16 canonical fields: call charged, approval
  consumed.

Shared local-only/LAN boundaries apply to landing and Verify.

### Machine receipt and audit outcomes

Request shared 16-field receipt: 10 required, six optional business fields; final
fenced/unfenced nonempty field:value block <=80 lines/16 KiB. Unknown keys/comments/
diagnostics outside and BEFORE final block; conflicts/enums/kind/outcomes fail.
No trailing receipt-like commentary. Parsed status: `receipt`, `receipt_valid`,
`receipt_missing_fields`, `receipt_invalid_fields`, `receipt_fields_present`,
`receipt_truncated`, `summary_truncated`. Check structured receipt independently of
8,000-character summary. Custom keys (e.g. pre_verify_head) can contaminate/supersede
block. Validity never proves acceptance. Verify tracked_tree_snapshot covers HEAD/
branch/index entries/flags/tracked bytes; unsafe/mutated fails. Inspect
verify_mutation_detected, pre_verify_head/post_verify_head in status, not receipt keys.

Start-log failure with job_id: ALREADY launched, inspect status, never redispatch.
Final audit-log failure: `ok=false`, `receipt_valid=false` even after engine success;
reconcile actual state.

### Depth-0 merged cleanup

HL scratch ownership/baseline gates apply. `host_profile.cache_and_temp_root`:
exactly two namespaces, no flat dumping:

- `<cache_and_temp_root>/shared-cache/<tool>/`: bounded concurrency-safe warm cache;
  ALL HL §1.8 cache separation/size/lifetime rules apply.
- `<cache_and_temp_root>/runs/<topic>/<track-or-job-id>/`: isolated slice/Landing/
  Verify/diag `GOTMPDIR`, `TEMP`/`TMP`, artifacts, `retired/`, `.test.exe`, logs.

`worktree_cleanup` removes ONLY Git worktrees, branches and snapshot refs, NOT
`cache_and_temp_root`. Depth-0 Leader MUST synchronously auto-GC, never defer to user:

1. After EACH successful `worktree_cleanup(merged_only=True)`, immediately delete
   `runs/<topic>/<track>/` and per-slice non-shared cache, even if Host cleaned Git.
2. BEFORE deleting any run/`diag-*` dir, persist required evidence (first-failure
   logs, failing signatures, key summaries) in durable `local/`; validate/update
   surviving handoff/criteria/receipt references: no dangling required pointers.
   Keep compact text/logs, never raw tens-of-MB/multi-GB fixtures. Log diagnosis
   conclusions in handoff before deleting `runs/<topic>/diag-*`. Reclaim
   `runs/<topic>/<job>/` (including approval-blocked moved `retired/` fixtures) only
   after recorded receipts/criteria, confirmed terminal settlement AND:
   managed runs: `landing_lock_state == "released"`, no pending releases;
   explicitly unmanaged detached runs (e.g. Verify, `require_managed_lock=false`):
   no pending activity. Detached runs NEVER clean merged worktrees;
   merged cleanup requires target lock.
3. Human sign-off archival: Handoff Milestone Scratch GC covers all topic runs,
   baseline-owned repo outputs, bounded shared-cache policy, before/after/reclaimed/
   remaining footprint (files & MB); incomplete GC blocks clean closeout.
Track exact ownership in `owned_scratch_roots`.

AI_BRIDGE_DEPTH=1 child leaves merged bridge candidates intact; no recursive tools/
private state. Native/Human depth-0 Host holding target lock may call
`worktree_cleanup(repo_path,worktree_path,branch_name,merged_only=True)`; record once.
Otherwise depth-0 Leader after landed settlement/confirmed release reacquires manual
target lock, verifies idle owner/clean tree/merged ancestry (including staged copy
equivalence/reconciliation), cleans immediately and records result.
Remove only owned snapshot_refs matching snapshot_oids; preserve mismatches.
No merged cleanup without active target lock, or with active/unmerged work or unsettled
state. Unavailable public cleanup preserves merged candidates: never bypass leases,
durable removal intent or manifest finalization with direct Git removal.
Superseded discard also uses public cleanup after carry-over/ownership checks.

## 6. Platform, Tier-R and retro addenda

Windows: verified ignored NTFS directory junctions to local-drive directories only.
Reject volume mounts, UNC targets, directory symlinks, nested complex pnpm layouts,
read-only junctions and uncertain identity. Bridge owns cleanup; preserve DACLs and
OWNER RIGHTS on failure. Shared Windows rules remain conditional.

Tier-R: declare remote-read/credentialed independently in BOTH arrays only when
authorized this turn. Watch `AI_BRIDGE_PAUSE_FILE`, stop at safe boundary.
`*_cancel(job_id,graceful=True,drain_sec=N)` cooperatively drains then SIGTERM→3s→
SIGKILL; default graceful false, drain 30 (0..120). Inspect graceful_cancel and
graceful_drained; pause cannot guarantee remote cleanup. Heartbeat
`AI_BRIDGE_PROGRESS_FILE` is regular file <=4096 bytes, O_NOFOLLOW; JSON stage matches
`^[a-z0-9_:-]{1,40}$`, optional integer progress 0..100. Status exposes stage,
stage_progress and allowlisted command_category; no arguments/paths/secrets.
Shared Tier-R external-failure stop and restore requirements apply.

Retro: use public candidate_inspect for digest drift and ai-bridge-wait for waiting;
reconcile receipts, never private state. Read-only Leader updates only selected
explicitly authorized ignored ledgers after anti-leak/shared locks. Tracked fixes
use slices/review. Separate upstream bridge/tool diagnostics from product defects;
never infer workspace idleness from candidate inspection. On outage freeze prior
origin candidates under kernel recovery, never take over or re-approve elsewhere.
