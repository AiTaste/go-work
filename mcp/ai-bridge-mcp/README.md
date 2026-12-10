# ai-bridge-mcp

Zero-dependency (Python 3.9+ standard library only; **POSIX / macOS / Linux** — requires `fcntl`, `os.killpg`, `ps`, and Git >= 2.30) stdio JSON-RPC 2.0 MCP server that bridges **5 mainstream CLI coding agents** across **owned isolated Git worktrees** with detached async workers, process-group cleanup, cross-model review, and a live terminal dashboard.

## Supported Engines, Isolation Tiers & Default Models

### Tier 1 — OS-Sandboxed & Sealed Configs (Enabled by Default)
| Engine (`--mode`) | CLI Binary | Default Model | Default Effort | Isolation Enforcement |
|---|---|---|---|---|
| **`codex`** | `codex` | `gpt-6.1-sol` | `high` | `--ignore-user-config --ignore-rules --ephemeral`, `-s read-only` / `-s workspace-write` (**offline by default**; opt in to `sandbox_workspace_write.network_access=true` via `AI_BRIDGE_CODEX_WRITE_NETWORK=1` only when needed for local loopback tests—note this also permits outbound network inside the Codex sandbox), prompt via stdin; native review runs via `codex exec ... review` so sealed config flags apply |
| **`claude`** (Claude Code) | `claude` | `claude-opus-5-5` | `high` | `--strict-mcp-config --disable-slash-commands --no-session-persistence --permission-prompts none`, prompt via stdin; read-only uses `--restricted --settings '{"disableAllHooks":true}' --tools Read,Glob,Grep --permission-mode dontAsk`; write uses `--setting-sources "" --permission-mode acceptEdits` plus `--settings '{"disableAllHooks":true,"sandbox":{"enabled":true,"failIfUnavailable":true,"allowUnsandboxedCommands":false,"autoAllowBashIfSandboxed":true}}'` (OS shell sandbox is distinct from built-in file tool permissions) |

### Tier 1.5 — OS-Sandboxed with Unsealed Workspace/User Hooks (Trusted Repos Only)
| Engine (`--mode`) | CLI Binary | Default Model | Default Effort | Security Boundary & Honest Caveats |
|---|---|---|---|---|
| **`agy`** (Antigravity) | `agy` | `gemini-4-neon-high` | `high` | Passes `--sandbox --disable-slash-commands --log-file /dev/null` and session `--settings` (`allowNonWorkspaceAccess: false`, `enableTerminalSandbox: true`, `permissions.deny`: `mcp(*)`, `execute_url(*)`, `read_url(*)`, plus `write_file(*)` & `command(*)` on read-only). **Important boundary**: `agy` does not currently provide a CLI flag to seal workspace `.agents/hooks.json` or user/plugin hooks/rules, and `--settings` enforcement has not been live-model verified here—do **not** rely on `agy_ask`/`agy_review` as a hook-sealed boundary on untrusted repositories. |

### Tier 2 — App-Policy / Profile-Gated Engines (Fail-Closed by Default)
| Engine (`--mode`) | CLI Binary | Default Model | Default Effort | Security Boundary & Opt-In |
|---|---|---|---|---|
| **`opencode`** (OpenCode) | `opencode` | `anthropic/claude-opus-5-5` | `high` | `effort` maps to `#variant` (`provider/model#effort`). **Fail-closed by default for BOTH read-only and write**: upstream OpenCode v2.1.x merges inherited agent permissions after top-level rules and does not clear inherited MCP servers, and shell execution has no OS kernel filesystem sandbox. Opt in explicitly with `AI_BRIDGE_ALLOW_OPENCODE_APP_POLICY=1` for read-only (`--agent plan` + top-level & agent deny rules in `OPENCODE_CONFIG_CONTENT`) and `AI_BRIDGE_ALLOW_UNSANDBOXED_WRITE=1` for write. |
| **`deepseek`** (DeepSeek Harness) | `dsh` / `deepseekharness` | `deepseek-flash-max` | `high` | Upstream `dsh --profile headless` defaults to `workspace-write`, persists sessions, and has no CLI `--model` flag. **Fail-closed by default**: requires explicit verified `AI_BRIDGE_DEEPSEEK_READONLY_PROFILE` (for `ask`/`review`) and `AI_BRIDGE_DEEPSEEK_WRITE_PROFILE` (for `task`/`task_start`); passes `DEEPSEEK_MODEL` / `DEEPSEEK_EFFORT` in env. |

## Quick Setup

### Prerequisites
- macOS or Linux (POSIX), Python >= 3.9, Git >= 2.30
- Installed & authenticated CLI(s) for the engine(s) you enable

### Register as an MCP Server

