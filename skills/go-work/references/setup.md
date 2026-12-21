# Setup, Config & Runtime Fallback

Read this reference on first run (no `~/.config/go-work/config.json`), when Mode A MCP tools are missing or outdated, or when a Worker/reviewer/bridge hits a runtime outage.

## 1. Config Schema (`~/.config/go-work/config.json`)

Persist per-machine defaults once; optional per-project overrides live in VCS-ignored `local/go-work.json`. Repo files may tighten rules but never relax user-level security invariants (SKILL.md).

```json
{
  "mode": "auto",
  "small_task_policy": "ask",
  "leader_model": "gemini-4-neon-high",
  "worker_model": "gpt-6.1-sol",
  "worker_reasoning": "high",
  "worker_timeout_sec": 3600,
  "default_call_cap": 15,
  "mcp_bridge": "none",
  "svn_isolation": "auto",
  "host_integrator": "auto"
}
```

**Setup and cold start** — Prefer an operator-configured, validated external `AI_BRIDGE_WORKTREE_ROOT` for rolling work. Moving all siblings outside the repo avoids auditing every Host command for nested `local/worktrees.*` exclusions. Still isolate mutable outputs, resources and caches, protect `local/` and lock shared handoffs per §3.

Optional machine-local `host_profile` in VCS-ignored `local/go-work.json` may record `git_version`, `canonical_test_cmd`, `offline_test_flags`, non-secret `env_var_names`, `python_bin`, `git_bin`, `tool_paths` and `sandbox_unavailable` (e.g. `["playwright", "swiftpm-cache"]`). Alongside `python_bin`, use `cache_and_temp_root` for a writable scratch directory and `readonly_dep_dirs` and `python_envs` for lists of read-only paths.
Optional shard settings reference trusted canonical suite IDs defined in `AGENTS.md`. Never interpret profile entries as shell commands.

| Field in `host_profile` | Meaning |
|---|---|
| `verify_max_parallel` | Positive integer lowering the repo's parallel shard limit |
| `verify_shards` | List of proven-isolated Stage 2 groups, each a list of suite IDs, e.g. `[["unit", "static"], ["pg"]]` |
| `verify_serial_suites` | List of Stage 3 serial suite IDs, e.g. `["gpu", "gui", "simulator"]` |

Apply [host-local.md](./host-local.md) §2 for coverage, isolation and CPU checks. Step 3 briefs and Step 4.5 dispatches read the profile directly, including retries. It is advisory only and NEVER relaxes user-level security invariants or grants credentials. It never mutates `minimal_env`.

