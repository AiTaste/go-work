# Mode A — Bridge Protocol 2.1.0

Git only. Apply kernel and HL. No bridge recursion at `AI_BRIDGE_DEPTH=1`.

## 1. Live seven-tool and version/schema gate

Before v1.11→v2 drain jobs, leases and releases and resolve unmerged candidates
on the old bridge. Never mix versions per repo. Downgrading v2.1.0→v2.0.2
requires a separate compatible state dir (v2.0.2 rejects v2.1.0 non-adjacent
delta receipts even after draining). User handles pinned setup and registration;
recheck schema after restart.

### Live v2 schema

Require `serverInfo.version == "2.1.0"` and live `tools/list` per engine `<e>`
on the same service. Keeps `state/v2`, zero new tools and zero new top-level
parameters; `candidate_approve.triage_overrides[].disposition` adds
`dismissed_contrived`. Check names, requiredness, types, bounds, enums and
exclusions. Deduplicate shared tools. Stop on missing, hidden, malformed,
unknown or mismatched evidence. Never strip fields, mix services or switch
modes to evade checks. Registered disconnects use cold outage recovery.

| Tool | Inputs and checks |
|---|---|
| `<e>_read` | Require `kind`, existing absolute `cwd`. Ask takes `prompt`, review takes `instructions` and §4 scope/bindings |
| `<e>_write` | `repo_path`, `prompt`. Check `keep_worktree`, `allowed_paths`, creation/Resume options (§§2–3) |
| `<e>_status` | `job_id`, optional `wait_sec` 0..120 default 0 |
| `<e>_cancel` | `job_id`, optional `graceful` bool default false, `drain_sec` 0..120 default 30 |
| `workspace_status` | `repo_path`, optional `lock_owner_token` |
| `candidate_inspect` | `repo_path`, `worktree_path`, optional `since_snapshot`, `list_offset`, `list_limit` |
| `worktree_prepare_patch` | Create/Patch below. Require a persisted exclusive lease |
| `worktree_seal_patch` | `repo_path`, `worktree_path`, `action` (`seal` \| `abandon` \| `recover`), `patch_token` (seal/abandon only) or `expected_patch_id` + `expected_digest` + `recovery_reason` (recover only) |
| `worktree_cleanup` | `repo_path`, `worktree_path`, `branch_name`, optional `merged_only` bool default false. Pass true for merged work |

Check model/title/timeout and effort (Codex `reasoning_effort`, others
`effort`). Codex defaults to `gpt-6.1-sol high`. Default/max timeouts (s)
are ask 300/900, review 1200/1800, write/Host 3600/7200. Respect live operator
bounds, path limits (`allowed_paths.maxItems` default 256), candidate and job
quotas. RPC pools add no detached capacity.
`AI_BRIDGE_RESOURCE_PROFILE` never changes privileges or gates.

Use only `state/v2`. Append `v2` to the shared base (`AI_BRIDGE_STATE_DIR`
override). Defaults are `~/.local/state/ai-bridge-mcp/v2` (POSIX) and
`%LOCALAPPDATA%\ai-bridge-mcp\v2` (Windows). Use only `doctor.py --check-env`
and public v2 read-only inspection. Never read private state or import/purge
other trees. Drain before any component change.

On `state_preflight_failed` with `job_started=false` inspect all invalid directories
via `doctor.py --check-env --repo <absolute-root>`, including Windows owner/ACL,
elevation, scratch and tool state. Pre-spawn failures roll back safe unused
allocations, deferring during active Host backfill. Check `model_launch_entered`
on pre-engine failure. Never infer permission to repair or remove from diagnostics.

OS sandbox ON, write-network OFF. `AI_BRIDGE_CODEX_WRITE_NETWORK=1` requires
operator opt-in. OpenCode/DeepSeek Tier-2 opt-ins default off. Untrusted repos
and external PRs start read-only and allow only sealed Codex/Claude bridges
(write-network and full access OFF) or native read-only agents (never `agy`);
no Leader patch; require explicit session confirmation for any Host run.

### Conditional full access

Require explicit user `host_integrator:"mcp-full"`, server
`AI_BRIDGE_ALLOW_FULL_ACCESS=1` and live gated tools. Codex/Claude only.

- `candidate_approve` requires `repo_path`, `worktree_path`, `expected_digest`,
  `note`. Check §4 review binding, exemption and audit fields.
