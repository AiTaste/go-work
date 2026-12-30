# Mode A — Bridge Protocol 2.1.3

Git only. Apply kernel and HL. No bridge recursion at `AI_BRIDGE_DEPTH=1`.

## 1. Live seven-tool and version/schema gate

Drain v1.11 jobs, leases, releases and unmerged candidates before v2. Never mix
versions per repo. No `state/v2` changes vs v2.1.2. As in v2.1.2, settle pending
bracketless-GO approvals before rollback to v2.1.0/v2.1.1. v2.1.x→v2.0.2 needs
a separate compatible state dir. User handles pinned setup/registration.
Recheck schema after restart.

### Live v2 schema

Require `serverInfo.version == "2.1.3"` and live `tools/list` per `<e>` on one
service. No new tools/top-level params or persisted receipt changes. Check
`dismissed_contrived` in `triage_overrides[].disposition`, names, requiredness,
types, bounds, enums and exclusions. Deduplicate shared tools. Stop on missing,
hidden, malformed, unknown or mismatched evidence. Never strip fields, mix
services or switch modes. Disconnects use cold outage recovery.

| Tool | Inputs and checks |
|---|---|
| `<e>_read` | Require `kind`, existing absolute `cwd`. Ask takes `prompt`, review takes `instructions` and §4 scope/bindings |
| `<e>_write` | `repo_path`, `prompt`. Check `keep_worktree`, `allowed_paths`, creation/Resume options (§§2–3) |
| `<e>_status` | `job_id`, optional `wait_sec` 0..120 default 0 |
| `<e>_cancel` | `job_id`, optional `graceful` bool default false, `drain_sec` 0..120 default 30 |
| `workspace_status` | `repo_path`, optional `lock_owner_token` |
| `candidate_inspect` | `repo_path`, `worktree_path`, optional `since_snapshot`, `list_offset`, `list_limit` |
| `worktree_prepare_patch` | Create/Patch below; require persisted exclusive lease |
| `worktree_seal_patch` | `repo_path`, `worktree_path`, `action` (`seal` \| `abandon` \| `recover`), `patch_token` (seal/abandon only) or `expected_patch_id` + `expected_digest` + `recovery_reason` (recover only) |
| `worktree_cleanup` | `repo_path`, `worktree_path`, `branch_name`, optional `merged_only` bool default false. Pass true for merged work |

Check model/title/timeout and effort (Codex `reasoning_effort`, others
`effort`). Codex defaults to `gpt-6.1-sol high`. Default/max seconds for ask
300/900, review 1200/1800, write/Host 3600/7200. Respect live bounds, path
limits (`allowed_paths.maxItems` defaults to 256), candidate/job quotas. RPC
pools add no detached capacity. `AI_BRIDGE_RESOURCE_PROFILE` never changes gates
or privileges.

Use `state/v2` only (`AI_BRIDGE_STATE_DIR` + `v2`, defaults
`~/.local/state/ai-bridge-mcp/v2` or `%LOCALAPPDATA%\ai-bridge-mcp\v2`).
Inspect via public read-only tools only. Never read private state or import/
purge other trees. Drain before changes.

On `state_preflight_failed` (`job_started=false`), use
`doctor.py --check-env --repo <abs-root>` (invalid dirs, Windows owner/ACL,
elevation, scratch, tool state, `bridge_path` and Linux `sandbox` advisories).
Pre-spawn failures roll back unused allocations (defer during active Host
backfill). Check `model_launch_entered` on pre-engine failure. Diagnostics
never authorize repair/deletion.

OS sandbox ON, write-network OFF. `AI_BRIDGE_CODEX_WRITE_NETWORK=1` and
OpenCode/DeepSeek Tier-2 need operator opt-in. Untrusted repos/PRs start
read-only: sealed Codex/Claude bridges (write-network/full access OFF) or native
read-only agents (never `agy`); no Leader patch; any Host run needs session OK.

