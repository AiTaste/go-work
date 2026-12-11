# Setup, Config & Runtime Fallback

Read this reference on first run (no `~/.config/go-work/config.json`), when Mode A MCP tools are missing or outdated, or when a Worker/reviewer/bridge hits a runtime outage.

## 1. Config Schema (`~/.config/go-work/config.json`)

Persist per-machine defaults once; optional per-project overrides live in VCS-ignored `local/go-work.json`. Repo files may tighten rules but never relax user-level security invariants (SKILL.md).

```json
{
  "mode": "auto",
  "leader_model": "gemini-4-neon-high",
  "worker_model": "gpt-6.1-sol",
  "worker_reasoning": "high",
  "worker_timeout_sec": 1680,
  "default_call_cap": 15,
  "mcp_bridge": "none",
  "svn_isolation": "auto",
  "host_integrator": "auto",
  "max_landing_cycles": "auto",
  "max_premerge_retries": 2
}
```

### Numeric Bounds & Validation

Validate after merging project overrides. Missing keys use defaults; invalid types or out-of-range values fall back to the default with a warning naming the key and fallback (never silently clamp):

| Key | Allowed | Default |
|---|---|---|
| `worker_timeout_sec` | `60..1800` | `1680` |
| `default_call_cap` | `1..100` | `15` |
| `max_landing_cycles` | `"auto"` or `1..33` | `"auto"` = `max(1, call_cap // 3)` |
| `max_premerge_retries` | `0..10` | `2` |

### Key Semantics

- `mode`: `"auto"` (detect MCP vs native), `"mcp"` (Mode A), or `"native"` (Mode B).
- `mcp_bridge`: `"none"`, or `"ai-codex"` / `"ai-claude"` / `"ai-agy"` / `"ai-opencode"` / `"ai-deepseek"`.
- `svn_isolation`: `"auto"`, `"zfs-clone"`, `"btrfs-snapshot"`, `"reflink-clone"`, `"single-wc"`, or `"sparse"`.
- `host_integrator` *(user-level security setting; repo files may never override `"manual"` or grant external/push rights)*:
  - `"auto"` *(default; alias `"subagent"`)*: delegate local post-GO landing/verify to 1 isolated native subagent when available, else emit Block 2.
  - `"mcp-full"` *(opt-in)*: delegate via `<engine>_land_full_access` only when user-configured **and** the bridge was registered with `AI_BRIDGE_ALLOW_FULL_ACCESS=1`; otherwise behave as `"auto"`.
  - `"manual"`: always emit Block 2 for manual Host landing.
  - On untrusted repos, all non-manual values wait for explicit session confirmation before running repo code on the host.
