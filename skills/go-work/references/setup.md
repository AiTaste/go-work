# Setup, Config and Runtime Failure

Cold path only: onboarding, explicit config edits, model warning or outage. Normal configured runs load 0 bytes here. Resolve protocols through the kernel routing table.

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

Keep the optional machine-local `host_profile` in ignored `local/go-work.json` strictly objective and claim-free for Landing and blind Verify. Exclude historical outcomes, baseline exceptions, flake claims and grants of network, sandbox or credential access. It may record `git_version`, non-secret `env_var_names`, `python_bin`, `git_bin`, `tool_paths` and `sandbox_unavailable` (e.g. `["playwright", "swiftpm-cache"]`). Alongside `python_bin`, use `cache_and_temp_root` for a writable scratch directory and `readonly_dep_dirs` and `python_envs` for lists of read-only paths.

For gate selection, prefer canonical Suite and Runner IDs when VCS-tracked `AGENTS.md` defines them. For [cold starts](./handoff-and-tables.md#cold-start-initializer) without `AGENTS.md`, use the canonical commands recorded in the active handoff. Legacy `canonical_test_cmd` and `offline_test_flags` are informational only. Never interpret `host_profile` entries as shell commands or arguments.

| Field in `host_profile` | Meaning |
|---|---|
| `canonical_gate_runner_id` | Registered runner ID. Invoke the canonical runner and use its exit code and canonical summary. Never improvise JSON or stdout regex parsers. |
| `env_facts` | Module and binary link boundaries, required locale, platform signing prerequisites and legitimate internal symlinks |
| `readonly_host_dependencies` | Descriptive read-only local dependencies and verification targets alongside `readonly_dep_dirs`. No permission expansion. |
| `self_isolating_tools` | Names or IDs of canonical repo scripts that isolate child test `HOME` internally. Keep the Host's own `HOME` intact. |
| `verify_max_parallel` | Positive integer lowering the repo's parallel shard limit |
| `verify_shards` | List of proven-isolated Stage 2 groups, each a list of suite IDs, e.g. `[["unit", "static"], ["pg"]]` |
| `verify_serial_suites` | List of Stage 3 serial suite IDs, e.g. `["gpu", "gui", "simulator"]` |

Apply [host-local.md](./host-local.md) §2 for coverage, isolation and CPU checks. Step 3 briefs and Step 4.5 dispatches read the profile directly, including retries. It is advisory only and NEVER relaxes user-level security invariants or grants credentials. It never mutates `minimal_env`. Across compactions cite registered IDs or point to the canonical handoff commands. Retain runner revision and applicable environment facts in the active handoff. Direct Hosts to read the profile at source without transcribing flags. For blind Phase 1 expose only the filtered projection in [host-local.md](./host-local.md) §3. Keep `known_baseline_failures` and `known_flakes` exclusively in the active handoff per [handoff-and-tables.md](./handoff-and-tables.md) §1.

For heavy native builds (SwiftPM/Xcode, dotnet/WPF, real PTY or multi-Python hosts), `local/go-work.json` may tighten `host_integrator` one way only from `"mcp-full"` to `"auto"` or `"subagent"`. Never override the user’s `"manual"` or upgrade to `"mcp-full"` (security invariant #4). Ignore other project overrides of this key.


### Model and policy config semantics

mode auto resolves installed capability, mcp selects bridge execution, native selects
current-tool execution; resolution never changes saved preference during outage.
Review settings are independent of Worker choice: review_model/review_reasoning use
the configured independent flagship at high by default. delta_review_model and
delta_review_reasoning inherit primary settings. A faster qualified flagship high
may cover bounded stable-contract deltas or ordinary narrow unchanged-contract
slices; high-risk initial, milestone/pre-release final, broad/changed contracts and
uncertain impact always use primary. Fresh context remains mandatory even when
Reviewer and Leader use the same model. No model choice grants trust or permission.

small_task_policy ask offers direct lightweight edit versus full isolated pipeline;
auto chooses direct only with ALL kernel guards, full always isolates. Invalid warns
and uses ask. Auto uses guarded auto without prompting but preserves full and manual
Host; manual follows pipeline through GO. File/line counts never excuse risk. An
in-flight eligible Direct Edit uses identical double-check/lock/verification gates.

host_integrator auto/subagent uses fresh isolated native Host when available else
manual handoff; manual never switches. Full access requires user selection AND live
active-protocol capability, never inferred. Missing service follows §3; missing or
malformed contract STOP. Kernel numeric/default validation applies at every edit.
Cumulative `call_cap` (`1..150`) belongs to the session/handoff, alongside cycles/
reserves; `default_call_cap` (`1..150`, default 15) is the config default.

### Mid-session config editing

User-requested persistent edits preserve all other keys and machine state. Validate merged settings per the kernel before writing; invalid explicit limits or contradictory/unreadable config stop, never overwrite. Session-only pivots and Auto Mode switches never edit config. Preserve budget/spend/reserves, tracks, ownership and manual Host selection. No Auto Mode config key exists. A saved mode never activates autonomous authority. Saved timeouts remain unchanged on upgrade; manually raise older 1680/2700 settings to 3600 if wanted.

### Flagship Model Presets

Use these exact built-in defaults during onboarding; never guess model names:

| Engine | Bridge | Default Model | Default Effort |
|---|---|---|---|
| **Codex** | `ai-codex` | `gpt-6.1-sol` | `high` |
| **Antigravity (`agy`)** | `ai-agy` | `gemini-4-neon-high` | `high` |
| **Claude Code (`claude`)** | `ai-claude` | `claude-opus-5-5` | `high` |
| **OpenCode (`opencode`)** | `ai-opencode` | `anthropic/claude-opus-5-5` | `high` |
| **DeepSeek Harness (`dsh`)** | `ai-deepseek` | `deepseek-flash-max` | `high` |

### Strong-Model Requirement & Weak-Model Warning

The **Leader** and **Primary / Delta / Milestone Final Independent Reviewers** (all required tiers, including the effective model behind wrappers or `cli-default`) MUST use flagship reasoning models at `high` or `xhigh` effort. They coordinate multi-track dependency graphs (DAGs), enforce contracts and digests, review concurrency and security, and check that the Host can roll back a failed landing.

Check the effective model and effort at Pre-Flight for the Leader, during Onboarding Q2 and before every Step 4 or Pre-Release Independent Review, including retries and model changes. Match weak or economy tiers by case-insensitive tokens or segments, avoiding substring matches. The examples below illustrate common warning signs. Evaluate unfamiliar names and wrappers by their actual capabilities and effort. Absence from this list does not prove suitability.

- **Anthropic** — All `haiku` tiers (`claude-haiku-*`, `claude-3-5-haiku`, `claude-4-5-haiku`) and pre-3.5 legacy tiers (`claude-3-sonnet`, `claude-3-opus`).
- **OpenAI / Codex** — `mini`, `nano` and `spark` tiers, including `codex-mini`, `o1-mini`, `o3-mini`, `o4-mini`, `gpt-4o-mini`, `gpt-4.1-mini`, `gpt-4.1-nano`, `gpt-5-mini` and `gpt-5-nano`. Also flag `gpt-3.5`.
- **Gemini / Antigravity** — `flash-lite`, `lite`, standard `gemini-*-flash` and `*-low` presets such as `*-neon-low`, `*-carbon-low`, `*-helium-low` and `*-hydrogen-low`.
- **Other tiers** — `small`, `tiny`, `micro`, `instant`, `fast`, `turbo`, `distill`, low-capacity open models and non-reasoning `deepseek-chat`.
- **Exceptions and effort** — Do not flag `deepseek-flash-max` at `high` effort or verified custom flagship wrappers as weak. Always warn for `reasoning_effort: "low"` or `effort: "low"` regardless of model. Warn for any effort below `high` on either review tier.

**Warning required** — For a weak model or low effort, warn prominently in the user's language. Name the role, detected model and effort. Explain that the reviewer or Leader may miss P0/P1 races or security flaws, break invariants or issue a false GO. Recommend available flagship presets above at `high` or `xhigh`.

- **Interactive** — Recommend switching to a flagship model at high effort in the selector. Offer to pause if a reviewer cannot qualify. For the Leader retain **Proceed at my own risk**. Ask once per role per session unless the model or effort changes. During onboarding include this choice in Q2.
- **Auto Mode** — Give a non-blocking warning. For either review tier select a qualified flagship at `high` or `xhigh` or follow §3 if unavailable. Record the warning and selection in Autonomous Decisions and surface the risk in Block 1 Risks. Keep the medium/high-risk review gate in §3.


Routine execution recommends at least `gpt-6.1-sol medium`; this qualified medium Worker needs no warning. Built-in default stays `gpt-6.1-sol high`. Low/weak Workers still warn. Mandatory Independent Reviewers never downgrade, even with Leader risk acceptance. Never compare model names lexicographically.

## 2. First-run onboarding — two questions

Restore current authority, read-only/trust and repository rules before discovery or writes. Read-only requests use ephemeral resolution, zero writes. Auto Mode skips questions and isolation prompts. VCS conflict, corrupt config, live contract/schema failure or unknown cause stops. Temporarily disconnected registered service follows §3 with no saved native defaults.

Interactive onboarding uses the host selector, plain language and at most two questions:

1. **How do you want to work?** Current tool directly (ready now) versus optional bridge with current/peer tool. Honor native choice even if a bridge is loaded. Installation/registration is user-executed from the repository README, never automatic.
2. **Preferred models?** Offer 2–3 exact flagship presets above; distinguish Leader, Worker and fresh Independent Reviewer. Default Worker/review effort is high. Other/write-in permits verified wrappers and custom models; `cli-default` uses actual CLI default, unsupported on OpenCode. Fold Leader warning and **Proceed at my own risk** into this question; never waive mandatory Reviewer qualification.

Fill remaining defaults from §1; save only when writes are authorized. Auto first-run saves bridge defaults only for verified loaded service on Git; confirmed uninstalled/unregistered service or non-Git saves native defaults. Read-only and transient outage save nothing. On non-Git never discover bridges or show a bridge option; use generic native execution and the active VCS protocol's isolation prompt (Auto picks its default). Git never shows that prompt. Check active protocol capabilities before dispatch; hidden or malformed contracts stop.

## 3. Runtime Failure and Outage Fallback

Classify failure before choosing a fallback. Infrastructure/account outage includes quota exhaustion, sustained rate limits, expired authentication, unavailable model/process and disconnected/crashed service. Live contract/schema gaps, missing authorization and unknown failures STOP; never strip fields, relax gates or substitute a mode to evade them.

| Failure class | Session-only recovery | Non-negotiable boundary |
|---|---|---|
| Worker bridge / execution service | Stop retries, preserve work; independently supported native work may continue in owned isolation | Prior bridge-origin candidates FROZEN; no takeover, merge, cleanup or re-approval; retain `direct_edit_inhibited=true` |
| Host service | Settle jobs and locks; independently supported local native Host only when original candidate contracts remain provable | Never override manual Host. Unprovable/unfinished candidates stay frozen; resettle separately under original protocol |
| Independent Reviewer | Fresh available qualified flagship high/xhigh channel | No qualified independent channel means preserve and hand off medium/high-risk review; Leader/Host cannot substitute |

1. Stop new dispatches and retry loops. Preserve edits, baseline, receipts, first failures and unsettled ownership. Never silently downgrade or let a read-only Leader code.
2. Name failed tool/model, exact symptom, completed/remaining tracks and affected candidates. Reconcile cumulative spend and reserve. Never read private tool state.
3. Auto Mode uses a supported session-only pivot with one-line notice and Autonomous Decisions record; no config edits. Preserve trust, scope, sandbox, review, ownership and current-turn authorization. Unsettled/unsupported work hands off.
4. Outside Auto offer: switch engine/model (explicit session-only versus persistent choice); native isolated continuation; pause/handoff; or user repair then retry. Required independent review permits only qualified replacement or pause. No restart loops.

If a model name is rejected, verified `cli-default` (except OpenCode) or peer flagship may help; verify effective model/effort first. Codex still skips user config. All review roles retain strict flagship high/xhigh qualification, coverage and independence. Low-risk work still needs Leader review and passing tests.

Recovery has three contexts: normal single-origin loads its sole active protocol; post-outage independent native work loads native execution while prior origin remains frozen; original-origin resettlement uses a separate original protocol context. Headers contain re-authorization reminders only, never persisted turn grants. No fallback grants downloads, registration, remote writes, credentials or permission expansion.