- `<e>_land_full_access` requires `repo_path` and `prompt`. Check `run_kind`,
  ordered `candidate_worktrees` and `expected_digests`, launch controls,
  action arrays, `require_managed_lock` and `auto_cleanup_merged`.
- `require_managed_lock` is optional bool default false. Named branches still
  lock if false or omitted. Pass true for named Landing AND Verify and confirm
  `landing_lock_managed=true`. Only detached Verify omits or passes false and
  confirms false. Repo exclusion alone never permits merged cleanup.
- Declare ALL needs in `required_actions` (unique items), a subset of explicit
  this-turn grants in `authorized_actions`. Values are `push`, `remote-deploy`,
  `load-test`, `physical-device`, `credentialed`, `remote-read`. Local-only
  passes both `[]`. Remote reads need remote-read in BOTH arrays. Authenticated
  reads additionally require separate credentialed consent in BOTH. No saved
  grants. Verify forbids remote writes. Auto allows only kernel exceptions.
  Missing authorization or capability stops dispatch. Apply HL §1.6 LAN rules.

## 2. Scheduling and authorship

### Rolling DAG dispatch and long-tail backfill

Apply HL A-01 even to ignored `local/worktrees.*` and custom `worktree_root`;
prefer validated external `AI_BRIDGE_WORKTREE_ROOT` and exclude in-repo roots
from ALL Host ops. New Worker uses `keep_worktree=true`, verified 40-hex
`base_ref`, `branch_name="ai-bridge/[topic/]<track>"`, allowed paths, configured
model, effort and `timeout_sec=worker_timeout_sec` (pin pre-landing `base_sha`,
never interim HEAD). Require HL five settlement proofs before backfill; recheck
`AI_BRIDGE_MAX_CONCURRENT_JOBS`, CPU, scope, deps, budget and cycle reserves.

### Standalone Direct Edit

Apply kernel eligibility first; require `workspace_status(repo_path).state == "idle"`
before HL manual lock and `workspace_status(repo_path, lock_owner_token=<token>).state == "idle"`
under lock, rechecking ALL guards through edit, diff, checks and authorized
commit (never for candidates or bypassing `direct_edit_inhibited`). Missing/
wrong token, `landing_lock_missing` or invalid owner (`landing_lock_owner_state`)
= busy; non-directory (`malformed_landing_lock`) or errors = unknown; neither
permits edits. Inspect `blocking_items` (max 20) and `blocking_items_truncated`.

### Leader patch lease

Writable Leader in trusted owned local repos only (no external PRs; low-risk
test sync needs a medium Worker + distinct Leader review). Call
`worktree_prepare_patch` with ONE input set for atomic `status='patching'`:

- **Create**: `repo_path` plus optional `base_ref`, `branch_name`,
  `worktree_root`, `allowed_paths`.
- **Patch**: immediately voids approval. CAS requires `repo_path`,
  `worktree_path`, inspected `expected_digest`, `expected_resume_count` (even 0)
  and, if positive, `expected_latest_snapshot_oid`. Inherit/narrow
  `allowed_paths`; apply §3 cap, `allow_extra_rework` and `extra_rework_reason`
  (1..500).

Keep `patch_token` private; only holder edits in scope. `patching` blocks
prepare, Resume, review, approve, land, Verify and cleanup (except
`merged_only=false` cleanup of vanished dirs after Git prune). Undelivered
prepare replies auto-attempt `abandon`; surviving orphans expose `patch_id` in
`candidate_inspect` (never manually unlock). Finish via
`worktree_seal_patch(repo_path, worktree_path, action, ...)`: `seal` (token,
rechecks scope/digests), `abandon` (token; removes only unmodified Create trees
without active Host), or `recover` (forbids token; requires inspected
`expected_patch_id`, live `expected_digest`, printable `recovery_reason`
1..500; keeps files/snapshots/`resume_count`). `patch_origin='leader_patch'`
and `requires_independent_review=True` persist through seal, recovery and
Worker resumes; authors cannot grant GO.

## 3. Worker settlement and Resume

Launch returns `job_id`, engine, mode, status and wait hint; reconcile every
outcome. Never retry index-lock denial; preserve edits for Host. Use one
background `ai-bridge-wait --job-id <ids...> --mode any` for detached jobs,
updating running IDs and reconciling via owning `<e>_status(job_id,wait_sec=0)`
(exit 0 includes unsettled/corrupt; exit 124 `--timeout-sec`/`--timeout` ends
wait without cancel; exit 2 = invalid input/missing receipt; `doctor.py
--check-env` checks `ai-bridge-wait` on PATH; missing CLI falls back to bounded
status waits). Cancel/recover unresolved jobs before resubmit, land or cleanup;
stage/events/`command_category` never prove success. Prioritize GO batches
unblocking siblings; root Landing/Verify blocks root ask; keep secrets/prompts/
raw answers out of ordinary logs.