```bash
# 1. Clone a pinned release once (if you only ran `npx skills add AiTaste/go-work`):
git clone --branch v1.2.0 --depth 1 https://github.com/AiTaste/go-work.git "$HOME/.local/share/go-work"

# 2. Expose Tier 1 sealed OS-sandboxed engines:
python3 "$HOME/.local/share/go-work/mcp/ai-bridge-mcp/server.py" --mode codex,claude

# Expose Tier 1 + Tier 1.5 (includes agy for trusted repos):
python3 "$HOME/.local/share/go-work/mcp/ai-bridge-mcp/server.py" --mode codex,claude,agy

# Expose all 5 engines (Tier 2 write/profile guards stay fail-closed unless opted in):
python3 "$HOME/.local/share/go-work/mcp/ai-bridge-mcp/server.py" --mode all

# Or register specific bridges (native --env / -e flags):
agy mcp add ai-codex -- python3 "$HOME/.local/share/go-work/mcp/ai-bridge-mcp/server.py" --mode codex
# If your project's Worker tests need loopback sockets (e.g. Go net.Listen 127.0.0.1, Playwright),
# opt in explicitly (note: Codex's sandbox flag also permits outbound network):
agy mcp add --env AI_BRIDGE_CODEX_WRITE_NETWORK=1 ai-codex -- python3 "$HOME/.local/share/go-work/mcp/ai-bridge-mcp/server.py" --mode codex
codex mcp add ai-agy -- python3 "$HOME/.local/share/go-work/mcp/ai-bridge-mcp/server.py" --mode agy
claude mcp add ai-codex -- python3 "$HOME/.local/share/go-work/mcp/ai-bridge-mcp/server.py" --mode codex
```

### Exposed Tools (Per Enabled Engine `<e>`)

- **Async detached tasks (preferred)**: `<e>_task_start` (supports optional `allowed_paths` for automatic out-of-scope edit detection), `<e>_task_status` (`wait_sec=0..30`, returns `candidate_digest`, `changed_files`, and `scope_ok`/`out_of_scope_files`), `<e>_task_cancel`
- **Independent read-only review**: `<e>_review` (`uncommitted`, `base`, or `commit` + optional `instructions` and optional `expected_digest`; binds review receipts to `candidate_digest` and invalidates on mid-review mutation)
- **Read-only Q&A**: `<e>_ask`
- **Synchronous worktree task**: `<e>_task` (supports optional `allowed_paths` and returns `candidate_digest` + scope verification)
- **Owned cleanup**: `worktree_cleanup` (plus `codex_worktree_cleanup` compatibility alias when `codex` is enabled)

### Optional Environment Variables