### Conditional full access

Require explicit user `host_integrator:"mcp-full"`, `AI_BRIDGE_ALLOW_FULL_ACCESS=1`
and live gated tools (Codex/Claude only).

- `candidate_approve`: `repo_path`, `worktree_path`, `expected_digest`, `note` +
  §4 review binding, exemption and audit fields.
- `<e>_land_full_access`: `repo_path`, `prompt`, `run_kind`, ordered
  `candidate_worktrees`/`expected_digests`, launch controls, action arrays,
  `require_managed_lock`, `auto_cleanup_merged`.
- `require_managed_lock` (optional bool default false; named branches still lock
  if false/omitted): Pass true for named Landing AND Verify and confirm
  `landing_lock_managed=true`; only detached Verify omits/passes false and
  confirms false. Repo exclusion alone never permits merged cleanup.
- Declare ALL needs in unique `required_actions` ⊆ explicit this-turn
  `authorized_actions` (`push`, `remote-deploy`, `load-test`, `physical-device`,
  `credentialed`, `remote-read`). For reads, include `remote-read` for remote
  targets and `credentialed` for any credential/token access (incl. `127.0.0.1`
  loopback IPC reading local token files) in BOTH lists, using `[]` in both for
  uncredentialed local observation. No saved grants; Verify forbids remote
  writes; Auto allows only kernel exceptions. Missing grants/capability stop
  dispatch; apply HL §1.6 LAN rules.

## 2. Scheduling and authorship

### Rolling DAG dispatch and long-tail backfill

Apply HL A-01 to ignored `local/worktrees.*` and custom `worktree_root`. Prefer
external `AI_BRIDGE_WORKTREE_ROOT`. Exclude in-repo roots from ALL Host ops.
New Worker needs `keep_worktree=true`, 40-hex `base_ref` (pre-landing `base_sha`,
never interim HEAD), `branch_name="ai-bridge/[topic/]<track>"`, allowed paths,
configured model, effort and `timeout_sec=worker_timeout_sec`. Backfill needs
HL five settlement proofs. Recheck `AI_BRIDGE_MAX_CONCURRENT_JOBS`, CPU, scope,
deps, budget and cycle reserves.

### Standalone Direct Edit

Require kernel eligibility and `workspace_status(repo_path).state == "idle"`
before HL manual lock, `workspace_status(repo_path, lock_owner_token=<token>).state == "idle"`
under lock. Recheck ALL guards through edit, diff, tests and authorized commit.
Never edit candidates or bypass `direct_edit_inhibited`. Missing/wrong token,
`landing_lock_missing` or invalid `landing_lock_owner_state` = busy.
`malformed_landing_lock` or errors = unknown. Both block edits. Inspect
`blocking_items` (max 20) and `blocking_items_truncated`.

### Leader patch lease

Writable Leader in trusted owned local repos only (no external PRs; low-risk
test sync needs medium Worker + distinct Leader review). Call
`worktree_prepare_patch` with ONE input set for atomic `status='patching'`:

- **Create**: `repo_path` + optional `base_ref`, `branch_name`, `worktree_root`,
  `allowed_paths`.
- **Patch**: voids approval immediately. CAS needs `repo_path`, `worktree_path`,
  inspected `expected_digest`, `expected_resume_count` (even 0) and, if >0,
  `expected_latest_snapshot_oid`. Inherit/narrow `allowed_paths`; apply §3 cap,
  `allow_extra_rework` and `extra_rework_reason` (1..500).