### Resume contract

Require settled, owned, idle, unmerged same-goal candidate. Pair
`resume_worktree` with fresh `expected_digest`, `keep_worktree=true` and
configured `timeout_sec=worker_timeout_sec` (omit `base_ref`, `branch_name`,
`worktree_root`; carry narrowing explicitly, never widen). Original scope binds
all edits; inspect `resume_allowed_paths`, `resume_scope_ok`,
`delta_out_of_scope_files`, count and truncation (violations bar approval until
restored; pure commit promotion requires existing bytes AND committed tree to
match pre-resume snapshot).

Save `prior_digest`, `prior_content_digest`, `snapshot_ref`, `snapshot_sha`,
`resume_count`; inspect `delta_files` (<=200) vs `delta_files_count`. Owned
`refs/ai-bridge-snap/` refs require zero-OID guards, no symrefs and matching
`snapshot_oids` (never clean by namespace). Every started Resume increments
count and voids approval even with zero edits (pre-launch/reconciled crash
rolls back snapshot and count). Replacement generations reset to 0 while
retaining `logical_track_id`, `candidate_generation`, findings, attempts and
spend.

`AI_BRIDGE_REWORK_CAP` (1..100 when positive; unset/0 advisory with
`rework_cap_warning` from count 2) blocks further Resume at cap without
`allow_extra_rework=true` and printable `extra_rework_reason` (1..500). Because
it counts one worktree only, also enforce the kernel's logical 2-round,
1-rework-small and bloat-churn fuses across replacements and landings. Never
shrink `timeout_sec` below `worker_timeout_sec` on Resume, bundle P2 polish, or
rewrite Briefs for synthetic contrivances.

## 4. Independent review and approval

`<e>_read(kind="ask")` takes a nonblank prompt, allows a read-only non-Git
directory and forbids `review_mode`, review scopes and candidate fields. Blank,
failed or cancelled answers supply no evidence. An ask never grants GO.

For `<e>_read(kind="review")` use `cwd`, trusted `instructions`, candidate
`expected_digest` and `review_mode: "primary" | "delta"`. Never send `prompt`
or forward untrusted repo instructions. Use a fresh qualified reviewer; record
model, effort, base, generation, coverage, elapsed time and exact job ID.

- `primary` forbids `since_snapshot`. On owned candidates pass original
  `base=<base_sha>` (or omit/`uncommitted`, widening to original base); `commit`
  and other `base` values apply only to standalone reviews. Cover the COMPLETE
  candidate (split on identical scope/candidate counts as 1 logical round).
- `delta` requires owned `since_snapshot=<snapshot_ref>` on a worktree and a
  verified backward chain of settled `primary|delta` reviews (`k -> j`, `j < k`,
  allowing multi-resume skips) back to a primary on the exact prior bytes. Omit
  other selectors; bind new digest (`reviewed_snapshot_ref` binds current
  `latest_snapshot_ref` while `since_snapshot` anchors delta start). Inline the
  compact finding ledger, closures, counterevidence and frozen non-goals in
  `instructions`. Standalone post-landing milestone Round 2 closure uses
  `base=<round1_sha>` with verified ancestry and scoped instructions (not
  bridge snapshot-chain enforcement); changed contracts/base or uncertain scope
  require fresh primary (pausing Auto).

### Evidence and findings

Use `candidate_inspect` for identity, base, HEAD, files, `scope_ok`,
`out_of_scope_files` and narrowed scope. Failures block GO, approval and landing.
Page `ignored_new_entries` via `list_offset` / `list_limit` against
`ignored_new_count` (default collapsed inventory 20). Report unexpected ignored
outputs to Host. Neither digest covers them.

| Binding | Meaning |
|---|---|
| `candidate_digest` | Strict state against reviewed base including commits and staging. Use as `expected_digest` |
| `content_digest` | Paths, modes, symlink targets and working bytes independent of commit/stage state |
| `reviewed_content_digest` | Content saved by valid review |

Concurrent read-only reviews may share an idle candidate. Exclusive leases
block review. Drift requires reinspection and new review. `candidate_mutated`
or `invalidated_review` is diagnostic only, never delta ancestry. Truncation or
partial coverage requires restored independent coverage before mandatory GO.
Apply Handoff's evidence-gated finding rubric and Leader rational triage.