- `max_landing_cycles`: `"auto"` derives `max(1, call_cap // 3)` (`15→5`, `20→6`, `25→8`, `30→10`) from the confirmed startup cap (AFK derives from AFK cap or `default_call_cap`); explicit integer `1..33` overrides. Increments only on `run_kind: landing` + `landing_status: landed`.
- `max_premerge_retries`: per-batch cap on `blocked` + `block_cause: candidate` (accounting: [host-integrator.md](./host-integrator.md) §5).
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
     - **Pair two AI tools across models** *(current AI plans/reviews, paired CLI codes in isolated worktrees; I install/register the bridge and dashboard, then you restart once)* → `mode: "mcp"` + chosen bridge.
  2. **Preferred models**: 2–3 options from the Flagship Presets above for planning/review (`leader_model`) and coding (`worker_model`, `worker_reasoning: "high"`). Add one short note that Other/Write-in supports custom wrappers, sandbox network opt-in, another model, or `cli-default` (CLI's own default model; not supported on OpenCode).
- Silently fill remaining defaults (`worker_timeout_sec: 1680`, `default_call_cap: 15`, `svn_isolation: "auto"`, `host_integrator: "auto"`, `max_landing_cycles: "auto"`, `max_premerge_retries: 2`). Ask SVN isolation only in an SVN repo.
- Save `~/.config/go-work/config.json`. If cross-model pairing was chosen and bridge tools are unloaded, confirm once before modifying host MCP config, then run §3 below so the user only restarts once.

## 3. Guided `ai-bridge-mcp`, `ai-bridge-watch` & `ai-bridge-wait` Setup

Requires POSIX (macOS/Linux), Python >= 3.9, Git >= 2.30 recommended (Git >= 2.20 supported for core worktrees). Run only after explicit user approval.

1. **Inspect existing registration first**: run `<host> mcp list` (`agy`, `codex`, `claude`, or `opencode`). If the chosen bridge points to a `server.py`, verify its actual checkout and capabilities before requesting any restart:
   - **Standard path** (`$HOME/.local/share/go-work`): check `git -C "$HOME/.local/share/go-work" describe --tags --exact-match HEAD` == `v1.5.0`, confirm `server.py` exposes `<engine>_review_start` and `candidate_inspect` (inspect source/schema without invoking an engine), `wait.py` exists, and both `ai-bridge-watch` / `ai-bridge-wait` symlinks resolve to this checkout's executables.
   - **Already current at `v1.5.0`** with all capabilities/links → skip install/registration, run Step 6 self-checks, then request **one** restart if tools are missing. Still missing after a confirmed restart → report an MCP load failure with evidence; never loop install/restart.
   - **Older standard checkout (`v1.3.x`/`v1.4.x`)** → run Step 2's confirmed clean-tree upgrade, then Step 5 and Step 6, then **one** restart. Missing capabilities or broken links on a current tag are setup defects: repair only with approval or report, never loop restarts.
   - **Custom registered path** → report the exact path and ask whether to upgrade it or re-register the standard path; never silently overwrite, reset, or repoint it. Apply the same clean-tree, capability, and self-check gates to any approved custom upgrade.
2. **Install or upgrade pinned `v1.5.0` checkout** *(default `$HOME/.local/share/go-work`; never point MCP config at a temporary project clone unless explicitly asked)*:
   - Missing `server.py`:
     ```bash
     git clone --branch v1.5.0 --depth 1 https://github.com/AiTaste/go-work.git "$HOME/.local/share/go-work"
     ```
   - Older standard checkout: confirm upgrade **once**, verify `git -C "$HOME/.local/share/go-work" status --short` is empty (if dirty, stop and report edits—never stash/reset/discard), then:
     ```bash
     git -C "$HOME/.local/share/go-work" fetch --tags --depth 1 origin tag v1.5.0 && git -C "$HOME/.local/share/go-work" checkout --detach v1.5.0
     ```
     Preserve an existing valid registration and run Steps 5–6 before requesting one restart. Unknown/untagged checkouts or occupied paths require diagnosis and user choice.
3. **Detect target CLI & `PATH`**: locate target CLI (`codex`/`claude`/`agy`/`opencode`/`dsh`) and runtime (e.g., `node`). If outside `/usr/bin:/bin:/usr/sbin:/sbin`, pass `--env AI_BRIDGE_PATH="<detected_dirs>:/usr/bin:/bin:/usr/sbin:/sbin"`. Add optional env vars only when user-requested:
   - Wrapper script: `--env AI_BRIDGE_<ENGINE>_BIN="/path/to/wrapper"`
   - Required daemon: `--env AI_BRIDGE_REQUIRED_PROCESS="<name>"`
   - Codex write loopback/network *(OFF by default; only when user confirms tests need loopback sockets like `127.0.0.1` HTTP/RPC/Playwright; warn it also enables outbound network in Codex's sandbox)*: `--env AI_BRIDGE_CODEX_WRITE_NETWORK=1`
4. **Register MCP bridge** *(on untrusted repos, prefer Tier-1 `codex` / `claude` bridges)*:
   - **Antigravity (`agy`)** *(flags before `<name>`, `--` before `python3`)*:
     `agy mcp add [--env KEY=VAL ...] ai-codex -- python3 "$HOME/.local/share/go-work/mcp/ai-bridge-mcp/server.py" --mode codex`
   - **Codex (`codex`)**:
     `codex mcp add [--env KEY=VAL ...] ai-agy -- python3 "$HOME/.local/share/go-work/mcp/ai-bridge-mcp/server.py" --mode agy`
   - **Claude Code (`claude`)** *(`--scope user` persists across repos; `-e` after `<name>`)*:
     `claude mcp add --scope user ai-codex [-e KEY=VAL ...] -- python3 "$HOME/.local/share/go-work/mcp/ai-bridge-mcp/server.py" --mode codex`
   - **OpenCode 2.5.1 (`opencode`)**: run `opencode mcp add --global`, name server `ai-codex`, select local/stdio, enter expanded `python3 "$HOME/.local/share/go-work/mcp/ai-bridge-mcp/server.py" --mode codex` and env vars.
   - **Other hosts**: back up MCP config and add stdio entry if path is known; else show minimal JSON/TOML snippet.
5. **Install `ai-bridge-watch` & `ai-bridge-wait`**:
   ```bash
   mkdir -p "$HOME/.local/bin"
   chmod +x "$HOME/.local/share/go-work/mcp/ai-bridge-mcp/watch.py" "$HOME/.local/share/go-work/mcp/ai-bridge-mcp/wait.py"
   ln -sf "$HOME/.local/share/go-work/mcp/ai-bridge-mcp/watch.py" "$HOME/.local/bin/ai-bridge-watch"
   ln -sf "$HOME/.local/share/go-work/mcp/ai-bridge-mcp/wait.py" "$HOME/.local/bin/ai-bridge-wait"
   ```
   Mention `$HOME/.local/bin` missing from `$PATH` in one line only if absent.
6. **Self-check (read-only)**:
   - Host `mcp list` shows expected bridge & `server.py` path; `python3 "$HOME/.local/share/go-work/mcp/ai-bridge-mcp/server.py" --help` exits 0.
   - Both symlinks resolve to the `v1.5.0` executables; `ai-bridge-watch --once --color never` and `ai-bridge-wait --help` exit 0. *(Watch defaults: brief 20 rows, `-d/--detail` 6 rows; live keys: `b` brief, `d` detail, `Tab`/`Space` toggle, `a` all history, `n<digits><Enter>` row limit, `q` quit.)*
   - `git --version` meets guidance and `git worktree list` succeeds in a Git repo; exact tag `v1.5.0`, `<engine>_review_start`, `candidate_inspect`, and `wait.py` verified.
   - Report concise summary (path, tag, commit SHA). Request **one** restart only if tools need loading and record it in handoff; self-check failure blocks restart until diagnosed. Show manual commands only when shell is unavailable or automation fails.

## 4. Runtime Failure & Human-Confirmed Fallback

Trigger immediately when a Worker CLI, model, MCP bridge, or native subagent fails from infrastructure/account causes (**quota exhausted**, **sustained rate limit**, **auth expired**, **model unavailable**, **MCP disconnected/crashed**, **required process missing**):

1. **Stop & preserve**: halt new dispatches and retry loops; never silently downgrade (e.g., read-only Leader editing code, swapping weaker models, or faking review). Settle/check in-flight tracks and keep all worktree edits intact.
2. **Report plainly**: name failed tool/model/bridge, exact symptom, finished tracks, and remaining tracks.
3. **Ask via interactive selector UI** *(AFK sessions always take Option 3 without asking and note the failure atop Block 1)*:
   - **Option 1 — Switch Worker engine/model**: specify session-only vs permanent `config.json` update. If the model name itself is rejected, offer `model: "cli-default"` (CLI picks its own default; Codex still skips user `config.toml`; unsupported on OpenCode; persistent via `worker_model: "cli-default"` or `AI_BRIDGE_<ENGINE>_MODEL=cli-default` + restart).
   - **Option 2 — Native single-tool execution (this session only)**: run remaining tracks in isolated Git worktrees / SVN workspaces directly without editing `config.json`.
   - **Option 3 — Pause & hand off**: run Step 4 review on completed tracks, refresh Table 4, and emit closeout blocks.
   - **Option 4 — Fix & retry**: pause while the user restores auth/quota/MCP, then retry.
4. **Independent review outage**: ask to **(a)** switch review engine/subagent, **(b)** accept Leader-only review logged as an unverified boundary, or **(c)** pause until the reviewer returns.