For heavy native builds (SwiftPM/Xcode, dotnet/WPF, real PTY or multi-Python hosts), `local/go-work.json` may tighten `host_integrator` one way only from `"mcp-full"` to `"auto"` or `"subagent"`. Never override the user’s `"manual"` or upgrade to `"mcp-full"` (security invariant #4). Ignore other project overrides of this key.

### Numeric Bounds & Validation

Validate numeric settings after merging config. Use JSON integers for numbers, excluding booleans and fractions. Legacy `"auto"` is accepted only for the cycle setting in this table. Warn on invalid defaults and identify the fallback. Stop on invalid explicit limits or conflicts with live bridge bounds.

| Key | Allowed | Default |
|---|---|---|
| `worker_timeout_sec` | Positive seconds within live limits (default maximum 7200) | `3600` |
| `default_call_cap` | `1..100` | `15` |
| `max_landing_cycles` | Positive user-specified integer, absent or legacy `"auto"` | No limit |

Upgrading `go-work` preserves existing `~/.config/go-work/config.json`: raise older saved `worker_timeout_sec` values (for example `1680` or `2700` → `3600`) manually to adopt the 60-minute default.

### Key Semantics

- `mode`: `"auto"` (detect MCP vs native), `"mcp"` (Mode A), or `"native"` (Mode B).
  - **Mode A** also lets single-tool Git users enable their own bridge (Codex with `ai-codex` or Claude Code with `ai-claude`) for tamper detection (`candidate_digest`), automatic scope-violation detection (`allowed_paths`, blocking GO and rejecting full-access approval/landing), incremental micro-rework (`resume_worktree` + `since_snapshot`) and the `ai-bridge-watch` live dashboard. Scope failures still allow read-only review execution.
  - **Mode B** is the first choice for zero-install use, SVN repositories, IDEs without a headless CLI and heavy native host toolchains.
- Optional review settings in either config file select the review model independently of the Worker. Record actual model, effort, scope, coverage and elapsed time in the handoff.
  - `review_model` / `review_reasoning` default to the configured independent reviewer's flagship model and effort: in Mode A, the bridge engine's configured flagship `worker_model` / `high`; in Mode B, a fresh flagship reviewer at `high`/`xhigh`, such as `leader_model` or a peer flagship. A fresh independent reviewer remains required even when using the Leader's model. Use this primary tier for high-risk initial, milestone or pre-release final, broad cross-contract, changed-contract and uncertain-impact reviews.
  - `delta_review_model` / `delta_review_reasoning` inherit the primary settings when absent. A faster flagship at `high` may cover bounded independent `since_snapshot` deltas on a reviewed unchanged base or ordinary single slices with clear, narrow impact and unchanged contracts. Primary cases take precedence. A one-file concurrency or security fix still starts at high risk.
- `small_task_policy` controls entry triage. `"ask"` (default) offers (1) Direct lightweight edit or (2) Full go-work isolated pipeline, `"auto"` chooses the direct edit only when every Auto-Gear guard passes, and `"full"` always uses the full pipeline. Warn on invalid values and use `"ask"`. If any guard fails before editing, use isolation with all gates. For urgent single-point medium/high-risk fixes use the [Urgent Isolated Hotfix](./vcs-and-mode-b.md#dispatch-and-review) path unless full workflow is required. This trims records only. Independent flagship review remains mandatory. Eligible low-risk direct edits may add read-only independent review.
  - Auto Mode uses the guarded choice of `"auto"` without prompting, respecting `"full"` and explicit pipeline requests. Manual Host selection in Auto Mode requires the full pipeline through GO. Require every guard on both passes. Missing proof sends work to Step 1.
  - Assess behavioral risk, reversibility, test coverage and the affected contract and security surface. Prefer direct edits only when impact is understood, low and easily reversed with reliable checks. File and line counts inform review effort only. A small security change still needs isolation and independent review.
  - Require a trusted repo, local write permissions and target-checkout ownership. Verify identity via `git worktree list`. NEVER inside a candidate worktree. Leader must NEVER edit candidate worktrees directly. Exclude security, auth, sandbox, lease, locking, concurrency, protocol, persistence, cross-module and remote write risks. Untrusted repos, candidate checkouts or explicit full-pipeline requests bypass direct editing.
  - Require zero unmerged/pending candidates, zero running/unsettled Workers, reviews or Host (landing/verify) jobs and no Host mutex pre-lock. Acquire the landing lock with a unique ownership token per [host-local.md](./host-local.md) §1 and recheck every guard under lock. Hold through edit, full-surface diff, targeted checks and any user-authorized local commit. On post-edit drift or unexpected writes, stop, preserve and report.
  - Mode A requires `workspace_status(repo_path).state == "idle"` pre-lock. Recheck under the landing lock via `workspace_status(repo_path, lock_owner_token=<token>).state == "idle"`.
  - Mode B requires an exclusive native Git main checkout. Require `native_idle` = `idle` pre-lock and recheck `native_idle` = `idle` under the landing lock with own token per [vcs-and-mode-b.md](./vcs-and-mode-b.md) §3. SVN and non-main worktrees stay on the full pipeline.
  - Outside Auto Mode in Mode B, `"ask"` Option 1 confirms exclusive session use in-band (no other AI/bridge session concurrently using this repo). Before checking status, `"auto"` requires an established exclusive-use premise (host-provided exclusive allocation or prior user confirmation this session), else fall back to `"ask"`.
  - In Mode B Auto Mode requires host-provided exclusive workspace allocation (N2) before status checks. Neither `/go-work auto` nor user confirmation substitutes for allocation. Without it use the full isolated pipeline.
  - Fail closed to the full pipeline on `busy`, `unknown`, errors or unavailable status. Never bypass the trust, ownership, candidate, Host mutex or review gates.
  - Apply all guards to the in-flight Mode A Direct-Edit Fast Lane. Log edit and verification receipts in the active handoff and summarize the outcome in Block 1. Verified direct edits need no Step 4.5 candidate landing even with `mcp-full`. Optional read-only verify follows commit.
- `mcp_bridge`: `"none"`, or `"ai-codex"` / `"ai-claude"` / `"ai-agy"` / `"ai-opencode"` / `"ai-deepseek"`.
- `svn_isolation`: `"auto"`, `"zfs-clone"`, `"btrfs-snapshot"`, `"reflink-clone"`, `"single-wc"`, or `"sparse"`.
- `host_integrator` *(user-level security setting; repo files may never override `"manual"` or grant external/push rights)*:
  - `"auto"` *(default; alias `"subagent"`)*: delegate local post-GO landing/verify to 1 isolated native subagent when available, else emit Block 2.
  - `"mcp-full"` *(opt-in)*: delegate via `<engine>_land_full_access` only when user-configured, the bridge was registered with `AI_BRIDGE_ALLOW_FULL_ACCESS=1` **and** `<engine>_land_full_access` is actually loaded (plus `candidate_approve` for landing; full access is exposed only for Codex and Claude). Check the full contract per §3. Stop on missing schemas and report the gap. In Auto Mode use §4 session-only fallback to native `auto` for unavailable service and independently supported local-only landing. Outside Auto Mode fall back to `"auto"` only with user confirmation for independently supported work.
  - `"manual"`: even in Auto Mode run Workers and reviews to GO, then emit Block 2 for manual landing. Never switch Hosts.
  - On untrusted repos default to read-only. Require explicit session confirmation for Host execution. Auto Mode never autonomously runs native tests/builds, Step 4.5 or `mcp-full` there.
  - **Auto Mode** defaults to local-only (`required_actions: []`, `authorized_actions: []`). Never self-grant, persist or inherit consent. Only for a specific read-only verification or contract probe on a trusted target explicitly authorized by the user this turn may `run_kind: verify` or a bounded read probe use `remote-read`. Add `credentialed` only with separate explicit read-only authorization this turn. Apply §3 to both arrays. Keep landing local. No remote writes or resets. Never pass `push`, `remote-deploy`, `physical-device` or `load-test`. Hand off other external, irreversible or privileged steps.
- For an unavailable configured Worker bridge or runtime outage in Auto Mode follow §4 without config edits. A live contract gap always stops work per §3.
- Outside Auto Mode ask again only for a new goal or top-up. In interactive multi-cycle milestones offer `15/20/25/30/40` calls. A typical 2-track wave with review and rework uses about 5–8 calls. Include Host calls in the cumulative budget. Preserve saved defaults.
- Count successful integrations (`run_kind: landing` with `landing_status: landed`) for visibility. Enforce `max_landing_cycles` only at explicit user request. Never derive it from `call_cap`. Treat legacy `"auto"` as observational.
- The Step 2 convergence rule replaces automatic retry counters, including legacy `max_premerge_retries`. Honor explicit user restrictions. External failures always stop immediately.
- **No Auto Mode config key**. Only explicit user instruction in the current session enables Auto Mode. Never save activation in `~/.config/go-work/config.json` or repo files. No `"auto"` setting, history or handoff can activate it.

### Auto Mode budget and mid-session switch

Skip the selector. Use observed comparable-track costs first. Starting guides per track are about 3–4 calls for low-risk single-ecosystem work and 7–10 for medium/high-risk cross-module, UI or real-target work. Include Worker, review and likely rework with delta review. Count each call once. Plan rolling landings that unblock dependencies up front so saving one Host call does not stall unrelated work.

```text
ordinary_estimate = sum(track_estimates) + planned_landings + planned_verifies + other_known_mandatory_calls
estimated_cap = ceil(ordinary_estimate / (1 - reserve_fraction))
call_cap = explicit_user_cap or min(100, estimated_cap)
reserve = floor(call_cap * reserve_fraction)
soft_target = call_cap - reserve
```

- Set `reserve_fraction` to 15%–25% for multi-track or real-target milestones, zero otherwise. Use zero for a single low-risk slice or a tight explicit cap. For example, 17 ordinary calls at 20% give a cap of 22, reserve of 4 and soft target of 18.
- Validate explicit caps first (`1..100`). If `estimated_cap` exceeds 100 or the explicit cap, reduce planned scope within authority or disclose the shortfall upfront. Never drop gates. Announce plan, budget and decisions before dispatch. Only `call_cap` is a hard call limit. Keep estimates and reserve in the session or handoff, never as new config keys. Charge dispatches immediately, including in-flight calls.
- Protect mandatory Workers, reviews, rolling landings and initial Step 4.5b Verify before discretionary rework or backfill. Include in-flight landings against any explicit cycle limit. Stop ordinary churn at `soft_target` or earlier under Step 2 convergence.
- Hold `reserve` as `verify_remediation_reserve` only for an independently confirmed, newly discovered acceptance-critical P0/P1 from Verify or real-target integration. Require convergence and enough remaining calls for repair, independent review, landing and re-verification. Never fund unrelated improvements or new objectives. Announce release in one non-blocking line and log it in Autonomous Decisions per [Host accounting](./host-local.md#5-accounting).
- **Mid-session Auto Mode switch** — Invoking `/go-work auto` (or explicitly requesting Auto Mode) partway through an active interactive `/go-work` session enables Auto Mode for all remaining decisions in this session only, without writing `~/.config/go-work/config.json` or repo files.
  - Preserve the active goal, handoff ledger, in-flight worktrees, jobs and tracks, spent `calls_used` and landing cycles, and any already-confirmed cumulative `call_cap` and `max_landing_cycles`. Carry the soft target and reserve balance across switches, fallbacks, replacement worktrees and compaction. Never reset spend or restart in-flight work.
  - Estimate `call_cap` after Step 2 only if no cap was set yet. If the switch turn gives an explicit cap, validate `1..100` (stop on invalid limits) and adopt it as the cumulative cap without resetting spent counts. When setting or changing the cap, fit the remaining plan and reserve within unspent calls. Never replenish spent reserve. Stop new dispatches at any active limit and settle outstanding jobs per Step 5.
  - Resolve any pending non-gated reversible prompt autonomously; never treat mid-session switching as approval for untrusted Host execution, exclusive workspace allocation (N2), external/privileged actions, manual-Host bypass or milestone sign-off. When switching past Step 2, emit a one-line non-blocking switch notice (mode, limits, spend and inherited tracks) instead of repeating the Step 2 kickoff, and log the switch in Autonomous Decisions.
- At the sole hard call limit `call_cap` or an explicit `max_landing_cycles` stop new dispatches and settle outstanding jobs. Never self-top-up or reset on pivot or fallback. Follow Step 5. Give Block 1 + Block 3 only with an active handoff ledger and work to continue. Give Block 1 only for clean completion or a ledger-free one-off read-only audit.

### Flagship Model Presets

Aligned with `ai-bridge-mcp` `runner.py`. Always present these exact defaults during onboarding—never guess model names from memory:

| Engine | Bridge | Default Model | Default Effort |
|---|---|---|---|
| **Codex** | `ai-codex` | `gpt-6.1-sol` | `high` |
| **Antigravity (`agy`)** | `ai-agy` | `gemini-4-neon-high` | `high` |
| **Claude Code (`claude`)** | `ai-claude` | `claude-opus-5-5` | `high` |
| **OpenCode (`opencode`)** | `ai-opencode` | `anthropic/claude-opus-5-5` | `high` |
| **DeepSeek Harness (`dsh`)** | `ai-deepseek` | `deepseek-flash-max` | `high` |

### Strong-Model Requirement & Weak-Model Warning

The **Leader** and **Final / Independent Reviewers** (both tiers, including the effective model behind wrappers or `cli-default`) MUST use flagship reasoning models at `high` or `xhigh` effort. They coordinate multi-track dependency graphs (DAGs), enforce contracts and digests, review concurrency and security, and check that the Host can roll back a failed landing.

Check the effective model and effort at Pre-Flight for the Leader, during Onboarding Q2 and before every Step 4 or Pre-Release Independent Review, including retries and model changes. Match weak or economy tiers by case-insensitive tokens or segments, avoiding substring matches. The examples below illustrate common warning signs. Evaluate unfamiliar names and wrappers by their actual capabilities and effort. Absence from this list does not prove suitability.

- **Anthropic** — All `haiku` tiers (`claude-haiku-*`, `claude-3-5-haiku`, `claude-4-5-haiku`) and pre-3.5 legacy tiers (`claude-3-sonnet`, `claude-3-opus`).
- **OpenAI / Codex** — `mini`, `nano` and `spark` tiers, including `codex-mini`, `o1-mini`, `o3-mini`, `o4-mini`, `gpt-4o-mini`, `gpt-4.1-mini`, `gpt-4.1-nano`, `gpt-5-mini` and `gpt-5-nano`. Also flag `gpt-3.5`.
- **Gemini / Antigravity** — `flash-lite`, `lite`, standard `gemini-*-flash` and `*-low` presets such as `*-neon-low`, `*-carbon-low`, `*-helium-low` and `*-hydrogen-low`.
- **Other tiers** — `small`, `tiny`, `micro`, `instant`, `fast`, `turbo`, `distill`, low-capacity open models and non-reasoning `deepseek-chat`.
- **Exceptions and effort** — Do not flag `deepseek-flash-max` at `high` effort or verified custom flagship wrappers as weak. Always warn for `reasoning_effort: "low"` or `effort: "low"` regardless of model. Warn for any effort below `high` on either review tier.

**Warning required** — For a weak model or low effort, warn prominently in the user's language. Name the role, detected model and effort. Explain that the reviewer or Leader may miss P0/P1 races or security flaws, break invariants or issue a false GO. Recommend available flagship presets above at `high` or `xhigh`.

- **Interactive** — Recommend switching to a flagship model at high effort in the selector. Offer to pause if a reviewer cannot qualify. For the Leader retain **Proceed at my own risk**. Ask once per role per session unless the model or effort changes. During onboarding include this choice in Q2.
- **Auto Mode** — Give a non-blocking warning. For either review tier select a qualified flagship at `high` or `xhigh` or follow §4 if unavailable. Record the warning and selection in Autonomous Decisions and surface the risk in Block 1 Risks. Keep the medium/high-risk review gate in §4.

## 2. First-Run Onboarding (No Config File)

**Auto Mode** — When `~/.config/go-work/config.json` is absent, skip Q1/Q2 and the SVN prompt. Skip bridge discovery for SVN. Respect read-only requests and filesystem permissions.

- A live version/schema mismatch stops setup per §3 without fallback or config writes. Stop if the cause is uncertain.
- If an installed or registered bridge disconnects or suffers a transient outage during cold-start discovery, follow §4 for session-only Mode B without writing `~/.config/go-work/config.json`. Never persist `"native"` / `"none"` on outage. Give the one-line non-blocking pivot notice and log it in Autonomous Decisions.
- Save defaults only for these cases. For Git with a loaded bridge verified per §3 choose Mode A (`"mcp"` with that bridge). For Git with no bridge installed or registered, or for SVN, choose Mode B (`"native"`, `"none"`). Use §1 flagship model presets for the detected tools, `svn_isolation: "auto"` and standard defaults. Save `~/.config/go-work/config.json` without an Auto Mode key and record the choices in Autonomous Decisions.

Outside Auto Mode follow these steps.

- **Plain words only**: speak the user's language with zero internal jargon or raw config keys (`Mode A/B`, `mcp_bridge`, `svn_isolation`, etc.).
- **Use the host's interactive selector UI** (`ask_question` / `AskUserQuestion` / `request_user_input`) whenever available; fall back to brief text only if unavailable.
- Ask at most **2 questions** tailored to detected local CLIs:
  1. **How do you want to work?**
     - **Use my current AI tool directly** *(ready now, zero setup)* → `mode: "native"`, `mcp_bridge: "none"`.
     - **Use a bridge with my current AI tool or pair it with another** *(your current AI plans and reviews while the chosen tool codes in isolated worktrees. Follow the `AiTaste/go-work` README to install and register `ai-bridge-mcp` manually, then restart once.)* → `mode: "mcp"` + chosen bridge.
  2. **Preferred models**: 2–3 options from the Flagship Presets above. Explain that the Leader model plans and performs Leader review; the Worker model runs Workers and, in bridge mode, independent reviews unless `review_model` overrides it (default review effort `high`). In native mode, use a fresh independent flagship reviewer at `high`/`xhigh`, such as the Leader model or a peer flagship. Map these choices to `leader_model`, `worker_model` and `worker_reasoning: "high"`. Add one short note that Other/Write-in supports custom wrappers, sandbox network opt-in, another model, or `cli-default` (CLI's own default model; not supported on OpenCode).
- Silently fill remaining defaults (`small_task_policy: "ask"`, `worker_timeout_sec: 3600`, `default_call_cap: 15`, `svn_isolation: "auto"`, `host_integrator: "auto"`). Ask SVN isolation only in an SVN repo.
- Save `~/.config/go-work/config.json`. If a bridge was chosen and the required bridge tools are not loaded in this session, stop and follow §3 below (never download code or edit host MCP configuration automatically).

## 3. Missing or Outdated Mode A MCP Bridge (User-Executed Setup Only)

**Supply-chain boundary**: `go-work` is a pure orchestration skill. Never download external repositories/code, modify host MCP registration files, create system symlinks, or execute newly downloaded bridge scripts on the user's behalf. Installing, upgrading, and registering the optional `ai-bridge-mcp` (`v1.16.0`) bridge and `ai-bridge-watch` / `ai-bridge-wait` CLI tools is strictly a **user-executed terminal step** documented in the `AiTaste/go-work` repository's `README.md` and `mcp/ai-bridge-mcp/README.md` (with immutable release commit SHA verification).

The bridge README contains the full environment-variable reference, distinguishing operator toggles from internal per-job variables, and the Tier-2 fail-closed opt-in guards for OpenCode / DeepSeek (off by default).

The operator may set `AI_BRIDGE_RESOURCE_PROFILE` to `off`, `balanced` or `low-impact` in the bridge environment. A resource profile grants no privileges and changes no call, rework, review or acceptance requirements.

### Mode A capabilities

Check the schema floor and all live schemas below. Require positive `serverInfo.version` evidence for operational capabilities beyond that floor. An absent optional wait CLI selects the owning engine’s blocking status call.

| Minimum version | Capabilities |
|---|---|
| `>= 1.11.0` | Historical four-tool schema floor. The state suffix stays `v1.11`. |
| `>= 1.13.0` | Windows interactive watch and ignored-junction cleanup |
| `>= 1.14.0` | Concurrent nested-worktree landing, exact active-landing `base_ref` enforcement and cleanup serialization against an active Host |
| `>= 1.15.0` | Structured receipts independent of the 8,000-character summary, persistent single-use reservations released only on bridge-proven pre-launch failure, separate control and dispatch RPC pools (default 16 each, independent of detached job slots), per-repo job isolation, `doctor.py --repo` and configurable scale, timeout and quota limits with `AI_BRIDGE_REWORK_CAP` advisory by default |
| `>= 1.16.0` | Bounded YAML/Markdown Host receipts keep `missing_authorization` in the same block. Mid-review digest drift fails the review and may preserve diagnostic-only `invalidated_review`. Verify and landing share local-only Host rules. The bridge checks output limits before worktree creation or resume and refreshes the cancel view after recovery. |

Without v1.16.0 proof use plain single-line receipt fields, discard drifted reviews and check the older Host restrictions before local tests. Without v1.15.0 proof treat approvals as consumed pre-launch and require strict 16-field non-fenced receipts. Without v1.14.0 proof serialize landing against all active nested Workers. Always pin verified bases and defer cleanup during Host runs. See [host-local.md](./host-local.md) §§3–5 and [vcs-and-mode-b.md](./vcs-and-mode-b.md) §2.

For A-01 check every active sibling's actual workspace and mutable artifacts, including default `local/worktrees.*`, native worktrees and any explicit ignored in-repo `worktree_root`. Prefer paths outside the repo via a validated external `AI_BRIDGE_WORKTREE_ROOT`. Concurrent landing requires proof that all Host build, test, lint, packaging, inventory and cleanup commands in `AGENTS.md` explicitly exclude every in-repo sibling path. Otherwise serialize landing with the affected sibling. Never clean sibling workspaces or artifacts as build outputs. Even with external worktrees, isolate shared resources and require `<canonical-file-slug>.lock` for shared handoff writes during landing.

For each enabled engine require all 7 tools from the same live `tools/list` — four ordinary tools `<engine>_read`, `<engine>_write`, `<engine>_status`, `<engine>_cancel` plus three shared tools `workspace_status`, `candidate_inspect`, `worktree_cleanup`. Check `worktree_cleanup.merged_only`, `workspace_status.lock_owner_token`, `candidate_inspect.since_snapshot` and `<engine>_write.allow_extra_rework` along with all schemas below. A version string alone is insufficient.

Check live input schemas before use, including field names, types, required fields, bounds and enums. If the host hides version metadata, live schema checks prove only the four-tool interface floor (never v1.14.0+ concurrent landing, v1.15.0+ approval reservations and structured receipts, or v1.16.0+ receipt grammar, review diagnostics and local-only Host rules). Reject older versions, mixed interfaces, aliases and synchronous model calls. No compatibility fallback.

- `<engine>_read` requires `kind` (enum `ask` or `review`) and `cwd`. Check the flat schema for `prompt`, `instructions`, `expected_digest`, `uncommitted`, `base`, `commit`, `since_snapshot`, `model`, `title`, `timeout_sec` and `effort` (Codex uses `reasoning_effort`). The server validates by field presence. Follow [vcs-and-mode-b.md](./vcs-and-mode-b.md) §2 for mode-specific inputs and deadlines.
- `<engine>_write` requires `repo_path` and `prompt`. Check `base_ref`, `branch_name`, `worktree_root`, `keep_worktree`, `allowed_paths`, `resume_worktree`, `expected_digest`, `allow_extra_rework`, `extra_rework_reason` and the same model, effort, title and timeout fields.
- `<engine>_status` and `<engine>_cancel` require `job_id`. Check optional `wait_sec` (0..120, default 0) on status and `graceful` (boolean, default false) and `drain_sec` (0..120, default 30) on cancel.
- `workspace_status` requires `repo_path` and supports optional `lock_owner_token`. Both other shared tools require `repo_path` and `worktree_path`. Check optional `since_snapshot`, `list_offset` and `list_limit` on `candidate_inspect`. Require `branch_name` and support for optional boolean `merged_only` on `worktree_cleanup`.

### Conditional full access

For `mcp-full`, inspect the selected bridge’s live `tools/list` before approval or dispatch. Require §1 opt-in and the gated tools for Codex or Claude only. Check `candidate_approve` for required `repo_path`, `worktree_path`, `expected_digest` and `note`. Check `codex_land_full_access` or `claude_land_full_access` for required `repo_path` and `prompt`, `run_kind` (landing or verify), `candidate_worktrees`, `expected_digests`, model, effort, title, timeout and both action arrays. Verify uses zero candidates and zero approvals.

- **Landing and verify** — Require separate `required_actions` and `authorized_actions` arrays and confirm that both arrays list `remote-read` in their item enums along with `push`, `remote-deploy`, `load-test`, `physical-device` and `credentialed`. Stop if required but unsupported. Declare all needs in `required_actions`, including `[]` for local-only runs. Require `required_actions` to be a subset of `authorized_actions` before dispatch.
- **Authorization** — List only actions explicitly authorized by the user this turn in `authorized_actions`. Never infer consent from a requirement, a prompt or saved Host settings. Verify permits no remote writes, even with authorization. For remote reads, declare `remote-read` in both arrays, plus `credentialed` when needed and separately authorized. Follow [host-local.md](./host-local.md) §§2–3 for dispatch and per-candidate landing approval.
- **Missing capability** — Stop the affected operation if the schema is missing, incomplete or hidden, or if it is malformed. No fallback for hidden or malformed schemas, missing consent or required new capabilities. Never strip fields or retry under a weaker contract. Never substitute `remote-deploy` for `remote-read` or switch tools or modes to bypass the gate. For missing consent, obtain it before dispatch or pause. Auto Mode hands off.

### Mismatch or missing tools

1. **Stop and report** — Reject both a new client with an older server and an older client with a new server. List what is present and missing. A live version/schema mismatch, missing required capability or hidden, incomplete or malformed schema stops work without fallback or field stripping. Report and hand off. An unavailable configured Worker bridge or unavailable optional full-access service with no contract failure follows §4 in Auto Mode. If uncertain, stop.
2. **Drain before upgrade** — Stop new dispatches. Use the matching old components to drain and reconcile all jobs and settle locks and leases. Preserve worktrees, pending edits, receipts, snapshots and state separately. If activity or ownership is uncertain, stop and resolve it first. Never share state across versions with different state formats or reuse old approvals. From v1.11.0–v1.15.0 to v1.16.0 retain the same state base after draining.
   Windows interactive watch and ignored-junction cleanup require `>= 1.13.0`. Nested-worktree concurrent landing, active-landing base pinning and Host cleanup serialization require `>= 1.14.0`.
3. **Offer two choices via the interactive selector UI** outside Auto Mode. Option B applies only to unavailable service, never a live contract gap.
   - **Option A — Pause for manual setup / upgrade**. Follow the README Quick Setup (macOS, Linux, or native Windows, Python >= 3.9, Git >= 2.30 recommended; Git >= 2.20 supported for core worktrees). Have the user pin `v1.16.0`, verify the release commit SHA, upgrade the Skill, all bridges and CLI helpers together, register the chosen bridge and restart all components including host AI sessions. Re-run `/go-work` and repeat the live checks.
   - **Option B — Continue natively in Mode B (this session only)**. Require explicit human confirmation and independently supported work under native isolation and authorization rules. Keep `~/.config/go-work/config.json` unchanged. A required bridge capability gap remains blocked until verified.
4. **No restart loops** — If tools remain missing after a confirmed restart, report the MCP load/configuration failure. Outside Auto Mode ask the user to check registration and the clean pinned checkout.

## 4. Runtime Failure & Session Fallback

Outage fallback must preserve the Leader and both reviewer tiers' flagship and effort requirements. Recheck §1 including the actual model behind `cli-default`. Without a qualified reviewer, stop and hand off required reviews. Independence and coverage remain mandatory.

Trigger immediately when a Worker CLI, model, MCP bridge, or native subagent fails from infrastructure/account causes (**quota exhausted**, **sustained rate limit**, **auth expired**, **model unavailable**, **MCP disconnected/crashed**, **required process missing**):

1. **Stop & preserve**: halt new dispatches and retry loops; never silently downgrade (e.g., read-only Leader editing code, swapping weaker models, or faking review). Settle/check in-flight tracks and keep all worktree edits intact.
2. **Report plainly** — Name the failed tool/model/bridge, exact symptom, finished tracks and remaining tracks. In Auto Mode use the notice below and keep details in the active handoff or in session if ledgers are forbidden.
3. **Auto Mode** — For outages and unavailable services only, use session-only fallback without editing `config.json`. Never bypass §3. Give a one-line non-blocking pivot notice naming the failure and switch, log it in Autonomous Decisions and continue within budget. Preserve trust, OS sandbox isolation, ownership, scope, authorization and review. If unsupported or unsettled, preserve completed candidates and hand off safely.
   - Model unavailable → try `cli-default` (except OpenCode) or an available peer-tier engine. For other outages use a healthy peer where appropriate.
   - Worker bridge unavailable or down → use Mode B isolated worktrees for independently supported local work. Unavailable `mcp-full` service → native `auto` for independently supported local-only landing per [host-local.md](./host-local.md) §3. Never override `"manual"`. Keep existing bridge candidates under bridge checks, including `candidate_digest`, `allowed_paths` and applicable `resume_scope_ok`. Never transfer unchecked candidates to native landing.
   - Independent review outage → switch to another available fresh independent reviewer. If no independent channel exists for medium/high-risk work, stop, preserve completed candidates and hand off safely. Never substitute Leader self-review or Host verify for required independent review. Low-risk work still needs Leader review and passing tests.

Outside Auto Mode ask via interactive selector UI.

- **Option 1 — Switch Worker engine/model**: specify session-only vs permanent `config.json` update. If the model name itself is rejected, offer `model: "cli-default"` (CLI picks its own default; Codex still skips user `config.toml`; unsupported on OpenCode; persistent via `worker_model: "cli-default"` or `AI_BRIDGE_<ENGINE>_MODEL=cli-default` + restart).
- **Option 2 — Native single-tool execution (this session only)**: dispatch remaining work to native Workers in isolated Git worktrees / SVN workspaces without editing `config.json`. Preserve all scope, review and authorization gates.
- **Option 3 — Pause & hand off**: run Step 4 review on completed tracks, refresh the handoff, and emit closeout blocks.
- **Option 4 — Fix & retry**: pause while the user restores auth/quota/MCP, then retry.
- **Independent review outage** — Ask to switch to a fresh independent reviewer or pause. Leader-only review with passing tests suffices only for low-risk work. High-risk candidates need independent review before landing, even during outages. Host verify cannot replace it.