Keep `patch_token` private; only holder edits in scope. `patching` blocks
prepare, Resume, review, approve, land, Verify and cleanup (except
`merged_only=false` cleanup of vanished dirs after Git prune). Undelivered
prepare replies auto-attempt `abandon`; surviving orphans expose `patch_id` in
`candidate_inspect` (never manually unlock). Finish via
`worktree_seal_patch(repo_path, worktree_path, action, ...)`: `seal` (token,
rechecks scope/digests), `abandon` (token; removes only unmodified Create trees
without active Host) or `recover` (no token; needs inspected `expected_patch_id`,
live `expected_digest`, printable `recovery_reason` 1..500; keeps files,
snapshots and `resume_count`). `patch_origin='leader_patch'` and
`requires_independent_review=True` persist through seal, recovery and Worker
resumes; authors cannot grant GO.

## 3. Worker settlement and Resume

Launch returns `job_id`, engine, mode, status and `wait_hint` (scales with
`task`/`land`/`verify` timeout). Never retry index-lock denial. Keep edits for Host.
Run one background `ai-bridge-wait --job-id <ids...> --mode any`, updating IDs.
Reconcile ALL outcomes via `<e>_status(job_id,wait_sec=0)`. Exit 0 includes
unsettled/corrupt, 124 (`--timeout-sec`/`--timeout`) ends wait only, 2 means
invalid input/missing receipt. `doctor.py --check-env` checks wait CLI on PATH.
If absent use bounded status waits. Cancel/recover unresolved jobs before
resubmit/land/cleanup. Stages/events/`command_category` never prove success.
Prioritize GO batches unblocking siblings. Root Landing/Verify blocks root ask.
Keep secrets/prompts/raw answers out of ordinary logs.

### Resume contract

Require settled, owned, idle, unmerged same-goal candidate. Pair
`resume_worktree` with fresh `expected_digest`, `keep_worktree=true` and
`timeout_sec=worker_timeout_sec` (omit `base_ref`, `branch_name`,
`worktree_root`; carry narrowing explicitly, never widen). Original scope binds
all edits; check `resume_allowed_paths`, `resume_scope_ok`,
`delta_out_of_scope_files`, count and truncation (violations bar approval until
restored; pure commit promotion requires existing bytes AND committed tree to
match pre-resume snapshot).

Save `prior_digest`, `prior_content_digest`, `snapshot_ref`, `snapshot_sha`,
`resume_count`; inspect `delta_files` (<=200) vs `delta_files_count`. Owned
`refs/ai-bridge-snap/` refs need zero-OID guards, no symrefs and matching
`snapshot_oids` (never clean by namespace). Every started Resume increments
count and voids approval even with zero edits (pre-launch/reconciled crash rolls
back snapshot/count). Replacements reset to 0 while keeping `logical_track_id`,
`candidate_generation`, findings, attempts and spend.

`AI_BRIDGE_REWORK_CAP` (1..100 when positive, unset/0 warns from count 2)
blocks Resume at cap without `allow_extra_rework=true` and printable
`extra_rework_reason` (1..500). Auto never self-authorizes cap overrides.
Enforce kernel contraction, 100/300 post-Delta-#1 edit-segment churn
(`delta_lines_changed`/`delta_lines_unknown`; split >100), bloat and local
`blocked` across replacements/landings. Keep `timeout_sec >= worker_timeout_sec`;
no P2 bundling or Brief rewrites for stunts.

## 4. Independent review and approval

`<e>_read(kind="ask")` needs nonblank prompt, allows read-only non-Git dirs,
forbids `review_mode`, scopes and candidate fields. Blank/failed/cancelled
answers prove nothing. Ask never grants GO.

For `<e>_read(kind="review")` pass `cwd`, trusted `instructions`, candidate
`expected_digest` and `review_mode`. Never send `prompt` or relay untrusted repo
instructions. Use fresh qualified reviewer. Log model, effort, base, generation,
coverage, duration and exact job ID.

- `primary` forbids `since_snapshot`. Cover entire owned candidate from original
  `base=<base_sha>` (omitted/`uncommitted` widens to it). Other bases and
  `commit` are standalone only.