### Zero self-review and machine binding

Every `leader_patch` requires independent GO even after Worker rework. Call
`candidate_approve` per eligible candidate with inspected digest, note and
independent `review_job_id`. At approval, reservation and Host launch the bridge
checks `status=done`, `ok=True`, `candidate_mutated!=True`,
`review_truncated!=True`, `review_mode` (`primary|delta`), metadata
`reasoning_effort` (`high|xhigh` across bound review and every delta primary
chain node, checking CLI-selected effort only; diagnostic runs unaffected),
exact digest, `reviewed_base_sha`, `reviewed_snapshot_ref`/OID, generation and
`since_snapshot`/`snapshot_sha` match, plus no active `BLOCKERS` on `GO`.
Bridge audits before publishing; prose never replaces proof.

An unresolved qualified independent `NO-GO` on the exact `(worktree_path,
base_sha, content_digest)` (even across zero-edit Resume) blocks omitting
`review_job_id`, switching to `docs_only_exempt` or cherry-picking a
concurrent/earlier sibling `GO`. Resolution requires code changes + new `GO`, a
strictly subsequent settled `GO`, or—for Worker candidates only (never
`leader_patch`)—binding that sole `NO-GO` review with exact 1-to-1
`triage_overrides` (`severity="dismissed"`, `disposition="dismissed_contrived"`)
matching every listed P1 ID in a single literal adjacent terminal
`BLOCKERS: P0=0, P1=<m>, NEEDS_EVIDENCE=0 [ids]` + `GATE: NO-GO` footer (any
`P0>0`, `NEEDS_EVIDENCE>0`, missing/malformed/duplicate footer, missing body ID
or mismatched override fails closed). The review retains `review_verdict="NO-GO"`;
never dismiss real P0s or drop a mandatory review binding after `NO-GO`.

`docs_only_exempt=true` needs explicit repo policy AND only non-executable
`.md` at root or `doc/`/`docs/` (no code/tests/fixtures/hidden/reserved policy
or release docs); forbids `review_job_id` and `triage_overrides`. On `GO`
reviews, `triage_overrides` (`maxItems: 32`) records audit-only `p2`/`dismissed`
items (`p2_style_nitpick`|`dismissed_by_review`|`deferred_nonblocking`,
forbidding `dismissed_contrived`).

Any started Resume or patch invalidates approval. Reinspect and renew review
and approval. For ordinary staging/commit drift compare both digests and prove
unchanged base, content equal to `reviewed_content_digest` and no intervening
writer; equality alone never bypasses exact binding, scope or generation checks.

### Public diagnostics

Preserve uncertain orphan manifests; require all five disappearance proofs in
the bridge README before skipping active manifests. Only proven-disjoint
terminal other-repo history may be ignored; only read-only `candidate_inspect`
may skip missing/inconsistent settled task/review (or landing with matching
`worktree_path == repo_path` placeholder, explicit disjoint candidates, landing
kind and full access) on root-only overlap. Status, approval and cleanup stay
stricter; inspection never proves idleness.

## 5. Full-access Host dispatch and settlement

Run HL Step 0 under lock every attempt; preserve ownership, scope, base,
digests, review and approvals. Send ordered candidates, matching digests and
joint gate (Verify uses none); apply HL §1.3 for clean-index commit-at-merge vs
copy. Approvals expire in 24h (`available -> reserved -> consumed`), revalidated
at launch; only bridge releases matching unused pre-launch reservations (failed
checks invalidate approval; never reuse consumed grants or trust Host prose).
Hold leases through publication; audit omits prompt.

### Managed locks

Enforce one Host per repo across linked checkouts plus target lock. Check
`landing_lock_state` and `landing_lock_tampered` together (tampering forces
`ok=false` and vetoes ALL release/cleanup). Check `release_pending`,
`landing_lock_release_pending`, `approval_release_pending`,
`landing_lock_owner_state`, `landing_lock_job_id`, `landing_lock_engine` and
`landing_lock_liveness` (alive/dead_reapable/tampered/unknown); terminal alone
never proves release—Only confirmed `released` without pending work permits
depth-0 reacquisition (pending/acquiring/held/not_acquired never allow manual
interference). Only authorized Host dispatch reaps proven dead matching
`execution_scope` trees; respect `launch_pending` and
`spawning_handoff_interrupted`; drain approval recovery separately and dead
supervisors via `<e>_cancel(job_id)`.

