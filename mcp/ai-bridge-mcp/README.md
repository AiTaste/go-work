# ai-bridge-mcp

[![Release](https://img.shields.io/badge/release-v2.2.0-blue)](../../CHANGELOG.md)

[What's New in v2.2.0](#whats-new-in-v220) · [Quick Setup](#quick-setup) · [Isolation](#untrusted-repositories)

## What's New in `v2.2.0`

On POSIX and Windows, AGY and OpenCode now take prompts over `stdin` for reads, writes and full-access runs. AGY requires `--no-server` and `stream-json` in both directions. The bridge supplies review diffs to Claude, AGY and OpenCode without granting shell access. Missing mandatory evidence or serialized input over 512 KiB stops the review before CLI launch.

| CLI | Worker | Primary & Delta Review | Milestone Final | Ask | Landing & Blind Verify |
|---|---|---|---|---|---|
| `codex` | OS sandbox | Native read-only | Native review | Read-only | Opt-in |
| `claude` | Shell sandbox | Bridge evidence | Bridge evidence | Read, Glob, Grep | Opt-in |
| `agy` | Sandbox + progress directory | Bridge evidence | Bridge evidence | Bounded static search in Git | Opt-in |
| `opencode` | Tier 2 opt-in, unsandboxed | Bridge evidence, opt-in | Bridge evidence, opt-in | App policy, opt-in | Opt-in |

Use only sealed `codex` or `claude` read-only runs for untrusted repositories and external PRs. AGY cannot seal workspace or user hooks. OpenCode can inherit agent and MCP settings, and `opencode_write` gets no `progress_dir`. Landing and Blind Verify require explicit full-access authorization on trusted repositories. Independent reviewers still need flagship high/xhigh models. `deepseek` remains outside this four-CLI matrix.

**Upgrading to v2.2.0** — Approve and land pending candidates reviewed by `claude`, `agy` or `opencode` before upgrading, or run a fresh `primary` review afterward. For these engines, binding a `GO` or `dismissed_contrived` decision and validating ancestry back to Primary require `review_evidence_mode='materialized_v1'`. All legacy receipts remain readable, legacy `NO-GO` still blocks approval, and Codex binding is unchanged.

This zero-dependency stdio JSON-RPC 2.0 MCP server connects **5 mainstream CLI coding agents** to isolated Git worktrees. It supports detached workers, process-tree cleanup, cross-model review and a live terminal dashboard. It runs on macOS, Linux (POSIX), and native Windows (no WSL2) using only the Python 3.9+ standard library, including `ctypes` for Win32 calls.

## Supported Engines, Isolation Tiers & Default Models

### Tier 1 — OS-Sandboxed & Sealed Configs (Enabled by Default)
| Engine (`--mode`) | CLI Binary | Default Model | Default Effort | Isolation Enforcement |
|---|---|---|---|---|
| **`codex`** | `codex` | `gpt-6.1-sol` | `high` | `--ignore-user-config --ignore-rules --ephemeral`, `-s read-only` / `-s workspace-write` (on Windows, all sandboxed `read-only` and `workspace-write` runs also pass `-c windows.sandbox="unelevated"` since `--ignore-user-config` ignores user config; keep repos and `AI_BRIDGE_WORKTREE_ROOT` outside `%LOCALAPPDATA%`/`%TEMP%` because Codex's Windows sandbox refuses writable roots there—either ignore `local/` in the repo or set a dedicated operator-owned `AI_BRIDGE_WORKTREE_ROOT` outside `%LOCALAPPDATA%`/`%TEMP%`; **offline by default**; opt in to `sandbox_workspace_write.network_access=true` via `AI_BRIDGE_CODEX_WRITE_NETWORK=1` only when needed for local loopback tests—note this also permits outbound network inside the Codex sandbox), prompt via stdin; structured detached reviews run read-only `codex exec` (`-s read-only`) and standalone `codex_review_exec` uses `codex exec ... review`, both under sealed config flags |
| **`claude`** (Claude Code) | `claude` | `claude-opus-5-5` | `high` | `--strict-mcp-config --disable-slash-commands --no-session-persistence --permission-prompts none`, prompt via stdin; read-only uses `--restricted --settings '{"disableAllHooks":true}' --tools Read,Glob,Grep --permission-mode dontAsk`; write uses `--setting-sources "" --permission-mode acceptEdits` plus `--settings '{"disableAllHooks":true,"sandbox":{"enabled":true,"failIfUnavailable":true,"allowUnsandboxedCommands":false,"autoAllowBashIfSandboxed":true}}'` (OS shell sandbox is distinct from built-in file tool permissions) |

### Tier 1.5 — OS-Sandboxed with Unsealed Workspace/User Hooks (Trusted Repos Only)
| Engine (`--mode`) | CLI Binary | Default Model | Default Effort | Security Boundary & Honest Caveats |
|---|---|---|---|---|
| **`agy`** (Antigravity) | `agy` | `gemini-4-neon-high` | `high` | Passes `--sandbox --disable-slash-commands` with `--log-file` set to `os.devnull` (`/dev/null` on POSIX, `nul` on Windows) and session `--settings` (`allowNonWorkspaceAccess: false`, `enableTerminalSandbox: true`, `permissions.deny`: `mcp(*)`, `execute_url(*)`, `read_url(*)`, plus `write_file(*)` & `command(*)` on read-only). **Important boundary**: `agy` does not currently provide a CLI flag to seal workspace `.agents/hooks.json` or user/plugin hooks/rules, and `--settings` enforcement has not been live-model verified here—do **not** rely on `agy_read` as a hook-sealed boundary on untrusted repositories. |

### Tier 2 — App-Policy / Profile-Gated Engines (Fail-Closed by Default)
| Engine (`--mode`) | CLI Binary | Default Model | Default Effort | Security Boundary & Opt-In |
|---|---|---|---|---|
| **`opencode`** (OpenCode) | `opencode` | `anthropic/claude-opus-5-5` | `high` | `effort` maps to `#variant` (`provider/model#effort`). **Fail-closed by default for BOTH read-only and write**: upstream OpenCode v2.1.x merges inherited agent permissions after top-level rules and does not clear inherited MCP servers, and shell execution has no OS kernel filesystem sandbox. Opt in explicitly with `AI_BRIDGE_ALLOW_OPENCODE_APP_POLICY=1` for read-only (`--agent plan` + top-level & agent deny rules in `OPENCODE_CONFIG_CONTENT`) and `AI_BRIDGE_ALLOW_UNSANDBOXED_WRITE=1` for write. |
| **`deepseek`** (DeepSeek Harness) | `dsh` / `deepseekharness` | `deepseek-flash-max` | `high` | Upstream `dsh --profile headless` defaults to `workspace-write`, persists sessions, and has no CLI `--model` flag. **Fail-closed by default**: requires explicit verified `AI_BRIDGE_DEEPSEEK_READONLY_PROFILE` (for `ask`/`review`) and `AI_BRIDGE_DEEPSEEK_WRITE_PROFILE` (for `deepseek_write`); passes `DEEPSEEK_MODEL` / `DEEPSEEK_EFFORT` in env. |

OpenCode read-only permissions enforce `external_directory: 'deny'` fail closed; never relax this boundary by default. For cross-repo reviews, embed non-sensitive excerpts/hashes inside `cwd` or delegate to an authorized reviewer/Leader, and log unverified external refs.

Routine execution recommends at least `gpt-6.1-sol medium`; qualified medium needs no warning, while built-in default remains `gpt-6.1-sol high`. Primary/Delta/Milestone Final Independent Reviewers strictly require flagship high/xhigh with no downgrade.

**Strong-model recommendation** — For the Leader and Final or Independent Reviewers, use a flagship reasoning model such as `gpt-6.1-sol` at `high` or `xhigh` effort. The [Skill's model checks](../../skills/go-work/references/setup.md#strong-model-requirement--weak-model-warning) warn about weak models and low effort before dispatch.

## Quick Setup

### Prerequisites
- macOS, Linux (POSIX), or native Windows (no WSL2) with Python >= 3.9. Use Git for Windows and the `py -3` launcher on Windows. Git >= 2.30 recommended; Git >= 2.20 supported for core worktrees.
- Installed & authenticated CLI(s) for the engine(s) you enable
- Claude Code sandboxed writes on Linux require `bwrap` (Bubblewrap) and `socat` on the CLI's `PATH`. Missing or failed sandbox dependencies fail closed with `error_kind=sandbox-unavailable`; install the prerequisites rather than disabling sandbox enforcement.

### Register as an MCP Server

Step 1 — These commands pin the `v2.2.0` release commit `1ab8abb65967fadf14e2380b7c37d0823e18ebcd`. Only the unpinned instructions in the tag require exporting `GO_WORK_SHA` in Bash or zsh, or setting `$env:GO_WORK_SHA` in PowerShell, from an independent trusted source. Each script checks the tag against that SHA before checkout. Choose the fresh install or upgrade block for [POSIX](#macos-and-linux-posix) or [Windows](#windows-powershell-install-upgrade-shims--registration).

**From `v2.1.x` / `v2.0.x`.** [Settle pending reviews](#whats-new-in-v220) before switching versions. Stop dispatch, drain jobs and settle pending releases. Stop the server and helpers, keep the existing `state/v2` directory and follow steps 3–4 below. If upgrading directly from pre-`v2.1.4` with `AI_BRIDGE_ALLOW_FULL_ACCESS=1`, `--mode both` newly exposes `agy_land_full_access` and `--mode all` additionally exposes `opencode_land_full_access`—recheck your `--mode` and Host engine selection before restarting. Before rolling back to `v2.1.0`/`v2.1.1`, settle pending approvals bound to bracketless all-zero `GO` reviews. To downgrade from `v2.2.0`/`v2.1.x` back to `v2.0.2`, restore a preserved separate `v2.0.2`-compatible state directory (draining alone is insufficient because `v2.0.2` rejects non-adjacent delta receipts and `v2.1.x+` review contract echoes).

**Breaking upgrade from `state/v1.11` to `state/v2`.** Never run v1.11 and v2 concurrently on the same repository. Their separate state directories cannot coordinate active jobs or leases.

1. Stop dispatch. Use the running bridge with its `v1.11` state to drain jobs and child processes, settle all leases and pending lock or approval releases, and resolve outstanding unmerged candidates. If any status is unknown or unresolved, pause the upgrade. Preserve worktrees, branches, snapshot refs and receipts. Never force cleanup to pass this check.
2. Stop the old server, clients, watch and wait. Preserve the old installation and state separately. The new bridge starts with empty state under `ai-bridge-mcp/v2` by default. With a custom `AI_BRIDGE_STATE_DIR`, choose a fresh private base. The bridge appends `v2` and never imports older records.
3. Upgrade the clean checkout below. Replace the Bridge, Skill (including references), watch, wait and all callers together from the same verified release. Update any copied scripts, prompts and integrations. The upgrade blocks update the checkout and the watch and wait commands only. Replace separately installed Skill copies and caller configurations before restarting.
4. Check the registered path, permissions and environment. Use the same default or explicit state directory for the server, watch, wait and doctor. Check both the server configuration and the shells running those utilities. Restart the bridge server and client sessions. Recheck [live schemas](#exposed-tools-per-enabled-engine-e) via `tools/list` before resuming work. Reject mixed versions in either direction. For rollback, drain again and restore the matching components with their own state. Restart the bridge server process so it reloads that previous code and repeat the live checks.

#### macOS and Linux (POSIX)

Fresh install in Bash or zsh (pinned to `v2.2.0` commit `1ab8abb65967fadf14e2380b7c37d0823e18ebcd`).

```bash
( set -euo pipefail
  EXPECTED_SHA="1ab8abb65967fadf14e2380b7c37d0823e18ebcd"
  test "${#EXPECTED_SHA}" -eq 40
  test -z "${EXPECTED_SHA//[0123456789abcdef]/}"
  git clone --no-checkout --branch v2.2.0 --depth 1 https://github.com/AiTaste/go-work.git "$HOME/.local/share/go-work"
  test "$(git -C "$HOME/.local/share/go-work" rev-parse 'v2.2.0^{commit}')" = "$EXPECTED_SHA"
  git -C "$HOME/.local/share/go-work" checkout --detach "$EXPECTED_SHA"
  mkdir -p "$HOME/.local/bin"
  chmod +x "$HOME/.local/share/go-work/mcp/ai-bridge-mcp/watch.py" "$HOME/.local/share/go-work/mcp/ai-bridge-mcp/wait.py"
  ln -sf "$HOME/.local/share/go-work/mcp/ai-bridge-mcp/watch.py" "$HOME/.local/bin/ai-bridge-watch"
  ln -sf "$HOME/.local/share/go-work/mcp/ai-bridge-mcp/wait.py" "$HOME/.local/bin/ai-bridge-wait"
)
```

To upgrade a clean checkout to `v2.2.0` (`1ab8abb65967fadf14e2380b7c37d0823e18ebcd`), run this block.

```bash
( set -euo pipefail
  EXPECTED_SHA="1ab8abb65967fadf14e2380b7c37d0823e18ebcd"
  test "${#EXPECTED_SHA}" -eq 40
  test -z "${EXPECTED_SHA//[0123456789abcdef]/}"
  dirty="$(git -C "$HOME/.local/share/go-work" status --short)"
  test -z "$dirty"
  git -C "$HOME/.local/share/go-work" fetch --tags --depth 1 origin tag v2.2.0
  test "$(git -C "$HOME/.local/share/go-work" rev-parse 'v2.2.0^{commit}')" = "$EXPECTED_SHA"
  git -C "$HOME/.local/share/go-work" checkout --detach "$EXPECTED_SHA"
  mkdir -p "$HOME/.local/bin"
  chmod +x "$HOME/.local/share/go-work/mcp/ai-bridge-mcp/watch.py" "$HOME/.local/share/go-work/mcp/ai-bridge-mcp/wait.py"
  ln -sf "$HOME/.local/share/go-work/mcp/ai-bridge-mcp/watch.py" "$HOME/.local/bin/ai-bridge-watch"
  ln -sf "$HOME/.local/share/go-work/mcp/ai-bridge-mcp/wait.py" "$HOME/.local/bin/ai-bridge-wait"
)
```

Step 2 — **Only after Step 1 exits 0**, pick the single command matching your host CLI to register or run the bridge (pass `AI_BRIDGE_PATH` if the CLI or `node` live outside `/usr/bin:/bin`; put `~/.local/bin` on `PATH` for `ai-bridge-watch`/`ai-bridge-wait`). All fences below omit `#` comments so they paste cleanly into default interactive `zsh` as well as `bash`.

Register Codex bridge in Antigravity (`agy`):

```bash
agy mcp add ai-codex -- python3 "$HOME/.local/share/go-work/mcp/ai-bridge-mcp/server.py" --mode codex
```

Register Codex bridge in Antigravity with loopback socket opt-in (for Worker tests such as Go `net.Listen 127.0.0.1` or Playwright; note that Codex's sandbox flag also permits outbound network):

```bash
agy mcp add --env AI_BRIDGE_CODEX_WRITE_NETWORK=1 ai-codex -- python3 "$HOME/.local/share/go-work/mcp/ai-bridge-mcp/server.py" --mode codex
```

Register AGY bridge in Codex CLI:

```bash
codex mcp add ai-agy -- python3 "$HOME/.local/share/go-work/mcp/ai-bridge-mcp/server.py" --mode agy
```

Register Codex bridge in Claude Code (user scope):

```bash
claude mcp add --scope user ai-codex -- python3 "$HOME/.local/share/go-work/mcp/ai-bridge-mcp/server.py" --mode codex
```

Register Codex bridge in OpenCode 2.5.1 (non-interactive global registration; interactive mode requires `--wizard`):

```bash
opencode mcp add --global ai-codex -- python3 "$HOME/.local/share/go-work/mcp/ai-bridge-mcp/server.py" --mode codex
```

Or invoke the stdio server directly in custom MCP configs — Tier 1 sealed OS-sandboxed engines (`codex,claude`):

```bash
python3 "$HOME/.local/share/go-work/mcp/ai-bridge-mcp/server.py" --mode codex,claude
```

Tier 1 + Tier 1.5 (includes `agy` for trusted repositories):

```bash
python3 "$HOME/.local/share/go-work/mcp/ai-bridge-mcp/server.py" --mode codex,claude,agy
```

All 5 engines (Tier 2 write/profile guards stay fail-closed unless explicitly opted in):

```bash
python3 "$HOME/.local/share/go-work/mcp/ai-bridge-mcp/server.py" --mode all
```

#### Windows (PowerShell) Install, Upgrade, Shims & Registration

**Step 1 — Fresh install.** Pins the `v2.2.0` release commit `1ab8abb65967fadf14e2380b7c37d0823e18ebcd`. This creates two relocatable shims and excludes only those generated files in the local clone so future upgrades can check for a clean tree.

```powershell
& {
    $ErrorActionPreference = 'Stop'
    $expectedSha = '1ab8abb65967fadf14e2380b7c37d0823e18ebcd'
    if ($expectedSha -cnotmatch '\A[0-9a-f]{40}\z') { throw 'Invalid pinned v2.2.0 release commit SHA' }
    if (-not $env:LOCALAPPDATA) { throw 'LOCALAPPDATA is required' }
    $repo = "$env:LOCALAPPDATA\go-work"
    git clone -c core.autocrlf=false --no-checkout --branch v2.2.0 --depth 1 https://github.com/AiTaste/go-work.git "$env:LOCALAPPDATA\go-work"
    if ($LASTEXITCODE -ne 0) { throw 'Clone failed' }
    $actualSha = git -C $repo rev-parse 'v2.2.0^{commit}'
    if ($LASTEXITCODE -ne 0 -or $actualSha -cne $expectedSha) { throw 'Release SHA mismatch' }
    git -C $repo -c core.autocrlf=false checkout --detach $expectedSha
    if ($LASTEXITCODE -ne 0) { throw 'Checkout failed' }
    [void][IO.Directory]::CreateDirectory("$repo\.git\info")
    $exclude = "$repo\.git\info\exclude"
    foreach ($rule in '/bin/ai-bridge-wait.cmd', '/bin/ai-bridge-watch.cmd') {
        if (-not (Test-Path -LiteralPath $exclude) -or (Get-Content -LiteralPath $exclude) -cnotcontains $rule) {
            Add-Content -LiteralPath $exclude -Encoding Ascii -Value '', $rule
        }
    }
    $bin = "$env:LOCALAPPDATA\go-work\bin"
    [void][IO.Directory]::CreateDirectory($bin)
    Set-Content -LiteralPath "$bin\ai-bridge-wait.cmd" -Encoding Ascii -Value '@py -3 "%~dp0..\mcp\ai-bridge-mcp\wait.py" %*'
    Set-Content -LiteralPath "$bin\ai-bridge-watch.cmd" -Encoding Ascii -Value '@py -3 "%~dp0..\mcp\ai-bridge-mcp\watch.py" %*'
}
```

**Step 1 — Upgrade.** Pins the `v2.2.0` release commit `1ab8abb65967fadf14e2380b7c37d0823e18ebcd`. The script stops if Git cannot confirm a clean checkout and refreshes both shims after verification.

```powershell
& {
    $ErrorActionPreference = 'Stop'
    $expectedSha = '1ab8abb65967fadf14e2380b7c37d0823e18ebcd'
    if ($expectedSha -cnotmatch '\A[0-9a-f]{40}\z') { throw 'Invalid pinned v2.2.0 release commit SHA' }
    if (-not $env:LOCALAPPDATA) { throw 'LOCALAPPDATA is required' }
    $repo = "$env:LOCALAPPDATA\go-work"
    if (-not (Test-Path -LiteralPath "$repo\.git" -PathType Container)) { throw 'Missing go-work checkout' }
    $dirty = git -C $repo status --short
    if ($LASTEXITCODE -ne 0 -or $dirty) { throw 'A clean checkout is required' }
    git -C $repo fetch --tags --depth 1 origin tag v2.2.0
    if ($LASTEXITCODE -ne 0) { throw 'Fetch failed' }
    $actualSha = git -C $repo rev-parse 'v2.2.0^{commit}'
    if ($LASTEXITCODE -ne 0 -or $actualSha -cne $expectedSha) { throw 'Release SHA mismatch' }
    git -C $repo -c core.autocrlf=false checkout --detach $expectedSha
    if ($LASTEXITCODE -ne 0) { throw 'Checkout failed' }
    [void][IO.Directory]::CreateDirectory("$repo\.git\info")
    $exclude = "$repo\.git\info\exclude"
    foreach ($rule in '/bin/ai-bridge-wait.cmd', '/bin/ai-bridge-watch.cmd') {
        if (-not (Test-Path -LiteralPath $exclude) -or (Get-Content -LiteralPath $exclude) -cnotcontains $rule) {
            Add-Content -LiteralPath $exclude -Encoding Ascii -Value '', $rule
        }
    }
    $bin = "$env:LOCALAPPDATA\go-work\bin"
    [void][IO.Directory]::CreateDirectory($bin)
    Set-Content -LiteralPath "$bin\ai-bridge-wait.cmd" -Encoding Ascii -Value '@py -3 "%~dp0..\mcp\ai-bridge-mcp\wait.py" %*'
    Set-Content -LiteralPath "$bin\ai-bridge-watch.cmd" -Encoding Ascii -Value '@py -3 "%~dp0..\mcp\ai-bridge-mcp\watch.py" %*'
}
```

**Step 2 — Registration.** After a successful install, choose one command. On upgrade, retain an existing registration only after verifying its path, permissions and new state directory.

Standard Codex registration in Antigravity

```powershell
agy mcp add ai-codex -- py -3 "$env:LOCALAPPDATA\go-work\mcp\ai-bridge-mcp\server.py" --mode codex
```

[Full-access opt-in](#optional-full-access-host-landing-dangerous-off-by-default) for trusted hosts and repositories only. This enables unsandboxed landing and verification.

```powershell
agy mcp add --env AI_BRIDGE_ALLOW_FULL_ACCESS=1 ai-codex -- py -3 "$env:LOCALAPPDATA\go-work\mcp\ai-bridge-mcp\server.py" --mode codex
```

Add `"$env:LOCALAPPDATA\go-work\bin"` to your user `PATH` and restart your AI session once. Use `;` (Windows `os.pathsep`) between absolute directories in `PATH` or `AI_BRIDGE_PATH`. Set `AI_BRIDGE_<ENGINE>_BIN` to an absolute path for a custom `.cmd` or `.bat` wrapper. See [wrapper contracts](#custom-cli-wrapper-contracts) for argument restrictions.

### Exposed Tools (Per Enabled Engine `<e>`)

The [4 Core Ledgers + Optional Tier-R Hosts](../../skills/go-work/references/handoff-and-tables.md) guide explains where to save bridge receipts. Keep dispatches, review digests and outcomes in the ignored handoff. Bind milestone evidence in the local criteria file. Use one repo-wide Regression Matrix (`docs/REGRESSION-MATRIX.md` or ignored `local/regression-matrix.md`). Verify leaves the matrix unchanged and queues updates in the handoff. Saved Tier-R Hosts permissions never authorize `mcp-full` `authorized_actions`. Require explicit user authorization this turn.

Check `serverInfo.version` for `2.2.0` and compare the live `tools/list` schemas with the table below. Each single-engine registration exposes nine standard tools, four per engine and five shared across engines. Confirm `workspace_status.lock_owner_token`, `candidate_inspect.since_snapshot`, `worktree_prepare_patch.allowed_paths`, all three `worktree_seal_patch.action` values and `worktree_cleanup.merged_only`.

- `<engine>_read` requires `kind` (both `ask` and `review` must be available) and `cwd`. Check `prompt` for ask and `review_mode` (`primary` or `delta`), `instructions`, `expected_digest`, `uncommitted`, `base`, `commit` and `since_snapshot` for review.
- `<engine>_write` requires `prompt` and `repo_path`. Check `base_ref`, `branch_name`, `worktree_root`, `keep_worktree`, `allowed_paths`, `resume_worktree`, `expected_digest`, `allow_extra_rework` and `extra_rework_reason`. Both start tools support `model`, `reasoning_effort` (Codex) or `effort` (other engines), `title` and `timeout_sec`.
- `<engine>_status` requires `job_id` and accepts `wait_sec`. `<engine>_cancel` requires `job_id` and accepts `graceful` and `drain_sec`.
- Only for `mcp-full`, require `AI_BRIDGE_ALLOW_FULL_ACCESS=1` and check the enabled `codex_land_full_access`, `claude_land_full_access`, `agy_land_full_access` or `opencode_land_full_access` schema for `repo_path`, `prompt`, `run_kind`, `candidate_worktrees`, `expected_digests`, `required_actions` and `authorized_actions`. Check that `require_managed_lock` and `auto_cleanup_merged` are optional booleans defaulting to `false`. Check both action arrays for the same required action names, including `remote-read` and `credentialed` for authenticated reads. Declare every need, pass `[]` for local-only work and require explicit user grants this turn for external actions. Landing also requires `candidate_approve` with `repo_path`, `worktree_path`, `expected_digest` and `note`. Check the optional `review_job_id`, `docs_only_exempt` and `triage_overrides` fields. Verify uses no approvals or candidates.

Reject mismatches in both directions (new caller with old server or old caller with new server). If any required schema is missing or incompatible, stop before dispatch. No aliases, field stripping or silent fallback.

#### Model calls and job control

Each enabled engine exposes exactly four ordinary tools. Substitute its name for `<e>` or `<engine>`, for example `codex_read` and `codex_status`. The five shared tools run without a model. Full-access tools are separate and gated.

- **Read** with `<e>_read(kind="ask", cwd=..., prompt=...)` for a question or `<e>_read(kind="review", cwd=..., instructions=..., expected_digest=...)` for a review. Neither creates a worktree. Review binds a receipt to `candidate_digest` and invalidates it on mid-review mutation. Concurrent read-only reviews (including `since_snapshot`) may share the same idle candidate worktree. Write tasks and exclusive leases still block reviews.
- **Write** with `<e>_write` for a fresh isolated Git worktree or an eligible resume. Pass `allowed_paths` to detect out-of-scope edits.
- **Observe or stop** with `<e>_status` or `<e>_cancel` on the engine that started the job. Cross-engine requests are rejected. Task results include `candidate_digest`, `changed_files` and, for scoped work, `scope_ok` and `out_of_scope_files`.

Every model call is detached. A successful start returns `{ok:true, job_id, engine, mode, status, wait_hint, ...}`. The mode is `ask`, `review`, `task`, `land` or `verify`. Start success confirms dispatch only. Use the [wait sequence](#zero-token-waiting--live-dashboard) for all five modes. In caller prompts, name the owning engine's status and cancel tools. For example, after `codex_read`, follow `wait_hint` with `ai-bridge-wait --job-id <id>`, then call `codex_status(job_id=<id>, wait_sec=0)`. To stop early, call `codex_cancel(job_id=<id>)`.

#### Shared tools and gated operations

- **Workspace check** — `workspace_status(repo_path, lock_owner_token=...)` returns a structured object whose `state` field is `"idle"`, `"busy"`, or `"unknown"` (alongside `branch`, `active_jobs`, `owned_worktrees`, `landing_lock_present`, optional `landing_lock_owned`, and `reasons`) without starting an engine or creating bridge state directories. It observes active and unsettled jobs (including reviews until their child process group exits), owned worktrees, and filesystem aliases (via device/inode identity). Only `state == "idle"` permits further direct-edit checks; fail closed on `busy`, `unknown`, missing, or error results. Before editing, verify target ownership and absence of pending candidates/jobs/Host mutex, acquire the landing lock with an atomic `owner` file containing `owner_token=<token>` (with optional metadata lines, or a single bare `<token>` line, using LF or CRLF line endings with stray CR rejected; `<token>` must match `[A-Za-z0-9._:@/+-]{1,256}` with no `=` or surrounding whitespace), and recheck under lock via `workspace_status(repo_path, lock_owner_token=<token>).state == "idle"`. Supplying `lock_owner_token` requires the landing lock to exist and match `<token>` byte-for-byte (missing/mismatched token yields top-level `state="busy"` only when no other check error takes precedence) while continuing to enforce every other busy/unknown guard.

  - When a lock is observed, `landing_lock_kind` describes the filesystem entry, `landing_lock_owner_valid` reports whether the owner token parses, and `landing_lock_owner_state` distinguishes `active_bridge_job`, `pending_release`, `external_valid`, `uncorrelated_bridge_claim`, `invalid_owner` and `malformed`. These observations grant no authority to release or remove a lock.
  - Inspect `landing_lock_job_id`, `landing_lock_engine` and `landing_lock_liveness` (`alive`, `dead_reapable`, `tampered` or `unknown`). Even `dead_reapable` is read-only evidence. Never remove a managed lock manually.
  - Invalid owner inside a lock directory gives `landing_lock_owner_state="invalid_owner"` and top-level `state="busy"`. A non-directory lock entry gives top-level `state="unknown"` with `malformed_landing_lock`. Other check errors take precedence as `state="unknown"`; every non-`idle` state blocks direct edits.
  - When `state == "unknown"`, `workspace_status` returns sanitized `blocking_items` (max 20, `blocking_items_truncated: true` when truncated, no secrets or raw exception text). Resolve the blockers before trying direct edits.
  - `candidate_inspect` and `workspace_status` ignore provably disjoint terminal job history from other repos (skipping `.result.json` validation for those disjoint terminal jobs, including missing or malformed results). Overlapping, unprovable or corrupt `<job_id>.json` records remain fail-closed. New jobs carry a validated `repo_hash` derived from the normalized repository path (read jobs use `cwd`). The bounded `by-repo` index is advisory. Flat receipts remain authoritative for ownership, and the detached-job quota is global.
  - **Same-repo siblings.** Only read-only `candidate_inspect` may skip a missing, unreadable or inconsistent result for a settled task or review when valid job metadata proves that only the repository root overlaps. A settled landing also qualifies when `worktree_path` is the matching `repo_path` placeholder and the job lists explicit, disjoint candidates. When present, `run_kind` and `full_access` must be `landing` and `true` respectively.
    All actual worktree, working directory, ownership and candidate paths must be provably disjoint from the inspected tree, including ancestors and aliases. Conflicting result paths, uncertain identities, invalid job metadata, pending recovery, active or unsettled jobs and verify runs never qualify. `workspace_status`, approval and `worktree_cleanup` keep their existing checks. Successful inspection cannot establish workspace idleness or authorize cleanup. If unsafe history still blocks inspection, use the fixed reason labels (for example, `invalid_pair` or `invalid_paths`) to diagnose it. Preserve unresolved work.
  - Read-only `workspace_status` may skip an orphaned `state='active'` manifest only with all five disappearance proofs below (read-only status checks manifests, Git refs, and job activity without taking leases). It never repairs state.

- **Read-only candidate inspection.** `candidate_inspect(repo_path, worktree_path, since_snapshot=..., list_offset=..., list_limit=...)` runs without a model or full-access opt-in. It checks ownership, repository, branch, job inactivity and recursion depth. Inspection can observe a persisted `patching` lease and returns its `patch_id` for recovery.
  - Inspection creates no state or temporary directories, disposable Git indexes, lease files or metadata logs. It takes shared read-only leases on existing candidate lease files (POSIX `flock` or Win32 `LockFileEx`) and never reconciles or signals unrelated jobs.
  - Results include identity, base/HEAD, both digests, `resume_count`, manifest scope when present and current changed, out-of-scope, delta and ignored inventories with exact counts and `*_truncated` flags. The `rework_cap_warning` threshold defaults to two resumes or uses a positive `AI_BRIDGE_REWORK_CAP`.
  - Omit both pagination arguments for the first 200 file paths and 20 ignored entries. An explicit zero-based `list_offset` without `list_limit` defaults to 200 for both. Set `list_limit` to 1..1000 to change the page size. `since_snapshot` accepts a manifest-owned ref and paginates `delta_files` from that snapshot to the current worktree. Historical inventories cannot be reconstructed after subsequent resumes.
  - With `since_snapshot`, inspection derives two read-only fields and persists neither. `delta_untracked_files` is the currently untracked subset of the **current** `delta_files` page (`[]` if empty). `delta_untracked_count` counts those paths across the **full reporting delta** (`0` if none). A page can be empty of untracked paths even when the total is positive. Advance by delta pages, never by the number of untracked entries.
- **Leader patches** — `worktree_prepare_patch` and `worktree_seal_patch` manage an exclusive [patch lease](#leader-patch-lease) without launching a Worker.
- **Owned cleanup** — `worktree_cleanup`. See [merged worktree cleanup](#merged-worktree-cleanup).
- **Full-access host landing/verification (DANGEROUS, off by default; `codex`, `claude`, `agy`, `opencode`)**: `candidate_approve` (landing only) + `<e>_land_full_access` — exposed **only** when the MCP server is registered with `AI_BRIDGE_ALLOW_FULL_ACCESS=1`. See [Optional Full-Access Host Landing](#optional-full-access-host-landing-dangerous-off-by-default).

Scope violations block GO and full-access approval/landing. The Leader can still run a read-only review to diagnose them. Check `scope_ok` and, where applicable, `resume_scope_ok` before granting GO.

`candidate_digest` identifies an exact snapshot, including HEAD, index state, and bound raw-content bytes. For `base` and `uncommitted` scopes, `content_digest` detects working-tree raw byte/mode drifts relative to the resolved base SHA directly (bypassing `core.autocrlf`, `.gitattributes` text normalization, and Git stat cache; raw tracked-file verification is bounded by default at 512 MiB / 50,000 tracked files separately from the 128 MiB changed/new content digest budget) and hashes final changed files: paths, deletion markers, raw file bytes and executable bit, and, on POSIX, symlink targets (never their referents). With the same base, `content_digest` stays identical when unchanged raw bytes move from uncommitted to staged to committed; use `base` inspection after a commit to preserve that base. Commit-only review keeps its existing digest fields. Stats and review verify both digests before/after and invalidate on mutation; review reports `content_digest_before` / `content_digest_after` for content changes.

Stats, task receipts, and inspection also return `ignored_new_entries` (sorted, deduplicated, collapsed ignored directories; capped at 20 by default when unpaginated, or paginated via `list_offset`/`list_limit` in `candidate_inspect` where explicit `list_offset` defaults to 200 entries) and `ignored_new_count` (the full entry count). These are visibility hints: ignored files are outside the content digest. POSIX forces executable-bit detection even with `core.fileMode=false`. On Windows, Git runs with `core.autocrlf=false` and digest comparisons use `core.fileMode=false` with executable bits from Git index modes (default `100644` for new files). This keeps digests stable across Git configuration changes while preserving raw line-ending edits and staged mode changes. Content inspection rejects symlink parents, nested Git repositories, FIFOs and other special files; replacing a tracked file with a directory records the original as deleted and hashes each new child separately.

Windows worktree scans permit ignored local-drive NTFS directory junctions such as a shared `node_modules` only after verifying `IO_REPARSE_TAG_MOUNT_POINT` and a `\??\<Drive>:\...` target, skipping the junction target while rejecting symlinks, volume mount points, UNC targets and tracked or unignored junctions.

On Windows, digest, raw-manifest and snapshot scans prune an ordinary ignored subdirectory only after verifying that it is a non-reparse directory outside the protected path set, matching its exact-case path in `git check-ignore` output and rechecking that it is still non-reparse. Two-phase `worktree_cleanup` traverses ordinary ignored directories without pruning to find nested junctions and reject nested `.git` entries or unsupported reparse points. Cleanup validates the tree and records removal intent before unbinding junctions by handle. It refuses to unbind read-only junctions and leaves shared targets untouched.

On Windows, the bridge and native helper pass `-c core.longpaths=true` to Git to prevent path truncation during checkout and index operations. Third-party CLIs and Win32 APIs can still impose `MAX_PATH` limits.

### Leader Patch Lease

1. Call `worktree_prepare_patch` with `repo_path` and an explicit `allowed_paths` scope. Omit `worktree_path` for a new candidate. For a resume, provide `worktree_path`, `expected_digest` and `expected_resume_count`. Include `expected_latest_snapshot_oid` only when the count is positive. Omit creation options on resume.
2. Keep the returned `patch_token` private. While the persisted lease is open, the bridge blocks competing writes, reviews, approval and cleanup. Edit only the leased worktree. Use `worktree_seal_patch` with both paths and the token to `seal` a scoped patch or `abandon` the lease. Abandonment can remove an unchanged fresh allocation. Check whether the worktree was preserved.
3. For an orphaned lease, first confirm the editor has stopped. Use `candidate_inspect` to obtain the current `patch_id` and `candidate_digest`. Call `worktree_seal_patch` with `action="recover"`, both paths, `expected_patch_id`, `expected_digest` and a printable `recovery_reason` (1..500 characters). Omit the token. Recovery preserves the candidate. Check both scope results and obtain independent review before approval.

### Merged Worktree Cleanup

Follow the [local Host rules](../../skills/go-work/references/host-local.md#1-local-landing-discipline) for landing and verify.

- A native or human Host at `AI_BRIDGE_DEPTH=0` calls MCP `worktree_cleanup(repo_path, worktree_path, branch_name, merged_only=True)` under the landing lock.
- The `mcp-full` Host at `AI_BRIDGE_DEPTH=1` has no MCP access. It leaves clean, already-merged bridge worktrees intact and never reconstructs internal bridge digests, touches private bridge state files or calls bridge tools recursively.
- For reviewed uncommitted edits at the original `base_sha` with an initially clean index and safe rollback, the Host commits only the reviewed paths and content on the candidate branch under the landing lock at merge time. The Host uses native Git to verify that the commit’s sole parent is the original `base_sha`, the committed tree and diff match the exact reviewed paths and working-tree content, and the candidate working tree is clean. Only then does the Host run `git merge --no-ff`. For staged changes, mixed commits and local edits, or uncertain rollback, use an integration copy on the original base and preserve the original candidate. A dirty original leaves cleanup pending with `candidate_dirty`.
- For a managed landing, opt in with `auto_cleanup_merged=true` (default `false`, forbidden for verify). The bridge supervisor checks the landed receipt, audit, branch and lock, then persists `landing_confirmed` before removal. Under the managed lock and each candidate’s lease, the supervisor independently verifies `content_digest`, working-tree cleanliness and merged ancestry. Ignored files or failed checks can leave candidates pending.
- Read `cleanup_status` separately. `complete` means cleanup finished, `pending` identifies remaining work, `skipped` indicates cleanup was off, and `prohibited` means the safety conditions failed. Reconcile status after a crash. Recovery preserves the confirmed landing without replaying removal or reopening approvals.
- For remaining candidates, verify settlement and `landing_status: landed`. If the lock was managed, confirm its release. Resolve any blockers before the depth-0 Leader reacquires the landing lock and calls `worktree_cleanup(..., merged_only=True)`. Record the outcome in the handoff.

On all platforms `worktree.cleanup()` holds `dispatch_locked()` through removal. Only the supervisor can exclude its own landing job during managed cleanup. Public callers cannot pass `exclude_job_id`. Active or unsettled landing and verify jobs block external cleanup, including for disjoint siblings. Wait for pending recovery, release or rollback before retrying.

The tool checks ownership, merged ancestry and a clean tree, rejecting `assume-unchanged` and `skip-worktree`. Snapshot cleanup is limited to manifest-owned `snapshot_refs`. The `snapshot_oids` mapping binds refs to expected object IDs so a moved ref cannot be treated as the reviewed snapshot. Preserve mismatches for investigation. Never delete the entire snapshot namespace. Merged removal uses non-force Git operations.

For an orphaned `state='active'` manifest, check ownership and all five disappearance proofs before treating the candidate as gone.

1. The worktree path is absent, including any symlink at that path.
2. Git has no worktree registration for it.
3. The candidate branch ref is absent.
4. No owned snapshot refs still exist in Git — neither manifest-listed refs (direct or symbolic, even if `snapshot_oids` is missing) nor unlisted refs under `refs/ai-bridge-snap/<snapshot_key>/`.
5. No active or unsettled job (including a review) targets the candidate (explicit `worktree_cleanup` additionally serializes under dispatch and exclusive candidate leases and checks live process-group state).

If any proof is missing or uncertain, preserve the record for investigation. With all five proofs, explicit `worktree_cleanup` with `merged_only=false` reconciles the vanished candidate's manifest to `removed` and removes its `.checkout` sidecar. With `merged_only=true`, cleanup fails closed when the branch is absent because merged ancestry cannot be verified. Never edit private bridge state by hand.

### Tool Parameters & v2.2.0 Micro-Rework

All tools reject unknown arguments and validate nested arrays and objects recursively. Input directories `repo_path`, `cwd`, `worktree_path`, and `resume_worktree` must already exist and be absolute (except `worktree_cleanup` when reconciling an orphaned vanished `state='active'` manifest). `worktree_root` must be absolute but is created privately (`0700` on POSIX) if absent, subject to the existing ownership/placement checks. POSIX paths use lossless JSON-safe serialization (`non-utf8:hex:...` for non-UTF-8 paths); `allowed_paths` scope matching uses strict raw bytes, never lossy replacement decoding. Detached receipts never slice inside an individual path entry; when bounded by producer item caps (200 paths / 20 ignored) or the aggregate serialized-byte budget, whole entries are omitted with explicit `<field>_truncated: true` indicators while preserving exact `*_count` totals (including `allowed_paths_count` / `resume_allowed_paths_count` when scope lists exceed byte limits), and `candidate_inspect(..., since_snapshot=..., list_offset=..., list_limit=...)` provides complete lossless pagination over every current candidate inventory (plus `delta_files` from an owned `since_snapshot` to the current worktree state; it does not reconstruct earlier historical receipts after subsequent resumes). Engine calls accept `model` and `reasoning_effort` (Codex) or `effort` (other engines), using the configured engine defaults above; effort values are `low`/`medium`/`high`/`xhigh`. Timeout values below are positive seconds. The table shows shipped limits. Check live schemas and the [operator limits](#operator-limits) before dispatch.

| Tool | Required parameters | Optional parameters and defaults |
|---|---|---|
| `<e>_read` (ask) | `kind="ask"`, `cwd`, `prompt` | `model`, effort key, `title`, `timeout_sec=300` async (max 900) |
| `<e>_read` (review) | `kind="review"`, `cwd` | `model`, effort key, `title`, `instructions`, `review_mode` (`primary` or `delta`), `expected_digest`, at most one of `base`, `commit` (7..40 hex SHA), `uncommitted`, `since_snapshot` (default scope is uncommitted unless primary review selects the original candidate base), `timeout_sec=1200` async (max 1800) |
| `<e>_write` | `prompt`, `repo_path` | `model`, effort key, `title`, `base_ref="HEAD"`, `branch_name`, `worktree_root`, `keep_worktree=true`, `allowed_paths` (1..256 repo-relative prefixes), `resume_worktree`, `expected_digest`, `allow_extra_rework=false`, `extra_rework_reason` (1..500 chars, required only with `allow_extra_rework=true`), `timeout_sec=3600` async (max 7200) |
| `<e>_status` | `job_id` | `wait_sec=0` (0..120) |
| `<e>_cancel` | `job_id` | `graceful=false`, `drain_sec=30` (0..120) |
| `workspace_status` | `repo_path` | `lock_owner_token` (optional owner token for under-lock recheck) |
| `candidate_inspect` | `repo_path`, `worktree_path` | `since_snapshot`, `list_offset` (0-based; explicit `0` defaults to 200 entries), `list_limit` (1..1000) |
| `worktree_prepare_patch` | `repo_path` | `allowed_paths`, `base_ref`, `branch_name`, `worktree_root`, `worktree_path`, `expected_digest`, `expected_resume_count`, `expected_latest_snapshot_oid`, `allow_extra_rework`, `extra_rework_reason` |
| `worktree_seal_patch` | `repo_path`, `worktree_path` | `action` (`seal` by default, `abandon` or `recover`), `patch_token`, `expected_patch_id`, `expected_digest`, `recovery_reason` |
| `worktree_cleanup` | `repo_path`, `worktree_path`, `branch_name` | `merged_only=false`; see [merged worktree cleanup](#merged-worktree-cleanup) for `true` |
| `candidate_approve` | `repo_path`, `worktree_path`, `expected_digest`, `note` | `review_job_id`, `docs_only_exempt=false`, `triage_overrides` (up to 32). Full-access opt-in only. Note 1..1000 characters |
| `<e>_land_full_access` | `prompt`, `repo_path` | `model`, effort key; `run_kind="landing"`, `require_managed_lock=false`, `auto_cleanup_merged=false`, `candidate_worktrees`, `expected_digests`, `authorized_actions=[]`, `required_actions` (pass `[]` for local-only work), `title`, `timeout_sec=3600` (max 7200); Codex/Claude/AGY/OpenCode + full-access opt-in only |

`prompt` is 1..131072 characters; review `instructions` at most 131072; `title` is 1..200. `expected_digest` is `sha256:` plus 64 lowercase hex digits. `job_id` is a 32-character lowercase hex identifier. The workflow explicitly passes its configured Worker timeout (default 3600s, matching `<e>_write`'s 3600s default).

**Read validation.** The `<e>_read` schema is flat. The server checks fields by presence before dispatch, tolerating only the harmless explicit default `uncommitted=false`. Always specify `kind` and `cwd`. Ask requires a nonblank `prompt` and rejects active review fields (`uncommitted=true`, `base`, `commit`, `since_snapshot`, `review_mode`, `instructions`, `expected_digest`). Review rejects `prompt` and more than one active scope (`uncommitted=true`, `base`, `commit`, `since_snapshot`), while ignoring an explicit `uncommitted=false`. Omit unused fields by default. Preflight includes OpenCode policy opt-ins, DeepSeek profile checks and applicable Windows prompt length limits. Validation failure stops dispatch.

**Ask results.** A non-Git directory is valid for read-only ask. Review requires a Git checkout. Successful terminal status includes `answer`, `answer_full_chars` (original character count) and `answer_truncated`. Clipping keeps the head and tail within 65536 characters and a separate serialized byte cap. Check the flag even for shorter answers. Ask returns no candidate or review fields and can never count as GO evidence. Blank output fails both ask and review even on CLI exit 0. Failure or cancellation clears the answer.

**Review evidence.** At the owned candidate root, `review_mode="primary"` covers the original base and forbids `since_snapshot`. A `delta` review requires `since_snapshot` and a chain of settled reviews back to a primary review covering the exact prior bytes. For standalone milestone Round 2 closure, verify ancestry and use `review_mode="primary"` with `base=<round1_sha>` and scoped closure instructions. End a structured review immediately after the standalone gate line. If the verdict is unknown, check for a missing, malformed or conflicting gate and for trailing text. Check the terminal verdict and coverage. Echoed instructions, truncated reports and unresolved blockers cannot establish GO.

**Shell-less reviews.** Outside the dispatch lock, the detached `review_worker` builds read-only evidence under shared leases for `base`, `since_snapshot`, `commit` and `uncommitted`. Delta covers raw worktree bytes, staged changes and commits separately. If the snapshot cannot be reconstructed exactly, rerun Primary. Codex uses native `-s read-only` review without this scan.

The 524,288-byte limit counts the complete UTF-8 stdin payload, including AGY NDJSON escaping. Incomplete or oversized mandatory evidence yields `status=failed`, `ok=false` and `review_verdict=unknown` without spilling to disk or setting `review_truncated`. Broken input pipes and explicit CLI overflow or input-truncation diagnostics also prevent GO.

AGY uses `--no-server --input-format stream-json --output-format stream-json -p=` without fallback. Only ordinary `agy_write` adds `--add-dir <progress_dir>` after validation. Auxiliary `agy_read` search stays inside `cwd`, skips credential paths and searches only tracked files for up to 3 seconds and 64 KiB within the remaining budget. Non-Git Ask skips search. The prompt-only `auxiliary_search_truncated=true` flag is advisory. OpenCode keeps `--standalone` and denies both `bash` and `external_directory` on reads.

**Concurrent landing.** A running job in a registered, bridge-owned nested worktree can overlap landing only when the bridge can verify its targets are isolated from the landing candidates. Apply the [A-01 isolation gate](../../skills/go-work/references/mode-a-bridge.md#rolling-dag-dispatch-and-long-tail-backfill) too. Prove that Host builds, tests, lint, packaging, inventory and cleanup exclude every sibling workspace and its mutable artifacts. Otherwise serialize the work.

During active landing, fresh `<e>_write` calls must provide the exact 40-hex `base_ref` matching the Host's pre-landing `base_sha`. Omitted values, `HEAD`, branches, abbreviated hashes and interim merge commits fail. Wait for unsettled landings to resolve. The bridge records `git_common_dir` so linked checkouts share the same landing and verify exclusion even if the original Host checkout disappears. For records with unverifiable repository identity, reconcile or cancel the named job first.

Primary review should cover closely related sibling variants in the same pass.

**P0/P1 micro-rework.** A Leader may review low-risk, reversible, well-tested repairs by a single isolated Worker. Require independent review and independent delta review for medium/high-risk work. Resume only an unmerged candidate for the same objective and within the original scope. A started resume resets approval even if the digest stays identical. Re-review the result and obtain a fresh approval before full-access landing.

Pass `resume_worktree` and `expected_digest` together to `<e>_write`. Resume requires an owned, idle candidate on its registered branch, an exact current digest, and no active/unsettled job; it takes an exclusive lease. Omit `base_ref`, `branch_name`, and `worktree_root`; `keep_worktree` must remain true. Omitted `allowed_paths` inherits the manifest; explicit scope cannot widen an existing restriction. A narrower `allowed_paths` enforces `resume_allowed_paths` only on incremental `delta_files` (working tree, index, and committed HEAD since pre-resume HEAD), reporting `delta_out_of_scope_files` / `delta_out_of_scope_count` and `resume_scope_ok`. Check `resume_scope_ok` for the incremental rework boundary. Under narrowed `resume_allowed_paths`, promoting unchanged pre-existing edits to the index or `HEAD` stays in scope even after a full-access landing rolls back, while actual out-of-scope edits (including reverted commits) still fail `resume_scope_ok`, and non-ancestor `HEAD` rewrites forfeit the commit-promotion exemption so any rewritten, amended or dropped commit touching paths outside `resume_allowed_paths` blocks approval. Unresolved narrowed-scope violations persist across subsequent resumes (narrowed or unrestricted) until offending bytes are restored; a passing full-scope check or a follow-up resume alone cannot clear a narrowed-scope violation. The immutable candidate-level `allowed_paths` remains authoritative for full `base_sha..worktree` inspection/approval, so valid initial-round edits outside the narrowed rework slice remain in scope. Resume preserves HEAD and the real index, capturing pre-resume working bytes via a disposable index into `refs/ai-bridge-snap/<key>/<sequence>` alongside `snapshot_oids` and `snapshot_heads`. Snapshot creation rejects symbolic refs (including dangling ones), uses `update-ref --no-deref` and a zero-OID expected-old guard to refuse overwrites; removal also checks symbolic refs and uses `--no-deref` with expected-OID verification.

Save returned `resumed`, `prior_digest`, `prior_content_digest`, `snapshot_ref`, `snapshot_sha` and `resume_count` (`candidate_inspect` always returns `resume_count`, defaulting to `0` on fresh candidates, while fresh task receipts omit `resume_count` and resumed task receipts return `resume_count >= 1`).

**Rework convergence.** From the second resume, `candidate_inspect` and terminal task results may report the following diagnostics. The bridge compares raw path bytes across at most five consecutive deltas, newest first.

- `previous_delta_files_count` counts paths in the preceding delta. `consecutive_same_file_resumes` measures how many recent deltas share at least one path. If `consecutive_same_file_resumes_capped` is true, the streak may extend beyond the window.
- `rework_hotspot_files` lists up to 20 shared paths for streaks of at least two. Check `rework_hotspot_files_truncated` for omissions under item or byte limits. At three or more, `rework_pingpong_warning` gives counts without filenames.

A failed scan can omit these fields on either path. Compare failure fingerprints and closed findings before deciding to resume. The diagnostics leave scope, approval and operator limits unchanged.

By default (`AI_BRIDGE_REWORK_CAP` unset or zero), `resume_count >= 2` produces an advisory `rework_cap_warning`. A positive cap warns at the limit and rejects further resumes before snapshot creation. An explicitly approved exception requires `allow_extra_rework=true` and a printable nonblank `extra_rework_reason` (1..500 characters, validated only). The override returns `extra_rework_override: true` and a warning.

Final task results add sorted `delta_files` (first 200) and full `delta_files_count`. Review only the correction via `<e>_read(kind="review", cwd=..., review_mode="delta", since_snapshot=<snapshot_ref>, expected_digest=<new candidate_digest>)`. `since_snapshot` cannot be combined with `base`, `commit`, or `uncommitted=true` (explicit `uncommitted=false` is ignored as a harmless default); snapshot format/type/SHA are revalidated before review. Owned incremental reviews bind the candidate digest to its original task base, while reviewing the snapshot delta. Mutations invalidate the review receipt. For snapshot removal follow [merged worktree cleanup](#merged-worktree-cleanup). An unused resume snapshot is rolled back atomically under `hold_ancestor_leases` → `locked(job_id)` when no CLI launched and groups are settled (including after reconciled pre-launch supervisor crashes), restoring the manifest's authoritative `resume_count` (failed task receipts can still retain their attempted snapshot/count metadata). Each snapshot commit embeds a unique per-attempt nonce so delayed stale reconciliation can never match or delete a newer retry's snapshot.

**Read-only snapshot coverage.** For `claude`, `agy` and `opencode`, the detached `review_worker` materializes complete inline evidence across all three layers (failing closed on unrecoverable bytes, sensitive credential paths, out-of-`cwd` edits, or >512 KiB serialized stdin). Native `codex_read` snapshot review prompts instead show separate JSON previews of changed and untracked paths (up to 50 entries and 4,096 bytes each). Treat paths as untrusted data. A plain diff can show a still-present untracked file as deleted and omit a new file. Check all three layers independently, even when a preview is empty.

1. Enumerate live non-ignored untracked files with NUL-safe handling. Compare the snapshot tree with working files for additions, edits, actual deletions, symlink targets, types and executable modes. Consult `^2:raw-manifest` when Git normalization could hide raw byte changes.
2. Compare the staged index with the snapshot's index parent (`^1`).
3. Compare committed changes with the recorded pre-resume HEAD.

Never stage files, change Git state or follow links outside the worktree. Report coverage gaps.

Both read kinds retain the selected model and effort and count against the detached job concurrency cap.

For detached review results, `review_truncated` flags omitted text and `review_full_chars` reports the original character count. A clipped report cannot establish full coverage. Recover the missing review or record a partial review and inspect the remaining scope.

**Review drift.** Changes to `candidate_digest` or `content_digest` during review fail the job with `candidate_mutated=true`, `ok=false` and MCP `isError=true`. Status withholds `review`. Re-inspect and review the new snapshot. A clean engine result with nonblank text may survive as `invalidated_review` in the private failed result and its validated status view. It is diagnostic only and never counts as GO evidence. `invalidated_review_full_chars` and `invalidated_review_truncated` report the original length and clipping under character and byte limits.

Cancellation, timeout, unsettled execution, engine failure, sandbox mismatch or an invalid job/result pair suppress the diagnostic. Logs, recent jobs, wait and watch omit it.

### Structured Heartbeat & Graceful Cancel

Detached CLI children receive `AI_BRIDGE_PROGRESS_FILE` and `AI_BRIDGE_PAUSE_FILE`. Cooperative scripts write JSON such as `{"stage":"native_tests","progress":50}` to the progress file. Reads accept only a regular file of at most 4096 bytes (4KB), opened with `O_NOFOLLOW`/`O_NONBLOCK`/`O_CLOEXEC` on POSIX or through a pinned directory with owner SID verification on Windows. `STAGE_RE` is `^[a-z0-9_:-]{1,40}$`; optional `progress` must be an integer `0..100` (booleans rejected). Invalid data is ignored. Status exposes `stage` and `stage_progress`.

`AI_BRIDGE_PROGRESS_FILE` points to `progress/<job_id>/progress.json` under the state root selected by `AI_BRIDGE_STATE_DIR` or its platform default. The private per-job directory (`0700` on POSIX) is separate from `jobs/`. Sandboxed write tasks (`codex_write` / `claude_write` / `agy_write`) receive a narrow `--add-dir` write grant for only that job's progress directory, never the state root or `jobs/`; read-only calls receive no such write grant. On Windows, the default state root is `%LOCALAPPDATA%\ai-bridge-mcp\v2` (fallback `~/AppData/Local/ai-bridge-mcp/v2`); operators who also want per-job progress directories outside `%LOCALAPPDATA%`/`%TEMP%` can set `AI_BRIDGE_STATE_DIR` to a dedicated private directory there too. The progress directory is automatically cleaned up on finish/reconcile. `AI_BRIDGE_PAUSE_FILE` stays at `jobs/<job_id>.pause`, outside the sandbox write scope, so a child cannot modify cancellation flags or job receipts through the progress grant.

`command_category` classifies the first executable into `test`, `build`, `lint`, `git`, `python`, `node`, `go`, `rust`, `shell`, or `other`; only this allowlisted category and `command_elapsed_sec` are exposed, with zero argument/path/command-text leakage from command telemetry. This does not redact arbitrary user-authored final summaries or stage names.

`<e>_cancel(job_id=..., graceful=True, drain_sec=N)` creates a no-follow regular pause flag (`0600` on POSIX) and sets `pause_requested`, allowing cooperative scripts/cleanup traps to drain for `N=0..120` seconds (default 30) before ownership-checked termination (SIGTERM → 3s → SIGKILL on POSIX, Job Object settlement on Windows). `graceful` defaults to false. Inspect `graceful_cancel` and `graceful_drained`; graceful draining is cooperative and does not guarantee successful work or remote cleanup. Identity uncertainty still refuses automatic signaling; wait for confirmed terminal settlement before touching workspaces. If a terminal job has pending rollback, both immediate and graceful cancel refresh the job view after recovery.

### Optional Environment Variables

Substitute `CODEX`, `AGY`, `CLAUDE`, `OPENCODE` or `DEEPSEEK` for `<ENGINE>` in each per-engine setting.

| Variable | Purpose | Default |
|---|---|---|
| `AI_BRIDGE_<ENGINE>_BIN` | Explicit path to CLI executable or wrapper script | Auto-discovered on `PATH` |
| `AI_BRIDGE_<ENGINE>_MODEL` | Default model override; `cli-default` passes no model flag so the CLI resolves its own default model (Codex still skips user `config.toml`; not supported for `opencode`, whose effort rides on the model name). The same value works as a per-call `model` | Table above |
| `AI_BRIDGE_<ENGINE>_EFFORT` | Default effort (`low`/`medium`/`high`/`xhigh`) | `high` |
| `AI_BRIDGE_WORKTREE_ROOT` | **Prefer a dedicated, validated external root for rolling concurrency.** Operator-configured parent directory for owned worktrees (must be ignored if inside the repo; dedicated external operator roots outside `%LOCALAPPDATA%`/`%TEMP%` are allowed after absolute, no user-symlink/reparse-point—POSIX top-level OS aliases remain permitted for subdirectories while shared/sticky/world-writable temp roots are refused—non-repo, and user-private ownership checks, and `worktree.create` tightens permissions/ACLs on that dedicated root and created subdirectories to user-private; tool-level `worktree_root` arguments remain restricted to repo-ignored paths, `uid_tmp_root`, or this configured root) | `<repo>/local/worktrees.noindex` if ignored, else `<tmp>/ai-bridge-worktrees-<id>` (UID or Windows SID) |
| `AI_BRIDGE_STATE_DIR` | Base directory for private state, logs and manifests under its `v2` child (POSIX UID and `0700`, Windows owner SID, no symlinks or junctions) | POSIX `~/.local/state/ai-bridge-mcp/v2`, Windows `%LOCALAPPDATA%\ai-bridge-mcp\v2` (fallback `~/AppData/Local/ai-bridge-mcp/v2`) |
| `AI_BRIDGE_PATH` | Operator-only **replacement PATH** for CLI discovery and child processes. Supply all trusted absolute tool directories, including system tools and any nvm, pyenv or PostgreSQL bins. Never source it from repo config. | Sanitized inherited `PATH`, then system fallback |
| `AI_BRIDGE_CODEX_WRITE_NETWORK` | Set to `1` to enable `sandbox_workspace_write.network_access=true` on Codex write tasks (for loopback tests; also enables outbound network in Codex's sandbox) | Unset (offline sandbox) |
| `AI_BRIDGE_RESOURCE_PROFILE` | Defaults for priority and build parallelism per slot. Choose `off`, `balanced` or `low-impact`. | `off` |
| `AI_BRIDGE_NICE` | ASCII decimal `0..19`. Positive values increase POSIX niceness by that amount or select Windows below-normal priority (preserving idle priority). | Unset (same as `0`) |
| `AI_BRIDGE_BUILD_JOBS` | ASCII decimal `1..1024`. Set a common job count for supported build tools in the engine environment. | Unset (no override) |
| `AI_BRIDGE_MAX_CONCURRENT_JOBS` | Atomic global cap on active/unsettled detached jobs (`1..32`, guarded by the dispatch lock) | `8` |
| `AI_BRIDGE_REQUIRED_PROCESS` | Literal process name matching `[A-Za-z0-9._-]{1,64}`. A leading `-` is refused. POSIX uses `pgrep -x --` with ERE escaping. Windows uses Win32 `CreateToolhelp32Snapshot` for an exact case-insensitive executable name match with optional `.exe` | Unset (disabled) |
| `AI_BRIDGE_ALLOW_OPENCODE_APP_POLICY` | Set to `1` to opt into `opencode` read-only (`ask`/`review`) app-policy mode | Unset (refused) |
| `AI_BRIDGE_OPENCODE_OMIT_STANDALONE` | Set to `1` only for wrappers that already inject `--standalone`; prefer the direct native `opencode` binary | Unset (off) |
| `AI_BRIDGE_ALLOW_UNSANDBOXED_WRITE` | Set to `1` to opt into ordinary `opencode_write` tasks (`opencode_land_full_access` requires only `AI_BRIDGE_ALLOW_FULL_ACCESS=1`) | Unset (refused) |
| `AI_BRIDGE_DEEPSEEK_READONLY_PROFILE` / `AI_BRIDGE_DEEPSEEK_WRITE_PROFILE` | Verified `dsh` profiles for read-only / write runs; 1–64 ASCII letters/digits/`.`/`_`/`-`, starting with a letter or digit. Write profiles are validated before worktree creation | Unset (refused) |
| `AI_BRIDGE_ALLOW_FULL_ACCESS` | Set to exactly `1` to expose the **no-sandbox** `<e>_land_full_access` tools (`codex`, `claude`, `agy`, `opencode`) | Unset (tool hidden and refused) |
| `AI_BRIDGE_FULL_ACCESS_PASS_ENV` | Comma-separated extra env var names forwarded to full-access runs only (uppercase names; `AI_BRIDGE_*` refused, and `OPENCODE_CONFIG_CONTENT` is refused for OpenCode Host runs). `SSH_AUTH_SOCK` / `SSH_AGENT_PID` are always forwarded when full access is on | Unset |

The table above lists operator settings and opt-in toggles. Internal per-job variables (`AI_BRIDGE_JOB_ID`, `AI_BRIDGE_DEPTH`, `AI_BRIDGE_PROGRESS_FILE`, `AI_BRIDGE_PAUSE_FILE`, and generated engine settings below) are bridge-managed, not operator opt-ins.

### Operator limits

`runner.validate_limits()` checks resource settings, `AI_BRIDGE_MAX_DIAG_BYTES` and `AI_BRIDGE_MAX_ANSWER_BYTES` before creating a worktree or taking a resume snapshot. Invalid limits stop dispatch.

Set these in the operator environment as ASCII decimal integers. Byte settings take raw bytes. Invalid values fail validation. The defaults below apply without overrides.

| Variable | Default | Inclusive range | Scope |
|---|---:|---:|---|
| `AI_BRIDGE_MAX_DIAG_BYTES` | 4194304 | 262144–67108864 | Buffered CLI diagnostics per stream |
| `AI_BRIDGE_MAX_ANSWER_BYTES` | 4194304 | 262144–67108864 | Engine answer buffer before result compaction |
| `AI_BRIDGE_MAX_DIGEST_BYTES` | 134217728 | 1048576–4294967296 | Content digest input budget |
| `AI_BRIDGE_MAX_RAW_MANIFEST_BYTES` | 536870912 | 1048576–8589934592 | Raw tracked-file manifest bytes |
| `AI_BRIDGE_MAX_RAW_MANIFEST_FILES` | 50000 | 100–1000000 | Tracked files in raw manifest |
| `AI_BRIDGE_MAX_CHECKOUT_SIDECAR_BYTES` | 16777216 | 65536–268435456 | Checkout sidecar read/write size |
| `AI_BRIDGE_MAX_CLEANUP_DEPTH` | 32 | 4–256 | Windows cleanup traversal depth |
| `AI_BRIDGE_MAX_CLEANUP_ENTRIES` | 250000 | 100–5000000 | Windows cleanup entries |
| `AI_BRIDGE_MAX_CLEANUP_JUNCTIONS` | 256 | 1–10000 | Windows cleanup junction count |
| `AI_BRIDGE_MAX_SUBMODULE_DEPTH` | 4 | 1–32 | Verify snapshot submodule recursion |
| `AI_BRIDGE_MAX_ALLOWED_PATHS` | 256 | 1–1024 | Scope prefixes per write or `worktree_prepare_patch` call |
| `AI_BRIDGE_REWORK_CAP` | 0 | 0–100 | Zero enables advisory warnings only. Positive values cap resumes per worktree |
| `AI_BRIDGE_MAX_LAND_CANDIDATES` | 32 | 1–128 | Candidates and matching digests per landing |
| `AI_BRIDGE_MAX_TIMEOUT_SEC` | 7200 | 60–86400 | Write, landing, verify and wait ceiling |
| `AI_BRIDGE_MAX_READ_TIMEOUT_SEC` | 1800 | 60–7200 | Review ceiling |
| `AI_BRIDGE_MAX_ASK_TIMEOUT_SEC` | 900 | 30–3600 | Ask ceiling |
| `AI_BRIDGE_MIN_TIMEOUT_SEC` | unset | 1–300 | Inclusive floor for the above timeouts. Unset accepts any positive duration within the maximum |
| `AI_BRIDGE_MAX_RPC_INFLIGHT` | 16 | 4–64 | In-flight calls per pool per server |

The control pool handles status (including workspace status), cancel and candidate inspection. Other tool calls use a separate dispatch pool of the same size. Neither changes `AI_BRIDGE_MAX_CONCURRENT_JOBS`. A full pool or duplicate active request ID returns a busy error.

Timeout defaults are capped at the configured maximum. Keep the minimum within every applicable maximum. Ask and review share a schema ceiling but enforce their respective limits at dispatch. Configure wait consistently with the server.

### Build parallelism

**Optional resource controls.** Set `AI_BRIDGE_RESOURCE_PROFILE` in the bridge operator environment. Profiles leave the concurrency limit unchanged. Let `slots` be the active job count including this dispatch, bounded by `AI_BRIDGE_MAX_CONCURRENT_JOBS` (default 8). Without a count, use 2 for balanced or 4 for low-impact, subject to that cap. Let `cpus` be the detected logical CPU count (fallback 1). Round down and clamp each per-slot build count to at least 1. Explicit priority and build settings override their respective defaults.

| Profile | `AI_BRIDGE_NICE` | `AI_BRIDGE_BUILD_JOBS` | `AI_BRIDGE_MAX_CONCURRENT_JOBS` |
|---|---|---|---|
| `off` (default) | 0 | No override | 8 |
| `balanced` | 5 | `min(16, cpus // slots)` | 8 |
| `low-impact` | 10 | `min(8, cpus // (2 * slots))` | 8 |

For example, on a 12-CPU host, `low-impact` selects 1 build job per slot with 8 concurrent slots. Setting `AI_BRIDGE_BUILD_JOBS=2` changes only build parallelism.

`AI_BRIDGE_NICE=10` lowers engine scheduling priority and `AI_BRIDGE_BUILD_JOBS=4` sets `GOMAXPROCS`, `CARGO_BUILD_JOBS`, `CMAKE_BUILD_PARALLEL_LEVEL` and `RAYON_NUM_THREADS` to `4`, overriding any corresponding full-access passthrough. Both settings apply to all engine invocations, including full-access runs. Invalid values stop the engine launch. The bridge does not import arbitrary `MAKEFLAGS` as a build limit. These are per-process settings. Tools can ignore them, and concurrent builds can still compete for resources.

When either setting is positive, the engine also receives `GIT_TERMINAL_PROMPT=0` and `SSH_ASKPASS_REQUIRE=never` to limit interactive prompts. The parent environment and real `HOME` stay unchanged. This cannot suppress every OS prompt, including macOS Keychain dialogs. Keep `HOME` intact and isolate only the specific test configuration.

`AI_BRIDGE_STATE_DIR` relocates bridge state, logs, manifests, and runtime files; it does **not** relocate `HOME`, CLI auth/config stores, or CLI session history. Children retain the real `HOME` for CLI authentication. Use a dedicated OS account or an independently configured CLI home for that separate boundary; changing the bridge state directory alone does not isolate credentials.

`minimal_env` forwards the selected engine's entries below (13 distinct engine variables across the table), plus `HOME`, sanitized absolute-only `PATH`, `LANG` (inherited or `en_US.UTF-8`), fixed `TERM=dumb`, and bridge recursion/job markers. It forwards these eight proxy names when present (Windows folds case, so each pair shares one value) — `HTTP_PROXY`, `HTTPS_PROXY`, `ALL_PROXY`, `NO_PROXY`, `http_proxy`, `https_proxy`, `all_proxy`, `no_proxy`. `NO_COLOR` controls dashboard color in the parent environment and is not forwarded to engine children. Unrelated secrets are stripped; full-access runs have the explicit extra forwarding described above.

On POSIX, `minimal_env` sets `USER` and `LOGNAME` from the OS UID when resolvable. Default optional variables before `set -u`. Keep the Host's real `HOME` intact. Canonical scripts may isolate it for test children or read-only checks. If a disposable wrapper fails before any remote side effect, preserve the first failure log and note the defect: if an independent product failure already blocks the run, stop without rerunning passed full suites and restore as `blocked`/`candidate`; otherwise fix only the wrapper once and rerun the affected scope including any potentially polluted passes.

On Windows, `minimal_env` also forwards these Win32 runtime variables when present — `SYSTEMROOT`, `WINDIR`, `SYSTEMDRIVE`, `COMSPEC`, `PATHEXT`, `OS`, `PROCESSOR_ARCHITECTURE`, `NUMBER_OF_PROCESSORS`, `USERPROFILE`, `HOMEDRIVE`, `HOMEPATH`, `LOCALAPPDATA`, `APPDATA`, `PROGRAMDATA`, `PROGRAMFILES`, `PROGRAMFILES(X86)`, `COMMONPROGRAMFILES`, `TEMP`, `TMP`, `USERNAME` and `USERDOMAIN`.

On Windows, the bridge sets `PYTHONIOENCODING=utf-8` for standard streams and `PYTHONUTF8=1` by default, which also makes UTF-8 the default file encoding for child Python processes. Set `PYTHONUTF8=0` in the bridge environment to opt out of UTF-8 mode while keeping `PYTHONIOENCODING=utf-8`. Explicit full-access overrides via `AI_BRIDGE_FULL_ACCESS_PASS_ENV` take precedence.

| Engine | Allowed inherited engine variables |
|---|---|
| Codex | `OPENAI_API_KEY`, `OPENAI_BASE_URL`, `CODEX_HOME` |
| AGY | `GEMINI_API_KEY`, `GOOGLE_API_KEY` |
| Claude Code | `ANTHROPIC_API_KEY`, `ANTHROPIC_AUTH_TOKEN`, `ANTHROPIC_BASE_URL`, `CLAUDE_CODE_USE_BEDROCK`, `CLAUDE_CODE_USE_VERTEX` |
| OpenCode | `ANTHROPIC_API_KEY`, `OPENAI_API_KEY`, `DEEPSEEK_API_KEY`, `GEMINI_API_KEY`, `OPENROUTER_API_KEY` |
| DeepSeek Harness | `DEEPSEEK_API_KEY`, `DEEPSEEK_BASE_URL` |

The bridge also generates per-run settings: OpenCode receives `OPENCODE_CONFIG_CONTENT`; DeepSeek receives `DEEPSEEK_EFFORT` and, except for `cli-default`, `DEEPSEEK_MODEL`.

### Custom CLI Wrapper Contracts

Windows launches native executables directly. For `.cmd` and `.bat` wrappers, the BatBadBut-safe path invokes `cmd.exe` explicitly without `shell=True`, disables delayed expansion and rejects unsafe arguments, including expansion characters and shell operators. Use a native executable if a required argument is rejected.

Within `key="value"` config tokens, Windows `.cmd` and `.bat` wrappers accept safe `MODEL_PATTERN` characters including `/`, `:` and `#`. Values still reject `..`, `//`, spaces, embedded quotes, all cmd metacharacters and control characters. Categorized, secret-free `BridgeError` diagnostics distinguish rejected batch arguments, invalid Windows executable paths and invalid `COMSPEC` without echoing sensitive input.

On POSIX and Windows, `codex`, `claude`, `agy` (stream JSON) and `opencode` receive prompts on stdin. On Windows, `agy` and `claude` receive temporary JSON files via `--settings` under the private `runtime` directory. The bridge removes these files in `finally`. `deepseek` still passes the prompt via argv and fails closed above 30,000 characters on Windows. Batch restrictions and command-line limits can reject shorter prompts too.

`AI_BRIDGE_<ENGINE>_BIN` may select an executable wrapper. It must forward the bridge's arguments, stdin, selected environment, exit status, and output formats without weakening isolation or injecting user configuration. Trusted wrappers must have side-effect-free `--help` and passthrough behavior, respect explicit `HOME` / `CODEX_HOME`, and avoid hidden proxy/config mutations before `exec`. Wrappers are trusted executable code; prefer direct official binaries over custom wrappers on high-risk repos. Output-stream downgrade detection is defense-in-depth, NOT proof of OS kernel sandbox enforcement.

`_SandboxObserver` is a defense-in-depth wrapper-override check, **not proof of OS kernel isolation**. Lines up to 2 MiB are parsed directly with strict stdlib JSON; lines exceeding 2 MiB fall back to a bounded prefix + rolling tail fail-closed scanner, so oversized lines cannot silently hide downgrade banners or forge turn completion by overflowing a buffer. This output check does not replace the sandbox or make an untrusted wrapper safe.

- **Codex**: preserve `-s read-only` / `-s workspace-write`, sealed config/rules flags, and `-o` final-answer output; detached calls also require `--json` progress on stdout. Do not replace the sandbox with `danger-full-access`. Reported downgrade banners on stdout/stderr, and sandbox configuration events in detached job stdout, fail closed with `error_kind=sandbox-mismatch` even on exit 0 and discard the answer/review. Detection ignores ordinary review sentences and agent-message/item events quoting those settings.
- **Claude Code**: preserve stdin prompts, JSON stdout, disabled hooks/MCP inheritance, and the read-only restrictions or fail-closed write sandbox settings. Supply authentication through the allowlisted variables or the CLI's auth store; missing Linux sandbox dependencies never authorize an unsandboxed retry.
- **OpenCode**: preserve NDJSON stdout and exactly one `--standalone` flag. The bridge supplies it by default; only wrappers already injecting it should set `AI_BRIDGE_OPENCODE_OMIT_STANDALONE=1`. Do not add a duplicate. `provider/model#low` selects a variant and rejects conflicting explicit effort. For a model without variants, use `provider/model#` and omit the per-call `effort`; the trailing `#` is stripped before `--model`, environment effort is ignored, the result reports `effort=none`, and the tool schema omits an effort default. `cli-default` remains unsupported for OpenCode.

OpenCode error classification consumes `stderr`, structured failure envelopes, and unstructured non-JSON stdout diagnostics on failure. Ordinary structured `text` events are ignored so quoted errors cannot cause a false failure.

CLI failure diagnostics are classified in memory into fixed `error_kind` values, including `model-unavailable` when the requested model is unavailable; raw stderr/stdout are never copied into diagnostic logs or job receipts.

## Optional Local Utilities

These local Python entry points are optional. Run them from `mcp/ai-bridge-mcp/` with Python 3.9+ (`py -3` on Windows). The setup blocks create commands for watch and wait only.

### Bridge state diagnosis

Run `python3 "$HOME/.local/share/go-work/mcp/ai-bridge-mcp/doctor.py"` for a read-only summary of the v2 state directories. Preserve unresolved candidates and history. Never edit private state by hand.

For environment diagnostics, run `python3 doctor.py --check-env --repo <repo>` or, on Windows, `py -3 "$env:LOCALAPPDATA\go-work\mcp\ai-bridge-mcp\doctor.py" --check-env --repo <repo>`. Substitute the absolute repository root. The `wait_cli` check reports whether `ai-bridge-wait` is available on PATH. The optional `host_profile.worktree_root` in ignored `local/go-work.json` identifies a custom worktree root for diagnosis.

Run `doctor.py --check-env` in the server's launch environment. Its `bridge_path` advisory shows the source, absolute and invalid entry counts, and `would_fail` without printing paths or probing directories. A nonempty `AI_BRIDGE_PATH` with no valid absolute entries fails. Explicit full-access environment forwarding can override child PATH. On Linux, `sandbox` reports possible restrictions from `unprivileged_userns_clone` and `apparmor_restrict_unprivileged_userns`. These read-only hints cannot establish sandbox availability or authorize changing host settings.

On Windows, switch to a normal terminal before work if warned about elevation. After an elevated session or any owner/ACL refusal, check the whole chain once. Repair all affected repository, worktree, scratch, user tool state/cache and configuration paths together. Preserve private ACLs.

### Native Mode B

`python3 native.py` uses public Git and filesystem checks without reading private bridge state. Replace `PATH` with the checkout, `BRANCH` with the expected branch and `PROGRAM ARGS` with an authorized command and its arguments.

```text
python3 native.py doctor --repo PATH
python3 native.py preflight --repo PATH --branch BRANCH
python3 native.py with-lock --repo PATH --branch BRANCH -- PROGRAM ARGS
```

Use doctor to inspect the checkout, preflight to check the target, and with-lock to run the program under the landing lock. Manual checks and locking remain available. The caller must still confirm exclusive use, trust, ownership and scope, review the diff, verify business acceptance criteria and obtain necessary approvals. The helper cannot automate those gates or establish Mode A idleness.

`native-v2` uses an exec gate to delay program execution until ownership is recorded and a Named Job Object on Windows to track the process tree. Recovery requires proof that the tree is dead. The helper serializes recovery through a persistent `recover-<hash>.lock` and can automatically reclaim its lock on a clean checkout. For a dirty checkout after a crash, preserve edits and obtain explicit user approval before using `python3 native.py unlock-stale` (Windows `py -3 native.py unlock-stale`) with `--token <hex64> --user-authorized`. Manual locks and owner sidecars are never auto-removed. Keep both manual N1–N8 passes and never use `with-lock` for rolling landing.

## Zero-Token Waiting & Live Dashboard

The Windows install and upgrade blocks create `ai-bridge-wait.cmd` and `ai-bridge-watch.cmd`. Once `%LOCALAPPDATA%\go-work\bin` is on `PATH`, the same wait and dashboard commands work in PowerShell.

On macOS and Linux, put `~/.local/bin` on `PATH`. To recreate the links, run the following commands.

```bash
mkdir -p "$HOME/.local/bin"
chmod +x "$HOME/.local/share/go-work/mcp/ai-bridge-mcp/watch.py" "$HOME/.local/share/go-work/mcp/ai-bridge-mcp/wait.py"
ln -sf "$HOME/.local/share/go-work/mcp/ai-bridge-mcp/watch.py" "$HOME/.local/bin/ai-bridge-watch"
ln -sf "$HOME/.local/share/go-work/mcp/ai-bridge-mcp/wait.py" "$HOME/.local/bin/ai-bridge-wait"
```

Strictly zero-write / read-only inspection commands (no state directory creation, no lock files, no `jobs.reconcile()`, and zero receipt mutation):

```bash
ai-bridge-wait --help
ai-bridge-watch --read-only --once --color never
ai-bridge-watch --read-only
```

Default reconciling dashboard commands — omitting `--read-only` reconciles dead PIDs and may initialize state directories, acquire lock files, rewrite stale receipts, and clear signal files (one-shot snapshot, live brief 20 jobs, detail 6 jobs, custom count 30, and full-history brief snapshot):

```bash
ai-bridge-watch --once --color never
ai-bridge-watch
ai-bridge-watch -d
ai-bridge-watch -n 30
ai-bridge-watch -a -b --once
```

The `<e>_read`, `<e>_write` and `<e>_land_full_access` descriptions and successful start receipts (`wait_hint`) point to this wait sequence. Use the returned job ID.

For `task`, `land` and `verify`, `wait_hint` scales `--timeout-sec` with the job timeout up to `AI_BRIDGE_MAX_TIMEOUT_SEC`. Ask and review hints retain the 1,800-second cap within the wait ceiling. The server and `ai-bridge-wait` shells must use matching `AI_BRIDGE_MAX_TIMEOUT_SEC` and `AI_BRIDGE_MIN_TIMEOUT_SEC` settings. A wait timeout leaves the job running.

**Primary wait for ask, review, task, land and verify.** Run `ai-bridge-wait --job-id <id...> --mode any|all --timeout-sec ...` as a background shell command (choose `any` or `all`); the shell wakes without model/token calls, with <1s polling latency under normal conditions. Then call `<e>_status(job_id, wait_sec=0)` once per completed ID to reconcile and read compact results. If the wait CLI is unavailable, use `<e>_status(job_id, wait_sec=90..120)` on the same engine automatically. Use `<e>_cancel(job_id)` to stop a job. Never read private bridge state files directly, including under a custom `AI_BRIDGE_STATE_DIR`.

`wait.py` CLI flags (no abbreviated options):

| Flag | Contract / default |
|---|---|
| `--job-id` | Required; one or more IDs per occurrence; repeatable, deduplicated; 1..64 distinct 32-character lowercase hex IDs |
| `--mode` | `any` (default) or `all` |
| `--timeout-sec` (alias `--timeout`) | Finite positive seconds, default 3600, maximum 7200 before [operator overrides](#operator-limits) |
| `--poll-interval` | Finite `0.05..0.5` seconds, default `0.25` |
| `-h`, `--help` | Show usage and exit |

Output is compact single-line JSON: `ok`, `timed_out`, `mode`, `completed_job_ids`, `running_job_ids`, `statuses`, `elapsed_sec`. Every status other than `running` satisfies completion for that ID: `done`, `failed`, `timed_out`, `cancelled`, `unsettled`, `corrupt`, or `needs_reconcile`. **Exit 0 means the wait condition was met.** Check job status separately. Exit `124` ends the wait on timeout without cancelling any jobs. Exit `2` reports allowlisted invalid-input/missing-or-unreadable-receipt errors as JSON on stderr. Signals exit `128 + signum` (SIGINT 130, SIGTERM 143). In particular, `needs_reconcile` requires the status call above; never clean up an unsettled or unknown job.

While a terminal Host has `landing_lock_release_pending=true` and its supervisor may still be alive, `wait.py` reports `running` and `<e>_status(job_id, wait_sec=...)` waits up to its deadline. A dead supervisor yields `needs_reconcile` in wait. Check status and follow [managed lock recovery](#managed-landing-locks) if release remains pending.

`wait.py` is strictly read-only: it neither initializes state nor reconciles receipts, creates locks, or sends signals. On POSIX it pins the jobs directory inode by walking components with `O_NOFOLLOW` and `dir_fd` (resolving only the OS top-level alias, e.g. `/tmp` on macOS), then opens bounded regular receipts relative to that pinned directory with `O_RDONLY | O_NOFOLLOW | O_NONBLOCK | O_CLOEXEC` (1MiB maximum). On Windows, the reader pins the jobs directory and verifies its identity before and after opening each receipt. It checks that the opened handle refers to a regular file and that its final parent path matches the pinned directory before reading up to 1 MiB. Both platforms reject symlinks in the path and at the receipt itself. All descriptors close on completion/interruption.

`ai-bridge-watch --read-only` is strictly zero-write: no directory creation and no `jobs.reconcile()`; it prints one snapshot of existing receipts and exits, even without `--once`.

`watch.py` flags: `--read-only` (zero-write observation), `-b/--brief` (default, latest 20 jobs), `-d/--detail` (latest 6 jobs), `-n/--limit N` (positive job count), `-a/--all` (all history; overrides limit), `--once` (snapshot), and `--color auto|always|never` (default auto; auto honors `NO_COLOR`, TTY, and `TERM=dumb`). Brief/detail flags are mutually exclusive. Counts are jobs, not physical terminal lines.

Live `top`-style controls: `b` brief, `d` detail, `Tab`/`Space` toggle, `a` toggle all history, `n<digits><Enter>` set count, `Backspace` edit count, `Esc` cancel count entry, `q` quit (`Ctrl+C` also quits during entry). Mode changes reset the count to 20/6 and exit all-history mode.

Interactive controls require TTY input and output. POSIX uses `termios`/`tty`, cbreak and `select`, restoring terminal settings in `finally`. Supported native Windows consoles and ConPTY terminals use Win32 console input events for reliable keyboard controls and `Ctrl+C`/`q` exit. The dashboard restores changed console modes even after partial setup and uses plain output when VT is unavailable. Redirected or unsupported transports show non-interactive one-second snapshots. Live modes handle `SIGINT`, `SIGTERM` and `SIGBREAK` on a best-effort basis where available. `--once` prints a single snapshot.

Watch shows `[ASK]`, `[REVIEW]`, `[TASK]`, `[VERIFY]` and `[FULL-ACCESS]` (landing), along with local timestamp, status, elapsed time, engine, model/effort and title. Detail mode adds full job ID, phase, recent events and (for write/Host jobs) branch and changed file count. Heartbeat indicators show `[<stage> <progress>%]`, `[cmd:<category>]`, and `[pausing]`. The live dashboard uses bounded best-effort reconciliation and can show stale data for busy jobs. `--once` performs full reconciliation unless `--read-only` disables it.

## Optional Full-Access Host Landing (Dangerous, Off by Default)

For long unattended runs, a Leader can delegate post-review landing (native tests, merge, deploys, load tests) to another model through `<e>_land_full_access` instead of a native subagent. **This tool runs the CLI with no sandbox** (`codex exec -s danger-full-access`, Claude Code `--permission-mode bypassPermissions`, AGY `--no-server --mode auto --dangerously-skip-permissions` with `allowNonWorkspaceAccess: true` / `enableTerminalSandbox: false`, or OpenCode `run --standalone --format json --auto` with `external_directory: "allow"`, `webfetch: "deny"`, `task: "deny"`) in the repository root with your full user privileges.

All four full-access Host adapters pass Host prompts over `stdin` on both POSIX and Windows. For `opencode_land_full_access`, `AI_BRIDGE_ALLOW_FULL_ACCESS=1` alone is sufficient (ordinary `opencode_write` still requires `AI_BRIDGE_ALLOW_UNSANDBOXED_WRITE=1`), and `OPENCODE_CONFIG_CONTENT` cannot be forwarded through `AI_BRIDGE_FULL_ACCESS_PASS_ENV` (bridge-generated Host config takes highest precedence over `full_access_env_extra()` and Verify's `PYTHONDONTWRITEBYTECODE=1` default). **Unsealed config boundary**: unlike Codex and Claude, AGY cannot seal workspace/user hooks or hide inherited MCP tools under `--dangerously-skip-permissions`, and OpenCode's `mcp: {}` does not clear inherited agent/MCP configurations; `AI_BRIDGE_DEPTH=1` still blocks recursive calls into `ai-bridge-mcp`, while third-party MCP tools or hooks remain visible in trusted local setups.

**Capability boundary (`mcp-full`)**: children run under `minimal_env` + `AI_BRIDGE_DEPTH=1` to prevent recursive bridge execution and unintended environment-secret leaks. Use `<engine>_land_full_access` for local Git merge, native build/tests, verify-only checks, and authorized actions whose credentials are explicitly supplied via `AI_BRIDGE_FULL_ACCESS_PASS_ENV` / `SSH_AUTH_SOCK`. Use a **native subagent** (`auto` / `subagent`) whenever verification needs the host's interactive CLI auth/proxy environment or nested bridge / multi-CLI integration tests: `AI_BRIDGE_DEPTH` rejects nested bridge calls. Full access does not imply the full interactive host environment; the allowlisted environment and CLI auth-store behavior below still apply.

### Check required actions before dispatch

**Local-only landing and verify.** Pass `[]` for both action arrays and honor explicit prohibitions. Both Host contracts allow owned disposable fixtures, including bare Git repos pointing only to temporary paths, and ephemeral loopback endpoints in a clean child environment. Close fixtures and sockets before returning. Verify keeps fixtures outside the repository and preserves HEAD, the index and tracked files.

Observe a named local app or IPC endpoint read-only once locality is proven. Local PTY/UI tests require an explicit request and exclude external access, real repository remotes, credentials and delegated AI work. Never recurse into the bridge.

| Operation | Boundary |
|---|---|
| Ephemeral loopback tests | Use owned `127.0.0.1` or `::1` fixtures. Close sockets on completion. |
| Library sockets | Canonical tests may use in-process WebRTC/ICE `QueryOnly` mDNS without targeting external peers. |
| Named trusted remote read | Obtain `remote-read` for the named target this turn. Add `credentialed` for credentials. |
| Targeted read-only device check | Outside Auto, obtain `physical-device` for the named device. Add `remote-read` for remote access and `credentialed` for credentials as needed. |
| External LAN discovery or broadcast | No `LAND_ACTIONS` grant covers discovery, including multicast, mDNS or link-local probes. Obtain separate current-turn LAN consent outside Auto via manual execution or Block 2. In local-only runs mark tests requiring real external peers/devices `skipped_env`. |
| Portmapper or gateway mutation | Verify forbids changing gateway state, including creating, renewing or removing port mappings, even with grants. |

For each v2.2.0 `mcp-full` run, inspect the loaded tool schema for both arrays and the action names you need. If the bridge lacks a required capability, stop the affected operation. Do not strip fields to make a request fit an older bridge.

- `required_actions` lists the job's needs. Use `[]` for uncredentialed local-only checks. Although optional on the wire, always pass this array in the workflow. Omission does not declare local-only work. Require `required_actions` to be a subset of `authorized_actions` before dispatch. Duplicate requirements are invalid.
- `authorized_actions` lists only actions explicitly authorized by the user this turn. Declaring a need cannot grant permission. The bridge deduplicates repeated grants. Each list accepts at most six entries before deduplication.
- A public remote status check needs `remote-read`. Local loopback/IPC checks reading local app credential or token files (without external relay) need `credentialed` in both lists without fabricating `remote-read`. An authenticated remote read needs both `remote-read` and `credentialed` in both lists. Authentication alone grants no remote operation. Verify forbids remote writes, even with authorization. Either list containing `push` or `remote-deploy` is invalid for verify.

For example, if an authenticated status check requires both actions but the user has authorized only the read, the following fields describe the mismatch.

```json
{
  "run_kind": "verify",
  "required_actions": ["remote-read", "credentialed"],
  "authorized_actions": ["remote-read"]
}
```

The Leader should pause that check before dispatch. If submitted with otherwise valid inputs, the bridge returns `ok=false`, `error_code="missing_authorization"`, `missing_actions=["credentialed"]` and `job_started=false` before starting a job or consuming an approval. Missing actions are sorted. The bridge compares the declared lists. It cannot infer all needs from prose or validate the user's intent. The Host must check additional needs before expensive work and report a missing grant as blocked. These instructions have no OS enforcement.

**Candidate identity.** The bridge checks both digests before execution. Its candidate listing gives the depth-1 Host each worktree path, branch, base and HEAD but no internal digests. The Host verifies identity and ancestry with native Git and must never reconstruct bridge digests. If the Host commits reviewed edits at the original base, it verifies the sole parent is the original `base_sha`, the committed tree and diff match the exact reviewed paths and working-tree content, and the candidate working tree is clean before running `git merge --no-ff`. During `auto_cleanup_merged`, the bridge supervisor independently verifies `content_digest`, cleanliness and merged ancestry under each candidate’s lease. Keep the Leader's approval and digest records for inspection.

### Managed landing locks

On a named branch `/go-work` passes `require_managed_lock=true` for `mcp-full` landing and verify. The bridge checks that `local/` in the main checkout is ignored and untracked. With the default `false`, the bridge still manages the lock when possible but permits an unmanaged run if `local/` is untracked and unignored. An unrecovered branch lock or tracked files under `local/` block dispatch even with `false`. For detached verify, omit the flag or pass `false`. Landing requires a named branch.

Check `landing_lock_managed` and the first-line lock notice. When managed, the bridge alone acquires and releases the nonrecursive lock. Leave lock operations out of the Host prompt. Verify rechecks its dispatch baseline before execution. Final lock tampering sets `landing_lock_tampered=true` and overrides success. Unmanaged runs retain repository exclusion only and must defer merged cleanup.

The supervisor releases the lock after settlement. Authorized `<engine>_land_full_access` dispatch automatically reaps a managed lock only after verifying the same `execution_scope` and a dead process tree. Respect `launch_pending` and `spawning_handoff_interrupted` during handoff. A dead supervisor alone is insufficient. `landing_lock_tampered` vetoes every lock release path. Pending approval recovery drains independently.

If `landing_lock_release_pending=true` persists after the supervisor dies, use the owning `<engine>_cancel(job_id)` and recheck status. Read-only tools never release the repository lock. Require `landing_lock_state == 'released'` after a managed run before the depth-0 Leader reacquires the lock for [merged worktree cleanup](#merged-worktree-cleanup). Host exclusion covers linked checkouts, conflicting resumes and cleanup through pending release.

### Host execution

**Timeout sizing** — Allow enough time for heavy suites within the configured limits (default 3600s, default maximum 7200s).

Enable it only on a machine and repositories you trust, by registering the MCP server yourself:

```bash
agy mcp add --env AI_BRIDGE_ALLOW_FULL_ACCESS=1 ai-codex -- python3 "$HOME/.local/share/go-work/mcp/ai-bridge-mcp/server.py" --mode codex
```

#### Mixed-engine single-service Host

Mode A requires all bridge tools for a repository to run through **one** MCP service (never split Workers on `ai-codex` and Landing on a separate `ai-agy` / `ai-opencode` server). To use one engine for isolated Workers/Reviews and another for full-access Landing/Verify on trusted repositories, pass comma-separated engines on that single registration so shared tools (`candidate_approve`, `worktree_*`, `workspace_status`, `candidate_inspect`) stay deduplicated on one service. Update or remove any prior `ai-codex` entry in its original scope first, then restart your AI session:

```bash
agy mcp add \
  --env AI_BRIDGE_WORKTREE_ROOT="$HOME/.cache/gw-wt" \
  --env AI_BRIDGE_ALLOW_FULL_ACCESS=1 \
  --env AI_BRIDGE_AGY_MODEL=gemini-4-neon-high \
  --env AI_BRIDGE_AGY_EFFORT=high \
  ai-codex -- python3 "$HOME/.local/share/go-work/mcp/ai-bridge-mcp/server.py" --mode codex,agy
```

For Codex Workers/Reviews + OpenCode Host, swap `--mode codex,agy` for `--mode codex,opencode` and configure `AI_BRIDGE_OPENCODE_MODEL` / `AI_BRIDGE_OPENCODE_EFFORT` (remember `opencode_land_full_access` only requires `AI_BRIDGE_ALLOW_FULL_ACCESS=1`). Keep `"mcp_bridge": "ai-codex"` and `"host_integrator": "mcp-full"` in `~/.config/go-work/config.json`, and specify your preferred Host tool (for example `agy_land_full_access` instead of `codex_land_full_access`) in your user instructions or turn prompt — neither the bridge nor the Skill auto-switches Host engines. For untrusted repositories, keep only Tier 1 (`--mode codex,claude`) with `AI_BRIDGE_ALLOW_FULL_ACCESS` off.

**Structured Host results** — Inspect `receipt`, `receipt_valid`, `receipt_missing_fields`, `receipt_invalid_fields` and `receipt_fields_present` for both run kinds. Use one block of known `field: value` lines within 80 physical lines and 16 KiB of UTF-8. Keep custom keys such as `pre_verify_head` outside the block. They can split the receipt or invalidate it. Fences are optional. The parser accepts a bounded subset of YAML and Markdown.

- Values may have matching outer single quotes, double quotes or backticks. Keys may use bold or inline-code wrappers and a leading `-` or `*` bullet. Blank lines, full-line `#` comments and standalone `---` or `...` markers are skipped within the span.
- Indent descriptive continuations and list items by at least two spaces or a tab. Continuations fold with spaces and list items with semicolons. Enums and `new_base_sha` require a single value on the field line. Empty fields and conflicting duplicates invalidate the block.
- For missing grants, report `landing_status: blocked`, a specific `block_cause` and `remote_side_effects: none`. Include `missing_authorization` inside the block to list missing actions. This auxiliary line keeps the block together and adds no structured field or permission.
- The last substantive block wins, even when invalid. A fenced receipt, two distinct known keys, or a single enum, `new_base_sha` or `remote_side_effects` can supersede an earlier receipt. A lone unfenced descriptive aside cannot.

Start the response with a sanitized first-failure summary and place the receipt last so both survive head/tail compaction. The bridge parses before compacting the 8,000-character display summary and preserves the exact valid receipt span when it fits. `summary_truncated` includes upstream answer clipping. Check the structured result separately. `receipt_truncated=true` fails validation.

The [Host receipt](../../skills/go-work/references/host-local.md#4-receipt) requires `landing_status`, `acceptance_verdict`, `block_cause`, `remote_side_effects`, `run_kind`, `new_base_sha`, `merged_tracks`, `candidates_restored`, `checks` and `blockers_or_anomalies`. Omit inapplicable `shared_manifest_sync`, `harness_fixes`, `key_metrics`, `artifact_paths`, `harness_source` and `docs_updated` (filled with `n/a`). The bridge validates enums and run kind. Verify permits only landed or blocked and requires `merged_tracks: n/a` and `candidates_restored: n/a`. Both verify and blocked require no remote side effects. Blocked needs a specific cause and rejects `acceptance_verdict: pass`. Neither rolled_back nor remote_failed can pass. Independently confirm settlement, target ref, checks and acceptance evidence.

**What the bridge enforces in code**
- Hidden from `tools/list` and refused by `execute` unless `AI_BRIDGE_ALLOW_FULL_ACCESS=1`; repository files, `config.json`, and tool arguments cannot enable it. The server prints a warning on startup.
- **Landing (`run_kind="landing"`, default)** accepts 1..32 `candidate_worktrees` by default and the same number of `expected_digests`, in matching order. After Step 4 review, the Leader calls `candidate_approve` for each candidate with `repo_path`, `worktree_path`, `expected_digest`, `note` and the applicable review evidence. The bridge re-verifies ownership, registered branch, and both digests, then stores a private receipt (`0600` on POSIX) bound to repo, worktree, branch, base, `HEAD`, `candidate_digest`, `content_digest`, resume count and latest snapshot OID.
- **Independent review.** Outside the strict docs exemption, only low-risk Worker candidates with complete review by a distinct Leader and green tests may omit `review_job_id`. Mandatory independent review requires a bound `high` or `xhigh` job. A `medium` Primary is diagnostic only and cannot qualify a `high` Delta for approval. Never omit `review_job_id` or substitute `note` after rejection.
- **Review binding & unresolved `NO-GO` guard.** Leader patches require a settled, complete GO `review_job_id` matching the worktree, base, generation, snapshot and both digests. Any review bound to `candidate_approve` must have `review_mode` in `primary|delta` and persisted `reasoning_effort` in `high|xhigh`, and for `delta` every node in its backward `k -> j` (`j < k`) primary review chain (preserving valid `NO-GO` history) must also have `high|xhigh` effort (diagnostic reviews with lower effort, missing `review_mode`, or OpenCode variantless `effort='none'` still execute normally; pre-upgrade noncompliant bound approvals fail revalidation and require a new qualified review). `GO` reviews with active `BLOCKERS` declarations are rejected. An unresolved qualified independent `NO-GO` on exact `(worktree_path, base_sha, content_digest)` (even across zero-edit Resumes) blocks omitting `review_job_id`, switching to `docs_only_exempt`, or cherry-picking a concurrent/earlier sibling `GO`. The bridge writes the approval audit before publishing the receipt, then checks the evidence again at reservation and consumption. `docs_only_exempt=true` is restricted to non-executable `.md` files at repository root or under `doc/`/`docs/` (excluding dot/underscore-prefixed segments and reserved/policy/release/install/setup/security/license/regression/test/spec/fixture/snapshot/mock/script/Skill/workflow/contract/CI/vendor/dependency tokens in any subdirectory or filename), and forbids both `review_job_id` and `triage_overrides`. Policy still requires independent review for all release content regardless of filename.
- **Triage & audited Worker `NO-GO` dismissal.** Each override needs the same `review_job_id`, a unique `finding_ref` (1..120 characters), `severity` (`p2` or `dismissed`), `disposition` (`p2_style_nitpick`, `dismissed_by_review`, `deferred_nonblocking`, or `dismissed_contrived`) and a printable `rationale` (1..500 characters). `dismissed_contrived` requires `severity="dismissed"`, is forbidden on `GO` reviews, `docs_only_exempt` and `leader_patch`, and is the sole audited path to approve a Worker candidate's settled `NO-GO` review—only when the review ends with one literal adjacent terminal `BLOCKERS: P0=0, P1=<m>, NEEDS_EVIDENCE=0 [ids]` + `GATE: NO-GO` pair, every listed ID appears in the body (no `P0*` IDs), and `triage_overrides` matches every listed P1 ID exactly 1-to-1 while preserving `review_verdict="NO-GO"` on the review receipt. `BLOCKERS:` allows omitting empty `[]` strictly when `P1=0` (including all-zero `GO` summaries and `P0>0, P1=0` / `NEEDS_EVIDENCE>0, P1=0` `NO-GO` footers); `P1>0` without `[...]` and count-shaped list or space-before-colon declarations fail closed. Settled, verified, unmutated, untruncated `NO-GO` review `status` replies also derive an optional read-only `review_blockers` object (`p0`, `p1`, `needs_evidence`, `p1_ids`) from the same strict footer parser (omitted on `GO` or invalid footers; never copied from persisted receipt files). When `ignored_new_count > 0`, `worktree_seal_patch` (`seal`/`recover`), `candidate_inspect`, verified retained terminal `task` `status` and `candidate_approve` also emit non-blocking `ignored_new_warning` (never persisted in receipts; approval scan errors emit a sanitized warning without faking `0`).
- **Contraction evidence.** `review_blockers` screens counts and IDs only. Verify effort, review mode, each closure and repair causality independently. Valid non-adjacent snapshot ancestry cannot skip a review round when computing contraction.
- **Approval lifecycle** — Each approval has a 24-hour TTL. Dispatch changes `available` to `reserved` for one job. After revalidation under leases the launch gate changes it to `consumed` before invoking the CLI. Only the bridge can release a reservation after proven non-launch, returning an unexpired matching snapshot to `available` or marking an unverifiable one `invalidated`. Reconcile pending releases. Consumed approvals always require fresh approval, even if the Host reports no side effects. Never infer reuse from Host prose.
- Lands only owned, idle `ai-bridge-*` candidate worktrees that are still checked out on their registered branch (detached `HEAD` or a switched branch is refused), whose current `candidate_digest` matches `expected_digests`, and whose current `candidate_digest` and `content_digest` both match the approval receipt; any raw-byte change, unowned path, busy worktree, or second landing on the same repository is refused before launch.
- Exclusive candidate leases are held from verification until the landing job record is published, so `worktree_cleanup` cannot race the launch; afterwards the active job blocks MCP cleanup of those worktrees.
- Runs as a detached job (default maximum 2 h) with the same lifecycle guards as `*_write`: process-group settlement and `unsettled` protection.
- Forwards the minimal environment plus `SSH_AUTH_SOCK` / `SSH_AGENT_PID`, names you list in `AI_BRIDGE_FULL_ACCESS_PASS_ENV`, and (on Linux `mcp-full` Host runs only) verified canonical UID-owned `0700` `/run/user/<uid>` (`XDG_RUNTIME_DIR`) and independently pinned UID-owned `unix:path=/run/user/<uid>/bus` (`DBUS_SESSION_BUS_ADDRESS`). Full-access env forwarding is restricted strictly to Host `land`/`verify` supervisors and engines, never ordinary Worker/Review supervisors. The [optional resource controls](#optional-environment-variables) also apply to full-access engines.
- Writes an audit receipt to the state `logs/` directory (job, engine, model, candidates and digests, authorized actions, start/end `HEAD`, exit status, duration) without the prompt or command output. `ai-bridge-watch` marks these jobs `[FULL-ACCESS]`.
- If the start log fails after launch, the reply still includes `job_id`, the sandbox warning and a separate `log_warning`. Check that job before retrying. If the final full-access audit log fails, status reports `ok=false`, `receipt_valid=false` and `log_warning`. The run cannot establish GO.

- **Verify / diagnose (`run_kind="verify"`)** uses 0 candidates and 0 `candidate_approve` calls: omit `candidate_worktrees`/`expected_digests` or pass `[]` for both. Nonempty arrays are rejected. Runs detached in the repository root with `mode="verify"`; repository-root concurrency protection and full-access opt-in still apply. Automatic before/after `tracked_tree_snapshot` checks HEAD, branch, index identity/flags, and tracked staged/working changes with executable-bit detection, external diff/textconv disabled, and submodules included. Untracked artifacts (including `local/`) are excluded. `assume-unchanged`/`skip-worktree`, unmerged/special index entries, or an unsafe snapshot fail closed; a post-run mutation sets `ok=False`, `verify_mutation_detected=True` (including snapshot failure), with `head_mutated`, `tracked_tree_mutated`, `pre_verify_head`, `post_verify_head`. The verify contract forbids merge/commit/branch/index/tracked edits and cleanup of unmerged, unowned, or active worktrees. Inside `mcp-full` verify, ownership-checked cleanup under the landing lock is restricted to idle, already-merged non-bridge worktrees. For bridge worktrees follow [merged worktree cleanup](#merged-worktree-cleanup). Preserve all required evidence. Tracked docs/harness commits remain separate landing/local commits, never verify exceptions. Detection does not prevent mutation or roll it back, and before/after checks cannot prove no transient mutation occurred. Read status via the wait ladder above, including stage/cancel fields.

  For `run_kind="verify"`, the child environment defaults to `PYTHONDONTWRITEBYTECODE=1` to prevent `.pyc` and `__pycache__` drift. To override it, explicitly list `PYTHONDONTWRITEBYTECODE` in `AI_BRIDGE_FULL_ACCESS_PASS_ENV` and set the desired value in the parent. This bytecode default applies only to verify.

**What it does not enforce**
- The GO receipt proves the Leader explicitly approved this exact snapshot; it cannot judge whether the Leader's review was thorough.
- `authorized_actions` (`push`, `remote-deploy`, `load-test`, `physical-device`, `credentialed`, `remote-read`) is passed to the model as a contract; the OS does not stop other actions.
- Untrusted text in the repository can attempt prompt injection; without a sandbox, a successful injection can push code, read credentials available to your user, or reach hosts your SSH agent can reach.

## Untrusted Repositories

Running tests or builds is running the repository's code. For third-party PRs, unfamiliar open-source repositories, or code you are auditing, use this setup:

- **Engines** — Register only Tier 1 (`--mode codex,claude`) and use only sealed read-only calls. AGY cannot seal workspace hooks. OpenCode relies on application policy.
- **No host execution by default**: set `"host_integrator": "manual"` in `~/.config/go-work/config.json`, or keep to read-only `<e>_read`. The `go-work` skill also asks before running repository code on the host when it judges the repository untrusted.
- **Keep both opt-ins off**: `AI_BRIDGE_CODEX_WRITE_NETWORK` and `AI_BRIDGE_ALLOW_FULL_ACCESS`. Workers keep the real `HOME` so CLIs can read their own auth stores; with network or full access enabled, a prompt injection could exfiltrate readable files under `HOME` or use a forwarded SSH agent.
- **Install from a trusted source**: release tags are convenient, not cryptographically immutable. High-assurance setups can install from a locally audited checkout or verify the commit SHA reported by setup.

## Security & Privacy Boundaries (Honest Scope)

- **Sandbox scope**: the opt-in `mcp-full` setup (`AI_BRIDGE_ALLOW_FULL_ACCESS=1`, `<e>_land_full_access` for Codex/Claude/AGY/OpenCode) and opt-in ordinary OpenCode writes (`AI_BRIDGE_ALLOW_UNSANDBOXED_WRITE=1`) both run without an OS sandbox. OpenCode read-only opt-in offers application policy only. AGY hooks/inherited MCPs and OpenCode inherited agent/MCP configs remain unsealed in `mcp-full`. Other tools retain their engine-specific isolation described above; DeepSeek depends on operator-verified profiles.
- **POSIX permissions.** Only `mcp-full` Host children restore the operator’s original startup umask. The server, supervisor, private state and sandboxed workers retain `0o077`.
- **Recursion prevention**: `AI_BRIDGE_DEPTH >= 1` refuses execution before creating worktrees or spawning processes.
- **Owned worktree lifecycle & hardened Git/PATH execution**: private roots (UID-owned `0700` on POSIX, SID-checked on Windows) with pre-resolve link and `..` traversal checks, safe `ai-bridge/` branch validation, fail-closed private ownership manifests (`0600` on POSIX) (`in_use` before launch → `active` only after confirmed process-group exit, else `unsettled` blocking cleanup), minimal allowlisted Git environment (`GIT_CONFIG_NOSYSTEM=1`, `GIT_CONFIG_GLOBAL` set to `os.devnull`, `GIT_ALLOW_PROTOCOL=`) + static & dynamic CLI config overrides neutralizing hooks, `fsmonitor`, SSH/askPass, external diff/merge drivers, and repository/included `filter.<name>.(smudge|clean|process)` commands, absolute-only `PATH` sanitization (dropping `.`/relative/empty entries), and **cleanup refusal while any job holds the worktree lease or any job/subprocess group is `running` / `unsettled`**.
- **Scope & digest boundaries**: `candidate_digest` (SHA-256 over binary worktree/index diffs + untracked files anchored by `dir_fd`/`O_NOFOLLOW` on POSIX or pinned handles on Windows) and `allowed_paths` verification intentionally fail closed on `--assume-unchanged` / `--skip-worktree` (including sparse-checkout `S` flags), untracked nested Git repositories, and modified or populated `160000` gitlink/submodule directories (clean, uninitialized empty submodule directories in fresh worktrees pass normally).
- **Windows file ownership and reads** — Private roots use Windows SID owner verification. An Administrators owner is also accepted for an elevated member of that group. The bridge blocks reparse points, including NTFS junctions, on pinned paths. The bridge uses `GetFileInformationByHandle` to recheck the pinned directory’s identity around each child open and to verify the opened child’s type and attributes. It compares the parent of the child’s final path from `GetFinalPathNameByHandleW` with the pinned directory’s path. These checks protect zero-write receipt reads and candidate inspection. Win32 `LockFileEx` supplies shared, exclusive and nonblocking locks (SH/EX/NB) in place of POSIX `flock`.
- **Windows lifecycle** — The bridge launches CLI processes suspended with `CREATE_NEW_PROCESS_GROUP`, assigns them to Job Objects with `JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE`, then resumes them. It checks the PID, owner SID and creation time from `GetProcessTimes` to guard against PID reuse. Detached tasks use named Job Objects. Uncertain ownership blocks automatic signaling and cleanup. Settlement attempts Ctrl+Break before forced termination of the owned tree, except when a dead CLI leader leaves confirmed Job Object survivors with no cooperative pause requested, in which case settlement skips the grace period and terminates the Job Object directly. The detached supervisor stays outside the CLI job so it can survive MCP EOF. Its private stdin file is deleted when the last inherited handle closes.
- **POSIX lifecycle.** Detached jobs (`<e>_read`, `<e>_write` and full-access landing/verify) hand off prompts to the detached worker via an immediately unlinked anonymous `0600` file descriptor inherited as `stdin` (zero named-file residue even on `SIGKILL`, and no pipe-buffer deadlock under the global dispatch lock), settle BOTH supervisor and any already-spawned independent CLI process group on launch failure (keeping the job `unsettled` and blocking cleanup unless all processes are confirmed dead), intentionally survive MCP client EOF, reserve concurrency slots atomically via a dispatch lock, and are settled by their timeout or explicit `*_cancel`. If a background supervisor dies unexpectedly, `cli_group_state()` classifies the CLI process group into three states: **`dead`** (no live members or leader PID reused with mismatched birth identity — never signaled), **`owned`** (exact leader identity match or live UID-owned descendant carrying this job's `AI_BRIDGE_JOB_ID` in its real kernel environment via `/proc/<pid>/environ` on Linux or `sysctl KERN_PROCARGS2` `envp` on macOS, never `argv` — marked `unsettled`, blocking cleanup until `*_cancel` settles the group via `SIGTERM` → 3s → `SIGKILL`), or **`unknown`** (missing birth identity on a live group, unverifiable members, or `ps` failure — stays `unsettled`, blocking BOTH automatic signals and cleanup).
- **Metadata & CLI-storage boundary**:
  - Bridge logs (`logs/` under the state root, `0700`/`0600` on POSIX) store safe metadata only. Ordinary logs, watch and the recent index (`recent.json`) exclude prompts, answers and raw CLI output. If the background task fallback log fails, the terminal result includes `log_warning`. Keep explicit titles and stages non-sensitive. Default job titles are neutral, and POSIX process identity records use UID, PGID, and birth timestamp (`ps -o stat=,uid=,pgid=,lstart=`, never argv/prompts). Private `<job_id>.result.json` receipts (`0600` on POSIX) retain final answers, review text or task and Host summaries (summaries bounded to 8,000 chars) after completion. These results can contain sensitive excerpts even when clipped. Protect the state directory, backups and any exported results. Reading status does not erase history. The bridge maintains a bounded `recent.json` index (latest 64 job IDs) so the default reconciling `watch.py` reads the index directly without scanning the jobs directory (when `recent.json` is absent, scans job receipts in the state directory). `-n N` above 64 or `--all` deliberately scans the full jobs directory for history.
  - All four full-role engines use `stdin`. Codex and Claude disable session persistence (`--ephemeral` / `--no-session-persistence`). Other CLIs may retain local history. Shared-machine users may see `dsh` prompts in argv. CLIs retain `HOME` for their own auth stores.

## Run Unit Tests

CI keeps five test jobs across Linux, macOS and Windows. On pushes to `main` a separate read-only job checks for documentation-only changes and a successful full run at the baseline before consecutive docs-only commits, matching jobs and full steps derived from the workflow. When it confirms both, CI runs the Skill contracts in each job. Pull requests, other changes and inconclusive checks run full clean discovery (including Skill contracts) and repeat the [filtered synthetic checks](../../AGENTS.md#2-canonical-verification-commands).

**Optional macOS speedup.** Only if `command -v git` resolves to the stock `/usr/bin/git` shim, check `/usr/bin/xcrun --find git`. Verify the result is a trusted absolute executable path in the selected Xcode toolchain, with the same version and build as `/usr/bin/git --version`. Otherwise keep your current PATH. For a single test run, prefix just the test command with `PATH="${git_dir:?}:$PATH"` after setting `git_dir` to the verified executable’s absolute parent directory. Skip this if the directory name contains a colon. Never export the change, edit shell profiles or change system defaults. In one local measurement, `git rev-parse` took 9.9 ms via the shim and 5.2 ms via the matching Xcode Git.

CI sets `core.autocrlf=false` during checkout on all three platforms. In PowerShell, run discovery with `py -3` in place of `python3`.

```bash
python3 -m unittest discover -s mcp/ai-bridge-mcp -p 'test_*.py'
```

Discovery covers 17 suites — `test_api.py`, `test_bridge.py`, `test_wait.py`, `test_resume_review.py`, `test_review_evidence.py`, `test_stage_verify.py`, `test_watch.py`, `test_runner_v160.py`, `test_platform_compat.py`, `test_worktree_win.py`, `test_skill_consistency.py`, `test_ask.py`, `test_doctor.py`, `test_state_inspect.py`, `test_native.py`, `test_resources.py` and `test_ci_scope.py`. To run them explicitly from the repository root:

```bash
(cd mcp/ai-bridge-mcp && python3 -m unittest test_api test_bridge test_wait test_resume_review test_review_evidence test_stage_verify test_watch test_runner_v160 test_platform_compat test_worktree_win test_skill_consistency test_ask test_doctor test_state_inspect test_native test_resources test_ci_scope)
```