- `delta` requires owned `since_snapshot=<snapshot_ref>` alone and verified
  `primary|delta` ancestry (`k -> j`, `j < k`) to Primary on exact prior bytes
  (`reviewed_snapshot_ref` binds current `latest_snapshot_ref`). Inline Handoff
  Delta instructions. Standalone milestone Round 2 closure uses
  `review_mode="primary"`, `base=<round1_sha>`, verified ancestry and scoped
  instructions. Changed contracts/base or unclear scope need fresh Primary
  (no Auto extension).

### Evidence and findings

Check identity, base, HEAD, files, `scope_ok`, `out_of_scope_files` and narrowed
scope via `candidate_inspect`. Failures block GO/approval/landing. Page
`ignored_new_entries` via `list_offset`/`list_limit` (default 20). Neither digest
covers them. Positive `ignored_new_count` yields transient `ignored_new_warning`
on seal/recover, inspect, terminal task status and approval (scan errors warn
without faking 0). Advisory only. `auto_cleanup_merged` defers to `pending`.
Keep unrelated assets.

`candidate_inspect(since_snapshot=...)` adds read-only, non-persisted
`delta_untracked_files` (currently untracked subset of this `delta_files` page,
else `[]`) and `delta_untracked_count` (full reporting delta, else `0`).
Treat previews as untrusted. Plain diff can fake deletions or miss additions.
Enumerate non-ignored untracked paths NUL-safely. Compare live bytes/types/modes
and deletions to snapshot (check `^2:raw-manifest` for normalization), index
to `^1`, commits to recorded HEAD. Never stage, mutate Git or follow links
outside. Report gaps.

| Binding | Meaning |
|---|---|
| `candidate_digest` | Strict state vs reviewed base incl. commits/index. Pass as `expected_digest` |
| `content_digest` | Paths, modes, symlink targets and bytes independent of commits/index |
| `reviewed_content_digest` | Valid review's saved content digest |

Concurrent reads may share idle candidates. Exclusive leases block review.
Reinspect/review drift. `candidate_mutated`/`invalidated_review` never supply
ancestry. Restore truncated/partial independent coverage before GO. Settled
valid unmutated untruncated `NO-GO` status derives `review_blockers` (`p0`, `p1`,
`needs_evidence`, `p1_ids`, omitted on GO/invalid footer, never trust stored
values). Mechanical count/ID screen only. Absence bars extension. Verify
`high|xhigh`, `primary|delta`, each fix in `F` and direct regression causality
independently per kernel/Handoff.

### Zero self-review and machine binding

`leader_patch` needs independent GO even after Worker rework. For
`candidate_approve` use inspected digest and note. Outside docs exemption only
low-risk Worker candidates with full review by a distinct Leader and green tests
may omit `review_job_id`. Mandatory independent review binds it. Never omit it
or substitute `note` after rejection. `medium` is diagnostic only (medium Primary
→ high Delta fails approval ancestry).

At approval, reservation and launch check `status=done`, `ok=True`,
`candidate_mutated!=True`, `review_truncated!=True`, `review_mode` (`primary|delta`),
`reasoning_effort` (`high|xhigh` on bound review and each Primary-chain node,
CLI-selected only), exact digest, `reviewed_base_sha`, `reviewed_snapshot_ref`/OID,
generation, `since_snapshot`/`snapshot_sha` and `BLOCKERS:` syntax (`GO` omits
`BLOCKERS:` or uses `BLOCKERS: P0=0, P1=0, NEEDS_EVIDENCE=0` with optional `[]`;
`NO-GO` needs one literal adjacent `BLOCKERS: P0=<n>, P1=<m>, NEEDS_EVIDENCE=<k>`
with optional `[]` if `P1=0` and all `m` IDs in `[...]` if `P1>0`; count-shaped
list/malformed/contradictory lines fail closed). Audit writes before publish;
prose never replaces proof.

