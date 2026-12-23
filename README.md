# go-work

**Turn your AI coding agent into a disciplined engineering team — with isolated Git worktrees & SVN workspaces, rolling parallel execution, cross-model flagship review, and cross-session handoffs.**

English · [简体中文](README.zh-CN.md)

[![Release](https://img.shields.io/badge/release-v1.17.0-blue)](CHANGELOG.md)
[![License: MIT](https://img.shields.io/badge/license-MIT-green)](LICENSE)
[![Platforms](https://img.shields.io/badge/platforms-macOS%20%7C%20Linux%20%7C%20Windows-lightgrey)](mcp/ai-bridge-mcp/README.md)
[![Python](https://img.shields.io/badge/MCP%20bridge-Python%203.9%2B%20%7C%20zero--deps-informational)](mcp/ai-bridge-mcp/README.md)
[![VCS](https://img.shields.io/badge/VCS-Git%20%26%20SVN-orange)](skills/go-work/references/vcs-svn.md)

`go-work` is a portable **Agent Skill** plus an optional zero-dependency Python **MCP server (`ai-bridge-mcp`)** for **Claude Code, Codex, Antigravity, Cursor, Windsurf, OpenCode, and GitHub Copilot** across **macOS, Linux, and native Windows (no WSL2)**.

Use it for multi-round features, cross-module refactors, and high-risk changes where a single chat loses context, breaks your main branch, or rubber-stamps its own bugs. Routine one-off edits stay fast or skip it altogether.

---

## Why `go-work`?

| Pain point in ordinary AI coding sessions | How `go-work` fixes it |
|---|---|
| **Context bloat & multi-day amnesia** — Long projects overflow the context window; fresh chats forget architecture decisions and what was actually verified. | **Compact cross-session handoffs & immutable criteria** — Durable repo rules live in `AGENTS.md`, active handoffs stay lean (~20 KB) by archiving settled wave history, and milestone sign-off stays bound to fresh evidence in `criteria.json`. |
| **Self-review blind spots** — The same AI writes code and approves its own races, security holes, or weakened tests. | **Leader–Worker split & cross-model flagship review** — Your Leader plans and reviews while isolated Workers code; medium/high-risk changes and deltas require independent flagship review (with optional faster flagship delta reviewers, weak-model warnings, and anti-nitpick triage). |
| **Serial wave bottlenecks, parallel collisions & scope drift** — Concurrent tasks dirty your main checkout, wait on unrelated long-tail tracks, or edit out-of-scope files. | **Isolated workspaces & Rolling DAG execution** — Parallel Git worktrees land ready batches early while unrelated Workers keep running and unblocked tracks backfill immediately (with `allowed_paths` and `candidate_digest` guards in Git bridge mode); large SVN repos isolate via CoW clones, sparse checkouts, or disjoint `svn changelist` workspaces. |
| **"Green in mock" ≠ shipped & working** — Sandbox unit tests pass while real integration, config propagation, or live UI/protocol flows break. | **Layered real verification** — Fast slice checks in Workers, bounded parallel sharded post-merge integration on the Host, Requirements-First blind verification for critical UI/user flows, mixed-version compatibility checks, and separated Local / Contract / Live acceptance evidence. |
| **Rigid ceremony vs. runaway autonomy** — Heavy workflows slow down tiny fixes, while unconstrained agents burn budget or push unsafe changes. | **Adaptive pacing & bounded Auto Mode** — Guarded Auto-Gear fast lane for low-risk edits, 3-dispatch Urgent Isolated Hotfix on a clean pass, and session-only `/go-work auto` with a single hard call budget, mid-session switching, and strict human approval gates. |
| **Token-burning polling & opaque background runs** — Repeatedly checking background agents wastes tokens and hides where tasks are stuck. | **Zero-token wake-up & live dashboard** — `ai-bridge-wait` wakes on completion with zero model calls; `ai-bridge-watch` gives you a `top`-style interactive terminal view on macOS, Linux, and native Windows. |

---

## How It Works

```mermaid
flowchart LR
    U["You"] --> L["Leader AI<br/>Clarify · Triage · Freeze Contracts"]
    L -->|"Low-risk direct edit<br/>(guarded Auto-Gear)"| F["Direct Edit<br/>Idle & Lock Checks · Targeted Tests"]
    F --> C["Plain-Language Summary<br/>+ Handoff / Sign-Off"]
    L -->|"Isolated / Rolling DAG"| W["Isolated Workers<br/>Git Worktrees / SVN"]
    W --> R["Leader + Independent<br/>Flagship Review"]
    R -->|"Confirmed P0/P1<br/>(micro-rework)"| W
    R -->|"GO"| H["Host Integrator<br/>Early Landing · Sharded Real Verify"]
    H --> C
    C --> U
```

Three slash commands cover the full lifecycle:

- **`/go-work`** — Plan, slice, review, and land multi-round work (automatically offers a guarded fast lane for low-risk edits and a 3-dispatch isolated hotfix path for urgent single-point fixes).
- **`/go-work regress`** — Run your repository's scenario-level regression matrix (`auto:`, `live:`, `visual:`, `compat:`, `perf:`) without editing business code.
- **`/go-work retro`** — Run an evidence-based retrospective to turn recurring friction into deterministic scripts, checks, and leaner `AGENTS.md` rules.

**Auto Mode (session-only)** — Add `auto` explicitly when you want an unattended run for this session only (never persisted to config or handoffs):

- **`/go-work auto`** — Estimates a cumulative call cap (including a built-in verification-remediation reserve) or honors a cap you set, resolves reversible choices autonomously, and stops cleanly to hand off at the cap. Invoking it mid-session switches seamlessly while preserving your spend, limits, and in-flight worktrees.
- **`/go-work regress auto`** / **`/go-work retro auto`** — Runs safe local regression suites (reporting skips/gaps) or applies and verifies safe, evidence-backed repo improvements. Normal closeout never launches a retro automatically.

Auto Mode stays **local-only by default**: repository trust, OS sandboxes, independent review, and manual Host settings all stay in force. Pushes, deploys, and final milestone sign-off always stay with you (only explicitly authorized read-only probes may run in Auto Mode).

---

## Quick Start

### 1. Install the `go-work` Skill (Zero Dependencies, Works Immediately)

- **Universal (`skills.sh` — Claude Code, Codex, Antigravity, Cursor, Windsurf, Copilot, OpenCode)**:
  ```bash
  npx skills add AiTaste/go-work
  ```

<details>
<summary>Manual install paths (without npx)</summary>

- **Antigravity**: `mkdir -p ~/.gemini/config/skills && cp -R skills/go-work ~/.gemini/config/skills/go-work`
- **Codex**: `mkdir -p ~/.codex/skills && cp -R skills/go-work ~/.codex/skills/go-work`
- **Claude Code**: `mkdir -p ~/.claude/skills && cp -R skills/go-work ~/.claude/skills/go-work`
- **OpenCode**: `mkdir -p ~/.config/opencode/skills && cp -R skills/go-work ~/.config/opencode/skills/go-work`
- **Shared agent skills**: `mkdir -p ~/.agents/skills && cp -R skills/go-work ~/.agents/skills/go-work`

For manual upgrades, replace the whole Skill directory cleanly from the same verified pinned release. Do not overlay copies: avoid stale `vcs-and-mode-b.md` or nested `go-work/go-work/`. Verify the 12-file list and links below; preserve `~/.config/go-work/` and bridge state.

</details>

### 2. Run `/go-work` in Any Git or SVN Repo

Invoke `/go-work` in your AI coding session. On first run, it asks **at most 2 plain-language questions** (plus an SVN isolation choice in SVN repos) and saves your defaults to `~/.config/go-work/config.json` (with optional per-repo overrides in ignored `local/go-work.json`).

### 3. (Optional) Add Cross-Model Pairing, Sandboxed Git Worktrees & Live Dashboard (`ai-bridge-mcp`)

`npx skills add` installs only the Skill. Install `ai-bridge-mcp` to pair your Leader AI with external CLI Workers (for example Claude Code + Codex or Antigravity + Codex) or to add tamper detection, scope enforcement, and the live terminal dashboard to single-tool Git workflows.

- **Prerequisites**: macOS, Linux (POSIX), or native Windows (no WSL2); Python >= 3.9 (stdlib only); authenticated CLI(s) for enabled engines; Git >= 2.30 recommended (>= 2.20 supported; on Windows use Git for Windows + `py -3`).
- **Using Claude Code, Codex CLI, or OpenCode instead of Antigravity (`agy`)?** Replace the `agy mcp add ...` line below with your host's command from the collapsible section right after it (otherwise `set -e` stops before creating the `watch`/`wait` links). **Upgrading an existing bridge?** Drain active jobs first and use the Upgrade block below.

Before installing or upgrading, obtain the verified `v1.17.0` release commit SHA from an independent trusted source. Export it as `GO_WORK_SHA` in Bash or zsh, or set `$env:GO_WORK_SHA` in PowerShell. The scripts check all 40 lowercase hex digits against the tag before checkout.

**Fresh install · macOS and Linux (Bash / zsh)** — Put `~/.local/bin` on `PATH` and restart your AI session after installation.

```bash
( set -euo pipefail
  EXPECTED_SHA="${GO_WORK_SHA:?Set GO_WORK_SHA to the verified v1.17.0 release commit SHA}"
  test "${#EXPECTED_SHA}" -eq 40
  test -z "${EXPECTED_SHA//[0123456789abcdef]/}"
  git clone --no-checkout --branch v1.17.0 --depth 1 https://github.com/AiTaste/go-work.git "$HOME/.local/share/go-work"
  test "$(git -C "$HOME/.local/share/go-work" rev-parse 'v1.17.0^{commit}')" = "$EXPECTED_SHA"
  git -C "$HOME/.local/share/go-work" checkout --detach "$EXPECTED_SHA"
  agy mcp add ai-codex -- python3 "$HOME/.local/share/go-work/mcp/ai-bridge-mcp/server.py" --mode codex
  mkdir -p "$HOME/.local/bin"
  chmod +x "$HOME/.local/share/go-work/mcp/ai-bridge-mcp/watch.py" "$HOME/.local/share/go-work/mcp/ai-bridge-mcp/wait.py"
  ln -sf "$HOME/.local/share/go-work/mcp/ai-bridge-mcp/watch.py" "$HOME/.local/bin/ai-bridge-watch"
  ln -sf "$HOME/.local/share/go-work/mcp/ai-bridge-mcp/wait.py" "$HOME/.local/bin/ai-bridge-wait"
)
```

<details>
<summary><strong>Register with Claude Code, Codex CLI, or OpenCode</strong> (replacement for the <code>agy mcp add</code> line)</summary>

Claude Code (user scope, pairing with Codex):

```bash
claude mcp add --scope user ai-codex -- python3 "$HOME/.local/share/go-work/mcp/ai-bridge-mcp/server.py" --mode codex
```

Codex CLI (pairing with Antigravity, or use `--mode codex` for single-tool Git guardrails):

```bash
codex mcp add ai-agy -- python3 "$HOME/.local/share/go-work/mcp/ai-bridge-mcp/server.py" --mode agy
```

OpenCode (global registration, pairing with Codex):

```bash
opencode mcp add --global ai-codex -- python3 "$HOME/.local/share/go-work/mcp/ai-bridge-mcp/server.py" --mode codex
```

See [`mcp/ai-bridge-mcp/README.md`](mcp/ai-bridge-mcp/README.md#quick-setup) for all 5 engines, custom stdio configs, optional `AI_BRIDGE_CODEX_WRITE_NETWORK=1` loopback opt-in (which also permits outbound network inside the Codex sandbox), and optional full-access host landing.

</details>

<details>
<summary><strong>Fresh install · Windows (PowerShell)</strong> — click to expand SHA-verified install &amp; shim script</summary>

Add `"$env:LOCALAPPDATA\go-work\bin"` to your user `PATH` and restart your AI session once. If using Claude Code, Codex CLI, or OpenCode instead of `agy`, swap only the `agy mcp add` prefix and `--mode` flag on the last line while keeping `py -3 "$env:LOCALAPPDATA\go-work\mcp\ai-bridge-mcp\server.py"`:

```powershell
& {
    $ErrorActionPreference = 'Stop'
    $expectedSha = [string]$env:GO_WORK_SHA
    if ($expectedSha -cnotmatch '\A[0-9a-f]{40}\z') { throw 'Set GO_WORK_SHA to the verified v1.17.0 release commit SHA' }
    if (-not $env:LOCALAPPDATA) { throw 'LOCALAPPDATA is required' }
    $repo = "$env:LOCALAPPDATA\go-work"
    git clone -c core.autocrlf=false --no-checkout --branch v1.17.0 --depth 1 https://github.com/AiTaste/go-work.git "$env:LOCALAPPDATA\go-work"
    if ($LASTEXITCODE -ne 0) { throw 'Clone failed' }
    $actualSha = git -C $repo rev-parse 'v1.17.0^{commit}'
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
    agy mcp add ai-codex -- py -3 "$env:LOCALAPPDATA\go-work\mcp\ai-bridge-mcp\server.py" --mode codex
    if ($LASTEXITCODE -ne 0) { throw 'Registration failed' }
}
```

</details>

<details>
<summary><strong>Upgrade an existing installation (clean checkout only)</strong></summary>

**Before upgrading or downgrading**, stop dispatch and use the running version to drain and settle all in-flight jobs and child processes, including Host jobs still awaiting managed lock release. Resolve pending candidates and stop the old server and helpers. Preserve worktrees and state. From **v1.11.0–v1.16.0 to v1.17.0**, keep the `v1.11` state directory. For versions before `v1.11.0`, use a fresh private `AI_BRIDGE_STATE_DIR` and follow the [full upgrade procedure](mcp/ai-bridge-mcp/README.md#register-as-an-mcp-server). Set `GO_WORK_SHA` or `$env:GO_WORK_SHA` to the independently verified `v1.17.0` release commit SHA.

**macOS / Linux (Bash / zsh)**

```bash
( set -euo pipefail
  EXPECTED_SHA="${GO_WORK_SHA:?Set GO_WORK_SHA to the verified v1.17.0 release commit SHA}"
  test "${#EXPECTED_SHA}" -eq 40
  test -z "${EXPECTED_SHA//[0123456789abcdef]/}"
  dirty="$(git -C "$HOME/.local/share/go-work" status --short)"
  test -z "$dirty"
  git -C "$HOME/.local/share/go-work" fetch --tags --depth 1 origin tag v1.17.0
  test "$(git -C "$HOME/.local/share/go-work" rev-parse 'v1.17.0^{commit}')" = "$EXPECTED_SHA"
  git -C "$HOME/.local/share/go-work" checkout --detach "$EXPECTED_SHA"
  mkdir -p "$HOME/.local/bin"
  chmod +x "$HOME/.local/share/go-work/mcp/ai-bridge-mcp/watch.py" "$HOME/.local/share/go-work/mcp/ai-bridge-mcp/wait.py"
  ln -sf "$HOME/.local/share/go-work/mcp/ai-bridge-mcp/watch.py" "$HOME/.local/bin/ai-bridge-watch"
  ln -sf "$HOME/.local/share/go-work/mcp/ai-bridge-mcp/wait.py" "$HOME/.local/bin/ai-bridge-wait"
)
```

**Windows (PowerShell)**

```powershell
& {
    $ErrorActionPreference = 'Stop'
    $expectedSha = [string]$env:GO_WORK_SHA
    if ($expectedSha -cnotmatch '\A[0-9a-f]{40}\z') { throw 'Set GO_WORK_SHA to the verified v1.17.0 release commit SHA' }
    if (-not $env:LOCALAPPDATA) { throw 'LOCALAPPDATA is required' }
    $repo = "$env:LOCALAPPDATA\go-work"
    if (-not (Test-Path -LiteralPath "$repo\.git" -PathType Container)) { throw 'Missing go-work checkout' }
    $dirty = git -C $repo status --short
    if ($LASTEXITCODE -ne 0 -or $dirty) { throw 'A clean checkout is required' }
    git -C $repo fetch --tags --depth 1 origin tag v1.17.0
    if ($LASTEXITCODE -ne 0) { throw 'Fetch failed' }
    $actualSha = git -C $repo rev-parse 'v1.17.0^{commit}'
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

After updating the checkout and `watch`/`wait` shims, upgrade the Skill (including references) to the same release, restart the bridge server and AI client sessions, and verify live schemas via `tools/list`. For manual upgrades, replace the whole Skill directory cleanly from the same verified pinned release. Do not overlay copies: avoid stale `vcs-and-mode-b.md` or nested `go-work/go-work/`. Verify the 12-file list and links below; preserve `~/.config/go-work/` and bridge state.

</details>

<details>
<summary><strong>Recommended Full-Power / High-Throughput Setup</strong> (trusted local repos only, opt-in)</summary>

For maximum parallel throughput with minimal prompts on **trusted local repositories**, combine an external worktree directory (avoiding in-repo sibling scan conflicts for concurrent rolling landing, still subject to A-01 isolation and landing-lock checks), higher concurrency/buffer ceilings, and opt-in full-access Host landing. Enabling `AI_BRIDGE_ALLOW_FULL_ACCESS=1`, `AI_BRIDGE_CODEX_WRITE_NETWORK=1`, or OpenCode unsandboxed write relaxes OS sandbox/network isolation — keep them off on untrusted repos; `candidate_digest`, `allowed_paths`, `landing-*.lock`, independent flagship review, and human sign-off stay active.

**1. `~/.config/go-work/config.json`** (for pure OpenCode/wrapper setups without Codex or Claude, keep `"host_integrator": "auto"`):

```json
{
  "mode": "auto",
  "small_task_policy": "auto",
  "leader_model": "gemini-4-neon-high",
  "worker_model": "gpt-6.1-sol",
  "worker_reasoning": "high",
  "worker_timeout_sec": 7200,
  "default_call_cap": 30,
  "mcp_bridge": "ai-codex",
  "svn_isolation": "auto",
  "host_integrator": "mcp-full"
}
```

**2. MCP bridge registration example (macOS / Linux · `agy` + Codex)** — swap `agy mcp add` for your host CLI (`claude`/`codex`/`opencode`), and restart your AI session once:

```bash
mkdir -p "$HOME/.cache/gw-wt"
chmod 700 "$HOME/.cache/gw-wt"
agy mcp add \
  --env AI_BRIDGE_WORKTREE_ROOT="$HOME/.cache/gw-wt" \
  --env AI_BRIDGE_ALLOW_FULL_ACCESS=1 \
  --env AI_BRIDGE_CODEX_WRITE_NETWORK=1 \
  --env AI_BRIDGE_RESOURCE_PROFILE=off \
  --env AI_BRIDGE_MAX_CONCURRENT_JOBS=16 \
  --env AI_BRIDGE_MAX_RPC_INFLIGHT=32 \
  --env AI_BRIDGE_MAX_DIAG_BYTES=67108864 \
  --env AI_BRIDGE_MAX_ANSWER_BYTES=67108864 \
  --env AI_BRIDGE_MAX_DIGEST_BYTES=4294967296 \
  --env AI_BRIDGE_MAX_RAW_MANIFEST_BYTES=8589934592 \
  --env AI_BRIDGE_MAX_RAW_MANIFEST_FILES=1000000 \
  --env AI_BRIDGE_MAX_ALLOWED_PATHS=1024 \
  --env AI_BRIDGE_MAX_LAND_CANDIDATES=128 \
  --env AI_BRIDGE_MAX_TIMEOUT_SEC=28800 \
  --env AI_BRIDGE_MAX_READ_TIMEOUT_SEC=7200 \
  --env AI_BRIDGE_MAX_ASK_TIMEOUT_SEC=3600 \
  ai-codex -- python3 "$HOME/.local/share/go-work/mcp/ai-bridge-mcp/server.py" --mode codex
```

- **Windows**: set `AI_BRIDGE_WORKTREE_ROOT` to an external directory outside `%LOCALAPPDATA%` and `%TEMP%` (for example `D:\gw-wt`) so Codex's Windows sandbox accepts it, and use `py -3 "$env:LOCALAPPDATA\go-work\mcp\ai-bridge-mcp\server.py"`.
- **OpenCode / custom wrappers**: register `ai-opencode` with `--mode opencode`, set `mcp_bridge: "ai-opencode"`, `host_integrator: "auto"`, and an OpenCode `provider/model` `worker_model`, and swap the Codex opt-ins for `AI_BRIDGE_ALLOW_OPENCODE_APP_POLICY=1` and `AI_BRIDGE_ALLOW_UNSANDBOXED_WRITE=1` (plus `AI_BRIDGE_OPENCODE_BIN` / `AI_BRIDGE_OPENCODE_MODEL` as needed; `mcp-full` applies to Codex and Claude only).
- **Unattended runs**: start a round with `/go-work auto` (session-only; never persisted in config). See [Optional Environment Variables](mcp/ai-bridge-mcp/README.md#optional-environment-variables) and [Optional Full-Access Host Landing](mcp/ai-bridge-mcp/README.md#optional-full-access-host-landing-dangerous-off-by-default) for all bounds and risk details.

</details>

---

## Two Modes, One Workflow

Docs use three isolated paths: Git Mode A, Git Mode B, and SVN (generic native §1 plus its VCS protocol). Legacy loads only for older/unknown bridges or migration; normal configured runs skip Setup.

`go-work` adapts automatically when `mode` is `"auto"`, or follows your saved `"mcp"` / `"native"` preference:

| | Native Mode (Mode B) | Bridge Mode (Mode A · `ai-bridge-mcp`) |
|---|---|---|
| **Setup** | Zero install — Skill only | Local stdio Python MCP server (zero third-party deps) |
| **Best for** | Zero-install use, **SVN repositories**, IDEs without a headless CLI (Cursor, Windsurf, Copilot), heavy native toolchains (Xcode, .NET/WPF) | **Cross-model pairing** (e.g. Claude Code / Antigravity + Codex) or **single-tool Git users** wanting bridge-level tamper/scope checks and a live dashboard |
| **Interface & Isolation** | Native Git worktrees with `.owner.json` sidecars; SVN CoW clones (ZFS, Btrfs, APFS, XFS), disjoint single-WC `svn changelist`, or sparse checkout | **4 detached tools per engine** (`*_read` for non-Git `ask` & Git `review`, `*_write`, `*_status`, `*_cancel`), 3 shared tools (`workspace_status`, `candidate_inspect`, `worktree_cleanup`), plus opt-in full-access landing/verify. Tier 1/1.5 OS sandboxes (Tier 2 fail-closed), `allowed_paths` & `candidate_digest` enforcement, process-group / Windows Job Object cleanup, and verified ignored NTFS junction handling |
| **Execution & Verification** | Native subagents / sequential reviewers, public Git `native_idle` checks, shared landing locks, optional `native.py` preflight & lock helper | Rolling early landing while unrelated isolated Workers keep running (with landing locks & per-repo Host mutex), incremental micro-rework (`resume_worktree` + `since_snapshot`), zero-token `ai-bridge-wait`, interactive `ai-bridge-watch`, and optional `doctor.py` state diagnostics |

> Quick Start installs `ai-bridge-watch` and `ai-bridge-wait`; `doctor.py` (offline state diagnosis) and `native.py` (Mode B Git preflight/lock wrapper) are optional local Python entry points ([Optional Local Utilities](mcp/ai-bridge-mcp/README.md#optional-local-utilities)). For the complete Mode A tool schemas, version-gated capabilities, and `tools/list` checklist, see [`mcp/ai-bridge-mcp/README.md`](mcp/ai-bridge-mcp/README.md#exposed-tools-per-enabled-engine-e).

---

## Supported Tools, Engines & Platforms

### Agent Skill Hosts
Works with **Claude Code**, **Codex**, **Antigravity (`agy`)**, **Cursor**, **Windsurf**, **OpenCode**, and **GitHub Copilot** on **Git** and **SVN** across **macOS, Linux, and native Windows**.

### `ai-bridge-mcp` Engines & Built-in Default Presets

| Engine (`--mode`) | CLI Binary | Default Model | Isolation Tier |
|---|---|---|---|
| **Codex (`codex`)** | `codex` | `gpt-6.1-sol` (`high`) | Tier 1 — OS sandbox + sealed config/rules (offline by default) |
| **Claude Code (`claude`)** | `claude` | `claude-opus-5-5` (`high`) | Tier 1 — OS shell sandbox + disabled hooks/MCP inheritance |
| **Antigravity (`agy`)** | `agy` | `gemini-4-neon-high` (`high`) | Tier 1.5 — OS sandbox (trusted repos; workspace hooks unsealed) |
| **OpenCode (`opencode`)** | `opencode` | `anthropic/claude-opus-5-5` (`high`) | Tier 2 — Fail-closed by default; app-policy read-only & **unsandboxed** write opt-ins (no OS kernel filesystem sandbox) |
| **DeepSeek Harness (`deepseek`)** | `dsh` | `deepseek-flash-max` (`high`) | Tier 2 — Fail-closed by default; isolation depends on explicit operator-verified read-only/write profiles |

Routine Worker floor: `gpt-6.1-sol medium` (qualified medium needs no warning); built-in default remains `gpt-6.1-sol high`. Leader retains flagship high/xhigh warning and risk confirmation. Primary, Delta and Milestone Final Independent Reviewers strictly require flagship high/xhigh, with no downgrade; preserve candidates and hand off if none qualifies.

> **Strong-model rule**: Use flagship reasoning models at `high` or `xhigh` effort for the Leader and independent reviewers; see [Strong-Model Requirement & Weak-Model Warning](skills/go-work/references/setup.md#strong-model-requirement--weak-model-warning).

---

## Built-In Engineering Guardrails

- **4 Core Ledgers + Optional Tier-R Hosts**: Scale records to the work. Keep durable rules in `AGENTS.md`, active dispatches and digests in ignored `local/` handoffs (compacting settled waves to stay near 20 KB), milestone acceptance in `local/<phase>-criteria.json`, and one repo-wide Regression Matrix (`docs/REGRESSION-MATRIX.md` or `local/regression-matrix.md`), enabling Tier-R Hosts only for remote/multi-host/device projects.
- **Risk-Based Auto-Gear & Fast Paths**: Triage by behavioral risk, reversibility, contract/security surface, and test coverage. Low-risk direct edits require idle and lock verification; urgent single-point medium/high-risk fixes can use the 3-dispatch isolated hotfix path (on a clean first pass) without dropping independent flagship review or approval gates.
- **Bounded Convergence & Budget Discipline**: Every round runs under one cumulative hard `call_cap` with no automatic top-up. Confirmed P0/P1 fixes are batched for micro-rework (never P2 nitpicks), and any rollback or external failure stops immediately with zero retries.
- **Supply-Chain & Workspace Safety**: Pure Python stdlib (zero third-party dependencies). The Skill never downloads external code, installs packages, or edits your MCP config on its own; untrusted repos default to read-only, `local/` is anti-leak checked before every write, Tier 2 engines stay fail-closed, and external/privileged actions require explicit human authorization (always per-turn for `mcp-full`).
- **Honest Verification & Concise Closeout**: Separate local unit/integration counts, contract checks, and live protocol evidence; use Requirements-First blind verification for critical UI/user flows; finish with a concise summary in your language and leave final milestone sign-off to you.

---

## What's New in `v1.17.0`

- **S6 — Physical protocol split.** Twelve files separate shared, Mode A, Mode B, SVN and Legacy contracts with deduplicated hot paths, conditional loading and bounded recovery.

- **Managed landing locks.** On named branches, `/go-work` sets `require_managed_lock=true` for `mcp-full` landing and verification. The bridge coordinates linked checkouts and reports lock ownership through zero-write `workspace_status`. Confirm release before cleanup.
- **Host reliability.** POSIX jobs derive `USER` and `LOGNAME` from the OS UID when available. A single-line preamble reminds Hosts to keep custom keys outside receipts. Echo filtering (`_strip_contract_spans`) strips echoed Host preambles while preserving genuine authentication and timeout diagnostics.
- **Rework decisions.** The bridge checks up to five recent deltas for repeated changes to the same files. Leaders compare these signals with failure fingerprints and revise the Design Brief when fixes stop converging.
- **Review and verification.** Reviewers search the repository for related contract tests. Blind verification keeps historical failures out of Phase 1. Even tiny follow-up fixes require fresh checks of affected behavior.
- **Planning and handoff.** Step 2 identifies independent work in the dependency graph. The cumulative `call_cap` accepts 1–150 calls, including harness and environment retries. After landing and cleanup, check handoffs over 25 KB for history to archive.

The four-tool bridge interface and `v1.11` state directory are unchanged (`serverInfo.version: 1.17.0`). See the [Mode A tool & schema checklist](mcp/ai-bridge-mcp/README.md#exposed-tools-per-enabled-engine-e) and full release history in **[CHANGELOG.md](CHANGELOG.md)**.

---

## Documentation Map

Exactly 12 Skill files; ≤158,000 UTF-8 bytes total, with per-file and seven read-set hard caps.

| Guide | What it covers |
|---|---|
| [skills/go-work/SKILL.md](skills/go-work/SKILL.md) | Conditional entry kernel (≤15,000 UTF-8 bytes) |
| [mcp/ai-bridge-mcp/README.md](mcp/ai-bridge-mcp/README.md) | Full MCP bridge setup, all 5 engines, tool schemas, env vars, local utilities, security boundaries, and tests |
| [skills/go-work/references/setup.md](skills/go-work/references/setup.md) | Onboarding, config schema, strong-model rules, cold-only model/config checks and mode-neutral outage fallback |
| [skills/go-work/references/handoff-and-tables.md](skills/go-work/references/handoff-and-tables.md) | 4 Core Ledgers, wave compaction, conditional Design Briefs, Review Severity Rubric, immutable criteria, and closeout |
| [skills/go-work/references/mode-a-bridge.md](skills/go-work/references/mode-a-bridge.md) | Mode A: live schemas, worktrees, review, approvals, managed Host contracts |
| [skills/go-work/references/legacy-bridge.md](skills/go-work/references/legacy-bridge.md) | Mode A legacy only: older/unknown versions and migrations |
| [skills/go-work/references/mode-b-native.md](skills/go-work/references/mode-b-native.md) | Mode B: generic native CLI execution and Git isolation |
| [skills/go-work/references/vcs-svn.md](skills/go-work/references/vcs-svn.md) | SVN only: isolation, integration, verification and publication boundaries |
| [skills/go-work/references/host-local.md](skills/go-work/references/host-local.md) · [host-remote.md](skills/go-work/references/host-remote.md) | Local Host landing, Step 0 pre-check, parallel sharded verify, blind evaluation, and optional Tier-R remote/device checks |
| [skills/go-work/references/host-windows.md](skills/go-work/references/host-windows.md) | Windows hosts only — PowerShell, NTFS junctions, caches, and diagnostics |
| [skills/go-work/references/regress.md](skills/go-work/references/regress.md) · [retro.md](skills/go-work/references/retro.md) | `/go-work regress` scenario matrix and `/go-work retro` engineering retrospective playbooks |
| [CHANGELOG.md](CHANGELOG.md) | Version-by-version release notes |

---

## License

[MIT](LICENSE)