| Variable | Purpose | Default |
|---|---|---|
| `AI_BRIDGE_<ENGINE>_BIN` | Explicit path to CLI executable or wrapper script | Auto-discovered on `PATH` |
| `AI_BRIDGE_<ENGINE>_MODEL` | Default model override | Table above |
| `AI_BRIDGE_<ENGINE>_EFFORT` | Default effort (`low`/`medium`/`high`/`xhigh`) | `high` |
| `AI_BRIDGE_WORKTREE_ROOT` | Parent directory for owned worktrees (must be ignored if inside repo, or under UID-owned tmp root) | `<repo>/local/worktrees.noindex` if ignored, else `<tmp>/ai-bridge-worktrees-<uid>` |
| `AI_BRIDGE_STATE_DIR` | Private state/logs/manifests directory (`0700`, UID-owned, no symlinks) | `~/.local/state/ai-bridge-mcp` |
| `AI_BRIDGE_PATH` | Explicit `PATH` used for CLI binary discovery and child subprocesses | Inherited `PATH` |
| `AI_BRIDGE_CODEX_WRITE_NETWORK` | Set to `1` to enable `sandbox_workspace_write.network_access=true` on Codex write tasks (for loopback tests; also enables outbound network in Codex's sandbox) | Unset (offline sandbox) |
| `AI_BRIDGE_MAX_CONCURRENT_JOBS` | Atomic global cap on active/unsettled detached jobs (`1..32`, guarded by dispatch flock) | `8` |
| `AI_BRIDGE_REQUIRED_PROCESS` | Optional process name verified via `pgrep -x` before launch | Unset (disabled) |
| `AI_BRIDGE_ALLOW_OPENCODE_APP_POLICY` | Set to `1` to opt into `opencode` read-only (`ask`/`review`) app-policy mode | Unset (refused) |
| `AI_BRIDGE_ALLOW_UNSANDBOXED_WRITE` | Set to `1` to opt into `opencode` write tasks | Unset (refused) |
| `AI_BRIDGE_DEEPSEEK_READONLY_PROFILE` / `AI_BRIDGE_DEEPSEEK_WRITE_PROFILE` | Verified `dsh` profiles for read-only / write runs | Unset (refused) |

## Live Dashboard

```bash
# Install `ai-bridge-watch` command once (ensure ~/.local/bin is in PATH):
mkdir -p "$HOME/.local/bin"
ln -sf "$HOME/.local/share/go-work/mcp/ai-bridge-mcp/watch.py" "$HOME/.local/bin/ai-bridge-watch"
chmod +x "$HOME/.local/share/go-work/mcp/ai-bridge-mcp/watch.py"

# Run live dashboard (or snapshot once):
ai-bridge-watch
ai-bridge-watch --once
```

## Security & Privacy Boundaries (Honest Scope)

- **Recursion prevention**: `AI_BRIDGE_DEPTH >= 1` refuses execution before creating worktrees or spawning processes.
- **Owned worktree lifecycle & hardened Git/PATH execution**: UID-owned `0700` roots with pre-resolve intermediate symlink & `..` traversal checks, safe `ai-bridge/` branch validation, fail-closed `0600` ownership manifests (`in_use` before launch → `active` only after confirmed process-group exit, else `unsettled` blocking cleanup), minimal allowlisted Git environment (`GIT_CONFIG_NOSYSTEM=1`, `GIT_CONFIG_GLOBAL=/dev/null`, `GIT_ALLOW_PROTOCOL=`) + static & dynamic CLI config overrides neutralizing hooks, `fsmonitor`, SSH/askPass, external diff/merge drivers, and repository/included `filter.<name>.(smudge|clean|process)` commands, absolute-only `PATH` sanitization (dropping `.`/relative/empty entries), and **cleanup refusal while any synchronous or async task holds the worktree lease or any job/subprocess group is `running` / `unsettled`**.
- **Scope & digest boundaries**: `candidate_digest` (SHA-256 over binary worktree/index diffs + `dir_fd`/`O_NOFOLLOW`-anchored untracked files) and `allowed_paths` verification intentionally fail closed on `--assume-unchanged` / `--skip-worktree` (including sparse-checkout `S` flags), untracked nested Git repositories, and modified or populated `160000` gitlink/submodule directories (clean, uninitialized empty submodule directories in fresh worktrees pass normally).
- **Lifecycle semantics (Sync vs Detached)**:
  - **Synchronous calls (`ask`, `review`, `task`)** settle their subprocess group (`SIGTERM` → 3s → `SIGKILL`) on timeout, cancellation, MCP EOF, or SIGTERM; synchronous worktree tasks (`*_task`) also hold a shared worktree `flock` lease during execution (blocking concurrent `worktree_cleanup`).
  - **Detached async jobs (`*_task_start`)** hand off prompts to the detached worker via an immediately unlinked anonymous `0600` file descriptor inherited as `stdin` (zero named-file residue even on `SIGKILL`, and no pipe-buffer deadlock under the global dispatch lock), settle BOTH supervisor and any already-spawned independent CLI process group on launch failure (keeping the job `unsettled` and blocking cleanup unless all processes are confirmed dead), intentionally survive MCP client EOF, reserve concurrency slots atomically via a dispatch lock, and are settled by their timeout or explicit `*_task_cancel`. If a background supervisor dies unexpectedly, `cli_group_state()` classifies the CLI process group into three states: **`dead`** (no live members or leader PID reused with mismatched birth identity — never signaled), **`owned`** (exact leader identity match or live UID-owned descendant carrying this job's `AI_BRIDGE_JOB_ID` in its real kernel environment via `/proc/<pid>/environ` on Linux or `sysctl KERN_PROCARGS2` `envp` on macOS, never `argv` — marked `unsettled`, blocking cleanup until `*_task_cancel` settles the group via `SIGTERM` → `SIGKILL`), or **`unknown`** (missing birth identity on a live group, unverifiable members, or `ps` failure — stays `unsettled`, blocking BOTH automatic signals and cleanup).
- **Metadata & CLI-storage boundary**:
  - Bridge logs (`~/.local/state/ai-bridge-mcp/logs/`, `0700`/`0600`) store safe metadata only. Default job titles are neutral (`<engine>-task-<id>`), and process identity records store only UID, PGID, and birth timestamp (`ps -o stat=,uid=,pgid=,lstart=`, never argv/prompts). Detached job final summaries (bounded to 8,000 chars) are persisted separately in `0600` `<job_id>.result.json` receipts. `jobs.start()` maintains a bounded `recent.json` index (latest 64 job IDs) so `watch.py` reads the index directly without scanning the jobs directory (falling back to directory scan and parsing at most 64 JSON receipts only for unindexed legacy state directories).
  - `codex` and `claude` pass prompts over `stdin` and disable session persistence (`--ephemeral` / `--no-session-persistence`). Upstream CLIs that take prompt via argv (`agy`, `opencode`, `dsh`) or persist their own local session history follow their respective CLI storage behavior; `HOME` is still passed so CLIs can read their own auth stores.

## Run Unit Tests

```bash
PYTHONDONTWRITEBYTECODE=1 python3 -m unittest discover -s mcp/ai-bridge-mcp -p 'test_*.py' -v
```