An unresolved qualified `NO-GO` on exact `(worktree_path, base_sha,
content_digest)` (even across zero-edit Resume) blocks omitting `review_job_id`,
`docs_only_exempt` or cherry-picking a concurrent/earlier sibling `GO`. Resolve
via code changes + new `GO`, strictly subsequent settled `GO`, or—Worker only
(never `leader_patch`)—binding that sole `NO-GO` with exact 1-to-1
`triage_overrides` (`severity="dismissed"`, `disposition="dismissed_contrived"`)
matching all P1 IDs in the literal adjacent terminal `BLOCKERS: P0=0, P1=<m>,
NEEDS_EVIDENCE=0 [ids]` + `GATE: NO-GO` footer (any `P0>0`, `NEEDS_EVIDENCE>0`,
invalid/duplicate footer, missing body ID or mismatch fails closed). Receipt
keeps `review_verdict="NO-GO"`; never dismiss real P0s or drop bindings.

`docs_only_exempt=true` needs explicit repo policy + only non-executable `.md`
at root/`doc/`/`docs/` (no code/tests/fixtures/hidden/reserved/policy/release
docs) and forbids `review_job_id`/`triage_overrides`. On `GO`, `triage_overrides`
(`maxItems: 32`) logs audit-only `p2`/`dismissed` (`p2_style_nitpick`|
`dismissed_by_review`|`deferred_nonblocking`, never `dismissed_contrived`).

Any started Resume/patch voids approval; reinspect and renew review/approval.
For staging/commit drift compare both digests and prove unchanged base, content
== `reviewed_content_digest` and no intervening writer (equality alone never
bypasses exact binding, scope or generation checks).

### Public diagnostics

Keep uncertain orphan manifests; require all five bridge-README disappearance
proofs before skipping active manifests. Ignore only proven-disjoint terminal
other-repo history; only read-only `candidate_inspect` may skip missing or
inconsistent settled task/review (or landing with `worktree_path == repo_path`
placeholder, disjoint candidates, landing kind and full access) on root-only
overlap. Status, approval and cleanup stay stricter; inspection never proves
idleness.

## 5. Full-access Host dispatch and settlement

Run HL Step 0 under lock every attempt; keep ownership, scope, base, digests,
review and approvals. Pass ordered candidates, matching digests and joint gate
(Verify = none); apply HL §1.3 clean-index commit-at-merge vs copy. Approvals
expire in 24h (`available -> reserved -> consumed`), revalidated at launch; only
bridge releases unused pre-launch reservations (failed checks invalidate; never
reuse consumed grants or trust Host prose). Hold leases through publish; audit
omits prompt.

### Managed locks

One Host per repo across linked checkouts + target lock. Check
`landing_lock_state` and `landing_lock_tampered` together (tampering forces
`ok=false` and vetoes ALL release/cleanup). Check `release_pending`,
`landing_lock_release_pending`, `approval_release_pending`,
`landing_lock_owner_state`, `landing_lock_job_id`, `landing_lock_engine` and
`landing_lock_liveness` (alive/dead_reapable/tampered/unknown); terminal alone
never proves release—Only confirmed `released` without pending work permits
depth-0 reacquisition (pending/acquiring/held/not_acquired forbid manual edits).
Only authorized Host dispatch reaps proven dead matching `execution_scope`
trees; respect `launch_pending` and `spawning_handoff_interrupted`; drain
approval recovery separately and dead supervisors via `<e>_cancel(job_id)`.

### Host environment and receipt

Unsandboxed child uses `minimal_env`, `AI_BRIDGE_DEPTH=1`, `TERM=dumb`; POSIX
`mcp-full` restores startup umask while server/supervisor/private state/
sandboxed workers keep `0o077` (OS UID for USER/LOGNAME; scrub `AI_BRIDGE_*`
except depth). Full-access extras pass ONLY to Host `land`/`verify` supervisors
and engines (never Worker/Review); on Linux `mcp-full`, canonical UID-owned
`0700` `/run/user/<uid>` (`XDG_RUNTIME_DIR`) and pinned UID-owned
`unix:path=/run/user/<uid>/bus` (`DBUS_SESSION_BUS_ADDRESS`) auto-forward
without granting service mutation/credentials. Pass only authorized credential
env or SSH_AUTH_SOCK; interactive auth/proxy needs separate native consent
outside Auto; no AI delegation.

