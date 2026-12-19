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
  "host_integrator": "auto",
  "max_landing_cycles": "auto",
  "max_premerge_retries": 2
}
```

Optional machine-local `host_profile` in VCS-ignored `local/go-work.json` may record `git_version`, `canonical_test_cmd`, `offline_test_flags`, non-secret `env_var_names`, `python_bin`, `git_bin`, `tool_paths` and `sandbox_unavailable` (e.g. `["playwright", "swiftpm-cache"]`). Step 3 briefs and Step 4.5 dispatches read it directly, including retries, so Leaders never manually re-type host details. It is advisory only: NEVER relaxes user-level security invariants or grants credentials.

For heavy native builds (SwiftPM/Xcode, dotnet/WPF, real PTY or multi-Python hosts), `local/go-work.json` may tighten `host_integrator` one way only from `"mcp-full"` to `"auto"` or `"subagent"`. Never override the user’s `"manual"` or upgrade to `"mcp-full"` (security invariant #4). Ignore other project overrides of this key.

### Numeric Bounds & Validation

All four numeric keys (`worker_timeout_sec`, `default_call_cap`, `max_landing_cycles`, `max_premerge_retries`) MUST be JSON integers: reject booleans (`true`/`false`) and floats (e.g., `60.5`); only `max_landing_cycles` also allows `"auto"`. Validate after merging project overrides. Missing keys use defaults; invalid types or out-of-range values fall back to the default with a warning naming the key and fallback (never silently clamp):

| Key | Allowed | Default |
|---|---|---|
| `worker_timeout_sec` | `60..7200` | `3600` |
| `default_call_cap` | `1..100` | `15` |
| `max_landing_cycles` | `"auto"` or `1..33` | `"auto"` = `max(1, call_cap // 3)` |
| `max_premerge_retries` | `0..10` | `2` |

Upgrading `go-work` preserves existing `~/.config/go-work/config.json`: raise older saved `worker_timeout_sec` values (for example `1680` or `2700` → `3600`) manually to adopt the 60-minute default.

### Key Semantics

- `mode`: `"auto"` (detect MCP vs native), `"mcp"` (Mode A), or `"native"` (Mode B).
  - **Mode A** also lets single-tool Git users enable their own bridge (Codex with `ai-codex` or Claude Code with `ai-claude`) for tamper detection (`candidate_digest`), automatic scope-violation detection (`allowed_paths`, blocking GO and rejecting full-access approval/landing), incremental micro-rework (`resume_worktree` + `since_snapshot`) and the `ai-bridge-watch` live dashboard. Scope failures still allow read-only review execution.
  - **Mode B** is the first choice for zero-install use, SVN repositories, IDEs without a headless CLI and heavy native host toolchains.
- `small_task_policy` controls entry triage. `"ask"` (default) offers (1) Direct lightweight edit or (2) Full go-work isolated pipeline, `"auto"` chooses the direct edit only when every Auto-Gear guard passes, and `"full"` always uses the full pipeline. Warn on invalid values and use `"ask"`. If any guard fails before editing, use the full isolated pipeline subject to all gates.
  - Ordinary low-risk edits cover 1–2 files and ≤50 lines. Only strictly mechanical presentation, copy, i18n, CSS-token or docs sync may span up to 8 files and ≤50 net changed lines total. Require zero runtime logic, state, auth, security, sandbox, lease, concurrency, protocol, persistence, build/CI or script changes for this exception. Any logic or config touch or uncertainty rules it out. All guards still apply.
  - Require a trusted repo, local write permissions and target-checkout ownership. Verify identity via `git worktree list`. NEVER inside a candidate worktree. Leader must NEVER edit candidate worktrees directly. Exclude security, auth, sandbox, lease, concurrency, protocol, persistence, cross-module and remote write risks. Untrusted repos, candidate checkouts, AFK or explicit full-pipeline requests bypass direct editing.
  - Require zero unmerged/pending candidates, zero running/unsettled Workers, reviews or Host (landing/verify) jobs and no Host mutex pre-lock. Acquire the landing lock with a unique ownership token per [host-local.md](./host-local.md) §1 and recheck every guard under lock. Hold through edit, full-surface diff, targeted checks and any user-authorized local commit. On post-edit drift or unexpected writes, stop, preserve and report.
  - Mode A requires `workspace_status(repo_path).state == "idle"` pre-lock. Recheck under the landing lock via `workspace_status(repo_path, lock_owner_token=<token>).state == "idle"`.
  - Mode B requires an exclusive native Git main checkout. Require `native_idle` = `idle` pre-lock and recheck `native_idle` = `idle` under the landing lock with own token per [vcs-and-mode-b.md](./vcs-and-mode-b.md) §3. SVN and non-main worktrees stay on the full pipeline.
  - In Mode B, `"ask"` Option 1 confirms exclusive session use in-band (no other AI/bridge session concurrently using this repo). Before checking status, `"auto"` requires an established exclusive-use premise (host-provided exclusive allocation or prior user confirmation this session), else fall back to `"ask"` or full pipeline in AFK.
  - Fail closed to the full pipeline on `busy`, `unknown`, errors or unavailable status. Never bypass the trust, ownership, candidate, Host mutex or review gates.
  - Apply all guards to the in-flight Mode A Direct-Edit Fast Lane. Log edit and verification receipts in the active handoff and summarize the outcome in Block 1. Verified direct edits need no Step 4.5 candidate landing even with `mcp-full`. Optional read-only verify follows commit.
- `mcp_bridge`: `"none"`, or `"ai-codex"` / `"ai-claude"` / `"ai-agy"` / `"ai-opencode"` / `"ai-deepseek"`.
- `svn_isolation`: `"auto"`, `"zfs-clone"`, `"btrfs-snapshot"`, `"reflink-clone"`, `"single-wc"`, or `"sparse"`.
- `host_integrator` *(user-level security setting; repo files may never override `"manual"` or grant external/push rights)*:
  - `"auto"` *(default; alias `"subagent"`)*: delegate local post-GO landing/verify to 1 isolated native subagent when available, else emit Block 2.
  - `"mcp-full"` *(opt-in)*: delegate via `<engine>_land_full_access` only when user-configured, the bridge was registered with `AI_BRIDGE_ALLOW_FULL_ACCESS=1` **and** `<engine>_land_full_access` is actually loaded (plus `candidate_approve` for landing; full access is exposed only for Codex and Claude). Check the full contract per §3. Stop on missing schemas and report the gap. Pause in AFK, otherwise fall back to `"auto"` only with user confirmation for independently supported work.
  - `"manual"`: emit Block 2 when manual Host landing remains.
  - On untrusted repos, all non-manual values wait for explicit session confirmation before running repo code on the host.
- For multi-cycle milestones offer `15/20/25/30/40` calls. A typical 2-track wave with review and rework uses about 5–8 calls. Reserve Host calls separately. Preserve saved defaults.
- `max_landing_cycles`: `"auto"` derives `max(1, call_cap // 3)` (`15→5`, `20→6`, `25→8`, `30→10`, `40→13`) from the confirmed startup cap (AFK derives from AFK cap or `default_call_cap`); explicit integer `1..33` overrides. Increments only on `run_kind: landing` + `landing_status: landed`.
- `max_premerge_retries`: per-batch cap on `blocked` + `block_cause: candidate` (accounting: [host-local.md](./host-local.md) §5).
- **No AFK config key**: only explicit user instructions in the current session enable AFK mode.

### Flagship Model Presets

Aligned with `ai-bridge-mcp` `runner.py`. Always present these exact defaults during onboarding—never guess model names from memory:

| Engine | Bridge | Default Model | Default Effort |
|---|---|---|---|
| **Codex** | `ai-codex` | `gpt-6.1-sol` | `high` |
| **Antigravity (`agy`)** | `ai-agy` | `gemini-4-neon-high` | `high` |
| **Claude Code (`claude`)** | `ai-claude` | `claude-opus-5-5` | `high` |
| **OpenCode (`opencode`)** | `ai-opencode` | `anthropic/claude-opus-5-5` | `high` |
| **DeepSeek Harness (`dsh`)** | `ai-deepseek` | `deepseek-flash-max` | `high` |

## 2. First-Run Onboarding (No Config File)

- **Plain words only**: speak the user's language with zero internal jargon or raw config keys (`Mode A/B`, `mcp_bridge`, `svn_isolation`, etc.).
- **Use the host's interactive selector UI** (`ask_question` / `AskUserQuestion` / `request_user_input`) whenever available; fall back to brief text only if unavailable.
- Ask at most **2 questions** tailored to detected local CLIs:
  1. **How do you want to work?**
     - **Use my current AI tool directly** *(ready now, zero setup)* → `mode: "native"`, `mcp_bridge: "none"`.
     - **Use a bridge with my current AI tool or pair it with another** *(your current AI plans and reviews while the chosen tool codes in isolated worktrees. Follow the `AiTaste/go-work` README to install and register `ai-bridge-mcp` manually, then restart once.)* → `mode: "mcp"` + chosen bridge.
  2. **Preferred models**: 2–3 options from the Flagship Presets above for planning/review (`leader_model`) and coding (`worker_model`, `worker_reasoning: "high"`). Add one short note that Other/Write-in supports custom wrappers, sandbox network opt-in, another model, or `cli-default` (CLI's own default model; not supported on OpenCode).
- Silently fill remaining defaults (`small_task_policy: "ask"`, `worker_timeout_sec: 3600`, `default_call_cap: 15`, `svn_isolation: "auto"`, `host_integrator: "auto"`, `max_landing_cycles: "auto"`, `max_premerge_retries: 2`). Ask SVN isolation only in an SVN repo.
- Save `~/.config/go-work/config.json`. If a bridge was chosen and the required bridge tools are not loaded in this session, stop and follow §3 below (never download code or edit host MCP configuration automatically).

## 3. Missing or Outdated Mode A MCP Bridge (User-Executed Setup Only)

**Supply-chain boundary**: `go-work` is a pure orchestration skill. Never download external repositories/code, modify host MCP registration files, create system symlinks, or execute newly downloaded bridge scripts on the user's behalf. Installing, upgrading, and registering the optional `ai-bridge-mcp` (`v1.11.1`) bridge and `ai-bridge-watch` / `ai-bridge-wait` CLI tools is strictly a **user-executed terminal step** documented in the `AiTaste/go-work` repository's `README.md` and `mcp/ai-bridge-mcp/README.md` (with immutable release commit SHA verification).

The bridge README contains the full environment-variable reference, distinguishing operator toggles from internal per-job variables, and the Tier-2 fail-closed opt-in guards for OpenCode / DeepSeek (off by default).

The operator may set `AI_BRIDGE_RESOURCE_PROFILE` to `off`, `balanced` or `low-impact` in the bridge environment. A resource profile grants no privileges and changes no call, rework, review or acceptance requirements.

### Breaking Mode A contract

Require `serverInfo.version >= 1.11.0` when `initialize` metadata is exposed. For each enabled engine require all 7 tools from the same live `tools/list` — four ordinary tools `<engine>_read`, `<engine>_write`, `<engine>_status`, `<engine>_cancel` plus three shared tools `workspace_status`, `candidate_inspect`, `worktree_cleanup`. Check `worktree_cleanup.merged_only`, `workspace_status.lock_owner_token`, `candidate_inspect.since_snapshot` and `<engine>_write.allow_extra_rework` along with all schemas below. A version string alone is insufficient.

Check live input schemas before use, including field names, types, required fields, bounds and enums. If the host hides version metadata, require complete live schema proof. Reject older versions, mixed interfaces, aliases and synchronous model calls. No compatibility fallback.

- `<engine>_read` requires `kind` (enum `ask` or `review`) and `cwd`. Check the flat schema for `prompt`, `instructions`, `expected_digest`, `uncommitted`, `base`, `commit`, `since_snapshot`, `model`, `title`, `timeout_sec` and `effort` (Codex uses `reasoning_effort`). The server validates by field presence. Follow [vcs-and-mode-b.md](./vcs-and-mode-b.md) §2 for mode-specific inputs and deadlines.
- `<engine>_write` requires `repo_path` and `prompt`. Check `base_ref`, `branch_name`, `worktree_root`, `keep_worktree`, `allowed_paths`, `resume_worktree`, `expected_digest`, `allow_extra_rework`, `extra_rework_reason` and the same model, effort, title and timeout fields.
- `<engine>_status` and `<engine>_cancel` require `job_id`. Check optional `wait_sec` (0..120, default 0) on status and `graceful` (boolean, default false) and `drain_sec` (0..120, default 30) on cancel.
- `workspace_status` requires `repo_path` and supports optional `lock_owner_token`. Both other shared tools require `repo_path` and `worktree_path`. Check optional `since_snapshot`, `list_offset` and `list_limit` on `candidate_inspect`. Require `branch_name` and support for optional boolean `merged_only` on `worktree_cleanup`.

### Conditional full access

For `mcp-full`, inspect the selected bridge’s live `tools/list` before approval or dispatch. Require §1 opt-in and the gated tools for Codex or Claude only. Check `candidate_approve` for required `repo_path`, `worktree_path`, `expected_digest` and `note`. Check `codex_land_full_access` or `claude_land_full_access` for required `repo_path` and `prompt`, `run_kind` (landing or verify), `candidate_worktrees`, `expected_digests`, model, effort, title, timeout and both action arrays. Verify uses zero candidates and zero approvals.

- **Landing and verify** — Require separate `required_actions` and `authorized_actions` arrays and confirm that both arrays list `remote-read` in their item enums along with `push`, `remote-deploy`, `load-test`, `physical-device` and `credentialed`. Stop if required but unsupported. Declare all needs in `required_actions`, including `[]` for local-only runs. Require `required_actions` to be a subset of `authorized_actions` before dispatch.
- **Authorization** — List only actions explicitly authorized by the user this turn in `authorized_actions`. Never infer consent from a requirement, a prompt or saved Host settings. Verify permits no remote writes, even with authorization. For remote reads, declare `remote-read` in both arrays, plus `credentialed` when needed and separately authorized. Follow [host-local.md](./host-local.md) §§2–3 for dispatch and per-candidate landing approval.
- **Missing capability** — Stop the affected operation if the schema is missing, incomplete or hidden, or if it is malformed. No fallback for hidden or malformed schemas, missing consent or required new capabilities. Never strip fields or retry under a weaker contract. Never substitute `remote-deploy` for `remote-read` or switch tools or modes to bypass the gate. For missing consent, obtain it before dispatch or pause. AFK hands off.

### Mismatch or missing tools

1. **Stop and report** — Reject both a new client with an older server and an older client with a new server. List what is present and missing. No fallback without explicit human approval. AFK pauses and hands off without modifying config.
2. **Drain before upgrade** — Stop new dispatches. Use the matching old components to drain and reconcile all jobs and settle locks and leases. Preserve worktrees, pending edits, receipts, snapshots and state separately. If activity or ownership is uncertain, stop and resolve it first. Never share state across versions with different state formats or reuse old approvals. From v1.11.0 to v1.11.1, retain the same state base after draining.
3. **Offer two choices via the interactive selector UI** outside AFK.
   - **Option A — Pause for manual setup / upgrade**. Follow the README Quick Setup (macOS, Linux, or native Windows, Python >= 3.9, Git >= 2.30 recommended; Git >= 2.20 supported for core worktrees). Have the user pin `v1.11.1`, verify the release commit SHA, upgrade the Skill, all bridges and CLI helpers together, register the chosen bridge and restart all components including host AI sessions. Re-run `/go-work` and repeat the live checks.
   - **Option B — Continue natively in Mode B (this session only)**. Require explicit human confirmation and independently supported work under native isolation and authorization rules. Keep `~/.config/go-work/config.json` unchanged. A required bridge capability gap remains blocked until verified.
4. **No restart loops** — If tools remain missing after a confirmed restart, report the MCP load/configuration failure. Ask the user to check registration and the clean pinned checkout.

## 4. Runtime Failure & Human-Confirmed Fallback

Trigger immediately when a Worker CLI, model, MCP bridge, or native subagent fails from infrastructure/account causes (**quota exhausted**, **sustained rate limit**, **auth expired**, **model unavailable**, **MCP disconnected/crashed**, **required process missing**):

1. **Stop & preserve**: halt new dispatches and retry loops; never silently downgrade (e.g., read-only Leader editing code, swapping weaker models, or faking review). Settle/check in-flight tracks and keep all worktree edits intact.
2. **Report plainly**: name failed tool/model/bridge, exact symptom, finished tracks, and remaining tracks.
3. **Ask via interactive selector UI** *(AFK sessions always take Option 3 without asking and note the failure atop Block 1)*:
   - **Option 1 — Switch Worker engine/model**: specify session-only vs permanent `config.json` update. If the model name itself is rejected, offer `model: "cli-default"` (CLI picks its own default; Codex still skips user `config.toml`; unsupported on OpenCode; persistent via `worker_model: "cli-default"` or `AI_BRIDGE_<ENGINE>_MODEL=cli-default` + restart).
   - **Option 2 — Native single-tool execution (this session only)**: dispatch remaining work to native Workers in isolated Git worktrees / SVN workspaces without editing `config.json`. Preserve all scope, review and authorization gates.
   - **Option 3 — Pause & hand off**: run Step 4 review on completed tracks, refresh the handoff, and emit closeout blocks.
   - **Option 4 — Fix & retry**: pause while the user restores auth/quota/MCP, then retry.
4. **Independent review outage** — Ask to switch to a fresh independent reviewer or pause. Leader-only review with passing tests suffices only for low-risk work. High-risk candidates need independent review before landing, even during outages. In AFK, pause and hand off. Host verify cannot replace it.