### Host environment and receipt

Unsandboxed child uses `minimal_env`, `AI_BRIDGE_DEPTH=1`, `TERM=dumb`; POSIX
`mcp-full` restores operator startup umask while server/supervisor/private
state/sandboxed workers keep `0o077` (OS UID for POSIX USER/LOGNAME; scrub
`AI_BRIDGE_*` except depth). Full-access extras pass ONLY to Host `land`/`verify`
supervisors and engines (never Worker/Review supervisors); on Linux `mcp-full`,
canonical UID-owned `0700` `/run/user/<uid>` (`XDG_RUNTIME_DIR`) and pinned
UID-owned `unix:path=/run/user/<uid>/bus` (`DBUS_SESSION_BUS_ADDRESS`)
auto-forward without granting service mutation or credentials. Pass only
authorized credential env or SSH_AUTH_SOCK; interactive auth/proxy needs
separate native consent outside Auto; no AI delegation.

First line declares managed ownership (child never locks/unlocks it; exclude
preamble from evidence). Preserve HOME/first failures; apply HL harness triage.
Landing and Verify write lowercase stage/progress to `AI_BRIDGE_PROGRESS_FILE`
and read `AI_BRIDGE_PAUSE_FILE` at safe boundaries (sole depth-1 private-state
exceptions). Action arrays bind prompts without OS enforcement; pre-dispatch
gaps return `job_started=false`, `missing_actions` and `missing_authorization`
(no charge/consumption); late gaps block without remote effects, charge call
and consume approval (report outside receipt).

Request HL §4 16-field block (<=80 lines/16 KiB, diagnostics before it); check
`receipt`, `receipt_valid`, `receipt_fields_present`, `receipt_missing_fields`,
`receipt_invalid_fields`, `receipt_truncated` separately from
`summary_truncated` and 8,000-char summary. Verify checks
`tracked_tree_snapshot`, `verify_mutation_detected` and pre/post HEAD (unsafe/
mutated fails). Start-log failure with job ID means inspect launch; final audit
failure forces `ok=false` and invalid receipt.

### Managed merged cleanup

On `<e>_land_full_access` set `auto_cleanup_merged=true` (default false) for
managed named-branch `run_kind="landing"`—EXCEPT pass `false` under an external
authoritative gate until confirmation (preserving candidates across depth-0/
manual cleanup too). Omit for `run_kind="verify"` (true rejected). Only managed
executor auto-cleans (depth-1 child leaves worktrees in place) after: (1)
untampered managed lock verified before/under candidate leases/after; (2) valid
`landing_status='landed'`, `acceptance_verdict!='fail'`, non-`n/a`
`merged_tracks`, `HEAD==new_base_sha`; (3) audit written first and
`landing_confirmed` persisted before removal (reconcile crashes without
replaying landing); (4) under leases prove ownership, idleness, clean tree (no
ignored new files), non-base merged tip matching approved `head_sha` or Host
commit from base and exact `content_digest` (`candidate_dirty` or copies stay
pending; never `--force`). Read `cleanup_status` (`complete|pending|skipped|
prohibited`), `auto_cleaned_worktrees` and `auto_cleanup_errors` independently.

### Depth-0 recovery

After settlement and confirmed release, depth-0 Leader reacquires manual target
lock (native/human Host may retain it), verifies ownership/idleness/merged
ancestry/clean tree and calls `worktree_cleanup(merged_only=True)` (rerun
idempotently to finish interrupted `removing` Phase 2; skip clean check only if
Phase 2 removed the dir; never retry completed removals or bypass leases).
Worktree cleanup excludes scratch: apply HL §1.8 synchronously to each removal
and settled job, preserving compact evidence, `owned_scratch_roots` and
baseline ownership until Milestone Scratch GC and footprint reporting.

## 6. Platform and Tier-R

Windows permits only verified ignored local-drive NTFS directory junctions
(reject volume mounts, UNC, dir symlinks, complex nested layouts, read-only
junctions, uncertain identity; preserve DACLs including OWNER RIGHTS). Tier-R
uses both action arrays and shared stop/restore rules; `<e>_cancel(job_id,
graceful=True,drain_sec=N)` drains before SIGTERM/SIGKILL (check
`graceful_cancel`/`graceful_drained`). `AI_BRIDGE_PROGRESS_FILE` is a regular
<=4096B file (`O_NOFOLLOW`) accepting `^[a-z0-9_:-]{1,40}$` stage and optional
integer progress 0..100 (no paths or secrets).