First line declares managed ownership (child never locks/unlocks; exclude from
evidence). Keep HOME/first failures; apply HL harness triage. Landing/Verify
write lowercase stage/progress to `AI_BRIDGE_PROGRESS_FILE` and read
`AI_BRIDGE_PAUSE_FILE` at safe boundaries (sole depth-1 private-state
exceptions). Action arrays bind prompts without OS enforcement; pre-dispatch
gaps return `job_started=false`, `missing_actions`, `missing_authorization` (no
charge/consumption); late gaps block with no remote effects, charge call and
consume approval (report outside receipt).

Request HL §4 16-field block (<=80 lines/16 KiB, diagnostics before it); check
`receipt`, `receipt_valid`, `receipt_fields_present`, `receipt_missing_fields`,
`receipt_invalid_fields`, `receipt_truncated` separately from
`summary_truncated` and 8,000-char summary. Verify checks
`tracked_tree_snapshot`, `verify_mutation_detected`, pre/post HEAD (unsafe or
mutated fails). Start-log failure with job ID means inspect launch; final audit
failure forces `ok=false` and invalid receipt.

### Managed merged cleanup

Set `auto_cleanup_merged=true` (default false) on managed named-branch
`run_kind="landing"`—EXCEPT `false` under an external authoritative gate until
confirmation (preserving candidates across depth-0/manual cleanup too). Omit on
`run_kind="verify"` (true rejected). Only managed executor auto-cleans (depth-1
child leaves worktrees) after: (1) untampered managed lock verified before/under
leases/after; (2) valid `landing_status='landed'`, `acceptance_verdict!='fail'`,
non-`n/a` `merged_tracks`, `HEAD==new_base_sha`; (3) audit written first and
`landing_confirmed` persisted before removal (reconcile crashes without replay);
(4) under leases prove ownership, idleness, clean tree (no ignored new files),
non-base merged tip matching approved `head_sha` or Host commit from base and
exact `content_digest` (`candidate_dirty`/copies stay pending; never `--force`).
Read `cleanup_status` (`complete|pending|skipped|prohibited`),
`auto_cleaned_worktrees` and `auto_cleanup_errors` independently.

### Depth-0 recovery

After settlement and confirmed release, depth-0 Leader reacquires manual target
lock (native/human Host may retain it), verifies ownership/idleness/merged
ancestry/clean tree and calls `worktree_cleanup(merged_only=True)` (rerun
idempotently to finish interrupted `removing` Phase 2; skip clean check only if
Phase 2 removed the dir; never retry completed removals or bypass leases).
Worktree cleanup excludes scratch: apply HL §1.8 synchronously to each removal
and settled job, keeping compact evidence, `owned_scratch_roots` and baseline
ownership until Milestone Scratch GC and footprint reporting.

## 6. Platform and Tier-R

Windows permits only verified ignored local-drive NTFS directory junctions
(reject mounts, UNC, dir symlinks, nested layouts, read-only junctions,
uncertain identity; preserve DACLs incl. OWNER RIGHTS). Tier-R uses both action
arrays and shared stop/restore rules; `<e>_cancel(job_id, graceful=True,
drain_sec=N)` drains before SIGTERM/SIGKILL (`graceful_cancel`/
`graceful_drained`). `AI_BRIDGE_PROGRESS_FILE` is a regular <=4096B file
(`O_NOFOLLOW`) accepting `^[a-z0-9_:-]{1,40}$` stage + optional int 0..100 (no
paths/secrets).
