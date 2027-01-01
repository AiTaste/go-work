# go-work

**Small fixes fly. Big changes get a ruthless second pair of eyes.**

Turn your AI coding agent into a disciplined parallel engineering team — isolated Git worktrees & SVN workspaces, 60-second-class micro-rework via Leader Patch Lease, cross-model flagship review, managed post-merge cleanup, and seamless cross-session continuity.

English · [简体中文](README.zh-CN.md) · [Quick Start](#quick-start) · [🔥 Full-Power Setup](#full-power-setup-recommended-for-trusted-local-repos) · [What's New in v2.2.0](#whats-new-in-v220)

[![Release](https://img.shields.io/badge/release-v2.2.0-blue)](CHANGELOG.md)
[![License: MIT](https://img.shields.io/badge/license-MIT-green)](LICENSE)
[![Platforms](https://img.shields.io/badge/platforms-macOS%20%7C%20Linux%20%7C%20Windows-lightgrey)](mcp/ai-bridge-mcp/README.md)
[![Python](https://img.shields.io/badge/MCP%20bridge-Python%203.9%2B%20%7C%20zero--deps-informational)](mcp/ai-bridge-mcp/README.md)
[![VCS](https://img.shields.io/badge/VCS-Git%20%26%20SVN-orange)](skills/go-work/references/vcs-svn.md)

`go-work` is a portable **Agent Skill** plus an optional zero-dependency Python **MCP server (`ai-bridge-mcp`)** for **Claude Code, Codex, Antigravity, Cursor, Windsurf, OpenCode, and GitHub Copilot** across **macOS, Linux, and native Windows (no WSL2)**.

---

## Choose Your Setup at a Glance

Start in 10 seconds with zero dependencies, or unlock the full parallel engineering loop with `ai-bridge-mcp`:

| Setup | Best for | What you unlock |
|---|---|---|
| **Skill Only** · Mode B | Zero-install use, **SVN repos**, IDE-only hosts (Cursor, Windsurf, Copilot), heavy native toolchains | Native Git worktrees or SVN CoW/sparse/changelist isolation, independent review workflow, Rolling DAG planning, durable cross-session handoffs & `criteria.json` |
| **Standard Bridge** · Mode A | Git teams wanting cross-model pairing (e.g. Claude Code / Antigravity + Codex) or bridge guardrails | OS-sandboxed isolated Workers, `allowed_paths` & `candidate_digest` tamper protection, **Leader Patch Lease**, Primary/Delta independent review, zero-token `ai-bridge-wait`, live `ai-bridge-watch` terminal dashboard |
| **🔥 Full-Power** · Mode A preset | **Trusted local Git repos** — maximum speed with minimal prompts | Everything in Standard Bridge **plus** delegated full-access Host landing & blind verification (`mcp-full`), one-step managed `auto_cleanup_merged`, private external worktree root, tuned 16-slot parallel capacity & anti-infinite-loop `AI_BRIDGE_REWORK_CAP=3` fuse — jump to [Full-Power Setup](#full-power-setup-recommended-for-trusted-local-repos) |

---

## What's New in `v2.2.0`

On POSIX and Windows, AGY and OpenCode now take prompts over `stdin` for reads, writes and full-access runs. AGY requires `--no-server` and `stream-json` in both directions. The bridge supplies review diffs to Claude, AGY and OpenCode without granting shell access. Missing mandatory evidence or serialized input over 512 KiB stops the review before CLI launch.

| CLI | Worker | Primary & Delta Review | Milestone Final | Ask | Landing & Blind Verify |
|---|---|---|---|---|---|
| `codex` | OS sandbox | Native read-only | Native review | Read-only | Opt-in |
| `claude` | Shell sandbox | Bridge evidence | Bridge evidence | Read, Glob, Grep | Opt-in |
| `agy` | Sandbox + progress directory | Bridge evidence | Bridge evidence | Bounded static search in Git | Opt-in |
| `opencode` | Tier 2 opt-in, unsandboxed | Bridge evidence, opt-in | Bridge evidence, opt-in | App policy, opt-in | Opt-in |

Use only sealed `codex` or `claude` read-only runs for untrusted repositories and external PRs. AGY cannot seal workspace or user hooks. OpenCode can inherit agent and MCP settings, and `opencode_write` gets no `progress_dir`. Landing and Blind Verify require explicit full-access authorization on trusted repositories. Independent reviewers still need flagship high/xhigh models. `deepseek` remains outside this four-CLI matrix.

**Upgrading to v2.2.0** — Approve and land pending candidates reviewed by `claude`, `agy` or `opencode` before upgrading, or run a fresh `primary` review afterward. For these engines, binding a `GO` or `dismissed_contrived` decision and validating ancestry back to Primary require `review_evidence_mode='materialized_v1'`. All legacy receipts remain readable, legacy `NO-GO` still blocks approval, and Codex binding is unchanged. Stop dispatch, drain jobs, and settle pending releases before restarting. **If upgrading directly from pre-`v2.1.4` with `AI_BRIDGE_ALLOW_FULL_ACCESS=1`, `--mode both` newly exposes `agy_land_full_access` and `--mode all` additionally exposes `opencode_land_full_access` — recheck your `--mode` and Host engine selection before restarting.**

> [!IMPORTANT]
> **Upgrading from v1.17.x (`state/v1.11`)?** Stop dispatch and use your running v1.11 bridge to drain all jobs, settle leases/pending lock releases, and resolve unmerged candidates before switching. Never run v1.11 and v2 concurrently on the same repository. See the [upgrade procedure](mcp/ai-bridge-mcp/README.md#register-as-an-mcp-server) and [CHANGELOG](CHANGELOG.md).

---

## How It Works

```mermaid
flowchart LR
    U["You"] --> L["Leader AI<br/>Clarify · Freeze Contracts · Rolling DAG"]
    L -->|"Low-risk direct edit<br/>(guarded Auto-Gear)"| F["Direct Edit<br/>Idle & Lock · Targeted Tests"]
    F --> C["Concise Summary<br/>+ Handoff / Sign-Off"]
    L -->|"Isolated Worktree /<br/>Leader Patch Lease"| W["Worker or Sealed Patch<br/>Scope & Digest Guarded"]
    W --> R["Independent Flagship Review<br/>Primary (xhigh/high) · Delta (high)"]
    R -->|"Confirmed P0/P1<br/>(bounded rework)"| W
    R -->|"Machine-Bound GO"| H["Host Integrator<br/>Two-Speed Verify · Managed Auto-Cleanup"]
    H --> C
    C --> U
```

Three slash commands cover the full lifecycle:

- **`/go-work`** — Plan, slice, review, and land multi-round work (offers guarded Auto-Gear for low-risk edits and a 3-dispatch isolated hotfix path for urgent single-point fixes).
- **`/go-work regress`** — Run your repository's scenario-level regression matrix (`auto:`, `live:`, `visual:`, `compat:`, `perf:`) without editing business code.
- **`/go-work retro`** — Run an evidence-based retrospective to turn recurring friction into deterministic scripts, checks, and leaner `AGENTS.md` rules.

**Unattended Auto Mode (session-only)** — Append `auto` (`/go-work auto`, `/go-work regress auto`, `/go-work retro auto`) whenever you want continuous autonomous execution for the current session only (never persisted to config or handoffs). It estimates or honors a hard cumulative `call_cap`, resolves reversible choices autonomously, and stays **local-only by default** — pushes, deploys, and final milestone sign-off always stay with you.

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

For manual upgrades, replace the entire Skill directory from the verified release to avoid stale references or nested `go-work/go-work/` copies. Check the 11-file list and links below. Preserve `~/.config/go-work/` and keep old bridge state separate.

</details>

### 2. Run `/go-work` in Any Git or SVN Repo

Invoke `/go-work` in your AI coding session. On first run, it asks **at most 2 plain-language questions** (plus an SVN isolation choice in SVN repos) and saves defaults to `~/.config/go-work/config.json` (with optional per-repo overrides in ignored `local/go-work.json`).

### 3. Add `ai-bridge-mcp` (Standard Bridge · Cross-Model Pairing & Live Dashboard)

`npx skills add` installs only the Skill. Install `ai-bridge-mcp` to unlock isolated Git worktrees, Leader Patch Lease, cross-model flagship review, and the live `ai-bridge-watch` dashboard.

- **Prerequisites**: macOS, Linux (POSIX), or native Windows (no WSL2); Python >= 3.9 (stdlib only); authenticated CLI(s) for enabled engines; Git >= 2.30 recommended (>= 2.20 supported; Windows uses Git for Windows + `py -3`).
- **Not using Antigravity (`agy`)?** Replace the `agy mcp add ...` line below with your host's registration command from the collapsible block right underneath (otherwise `set -e` stops before creating `watch`/`wait` symlinks). Want Full-Power right away? Install here first or swap in the registration command from [Full-Power Setup](#full-power-setup-recommended-for-trusted-local-repos).

Verify the 40-character commit SHA for `v2.2.0` through an independent trusted source. Export it as `GO_WORK_SHA` in Bash or zsh, or set `$env:GO_WORK_SHA` in PowerShell. Each script checks the tag against that SHA before checkout.

**Fresh install · macOS and Linux (Bash / zsh)** — Put `~/.local/bin` on `PATH` and restart your AI session after installation.

```bash
( set -euo pipefail
  EXPECTED_SHA="${GO_WORK_SHA:?Set GO_WORK_SHA to the verified v2.2.0 release commit SHA}"
  test "${#EXPECTED_SHA}" -eq 40
  test -z "${EXPECTED_SHA//[0123456789abcdef]/}"
  git clone --no-checkout --branch v2.2.0 --depth 1 https://github.com/AiTaste/go-work.git "$HOME/.local/share/go-work"
  test "$(git -C "$HOME/.local/share/go-work" rev-parse 'v2.2.0^{commit}')" = "$EXPECTED_SHA"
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

See [`mcp/ai-bridge-mcp/README.md`](mcp/ai-bridge-mcp/README.md#quick-setup) for all 5 engines and custom stdio configs.

</details>

<details>
<summary><strong>Fresh install · Windows (PowerShell)</strong> — click to expand SHA-verified install &amp; shim script</summary>

Set `$env:GO_WORK_SHA` to the verified `v2.2.0` commit SHA. Add `"$env:LOCALAPPDATA\go-work\bin"` to your user `PATH` and restart your AI session once. If using Claude Code, Codex CLI, or OpenCode instead of `agy`, swap only the `agy mcp add` prefix and `--mode` flag on the last line while keeping `py -3 "$env:LOCALAPPDATA\go-work\mcp\ai-bridge-mcp\server.py"`:

```powershell
& {
    $ErrorActionPreference = 'Stop'
    $expectedSha = [string]$env:GO_WORK_SHA
    if (-not $expectedSha) { throw 'Set GO_WORK_SHA to the verified v2.2.0 release commit SHA' }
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
    agy mcp add ai-codex -- py -3 "$env:LOCALAPPDATA\go-work\mcp\ai-bridge-mcp\server.py" --mode codex
    if ($LASTEXITCODE -ne 0) { throw 'Registration failed' }
}
```

</details>

<details>
<summary><strong>Upgrade an existing installation (clean checkout only)</strong></summary>

**From `v2.1.x` / `v2.0.x`.** [Settle pending reviews](#whats-new-in-v220) before switching versions. Stop dispatch, drain jobs, settle pending releases and stop the server. Keep `state/v2` and upgrade the bridge, Skill and helpers together before restarting. If upgrading from pre-`v2.1.4` with `AI_BRIDGE_ALLOW_FULL_ACCESS=1`, recheck `--mode both` (newly exposes `agy_land_full_access`) and `--mode all` (also exposes `opencode_land_full_access`) and your Host engine selection before restarting. Settle pending approvals bound to bracketless all-zero `GO` reviews before rolling back to `v2.1.0`/`v2.1.1`; downgrading from `v2.2.0`/`v2.1.x` to `v2.0.2` requires a preserved separate compatible state directory because `v2.0.2` rejects non-adjacent delta receipts and `v2.1.x+` review contract echoes.

**Breaking upgrade from `state/v1.11` to `state/v2`.** Stop dispatch. With the old bridge still using `v1.11` state, drain all jobs and child processes, settle leases and pending releases, and resolve every unmerged candidate. If any remain unresolved, pause the upgrade and preserve the worktrees. Stop the old server and helpers. Never run v1.11 and v2 concurrently on the same repository. Keep the old state separate and follow the [upgrade procedure](mcp/ai-bridge-mcp/README.md#register-as-an-mcp-server).

**macOS / Linux (Bash / zsh)** — Set `GO_WORK_SHA` to the verified `v2.2.0` commit SHA.

```bash
( set -euo pipefail
  EXPECTED_SHA="${GO_WORK_SHA:?Set GO_WORK_SHA to the verified v2.2.0 release commit SHA}"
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

**Windows (PowerShell)** — Set `$env:GO_WORK_SHA` to the verified `v2.2.0` commit SHA.

```powershell
& {
    $ErrorActionPreference = 'Stop'
    $expectedSha = [string]$env:GO_WORK_SHA
    if (-not $expectedSha) { throw 'Set GO_WORK_SHA to the verified v2.2.0 release commit SHA' }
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

After updating the checkout and `watch`/`wait` shims, upgrade the Skill (including references) to the same release, restart the bridge server and AI client sessions, and verify live schemas via `tools/list`. Preserve `~/.config/go-work/` and keep old `v1.11` state separate.

</details>

---

## Full-Power Setup (Recommended for Trusted Local Repos)

This is how `go-work` v2.2.0 is meant to fly on your own trusted local repositories. Instead of manually copying patches, running Host merges by hand, or cleaning worktrees one by one, Full-Power unlocks:

- **Delegated Host Landing & Blind Verification (`mcp-full`)** — `candidate_approve` + `<e>_land_full_access` (`codex`, `claude`, `agy`, `opencode`) merge reviewed slices, run real Host integration suites, and execute full-access mutation-checked blind Verify with zero manual handoff prompts.
- **One-Step Managed Auto-Cleanup** — Ready candidates land cleanly and self-clean under the managed landing lock (`auto_cleanup_merged=true` with `landing_confirmed` crash recovery).
- **Zero-Interference Parallelism** — A private external `AI_BRIDGE_WORKTREE_ROOT` keeps your repo tree spotless while up to 16 detached Workers and independent flagship Reviewers run concurrently.
- **Anti-Infinite-Loop Fuse (`AI_BRIDGE_REWORK_CAP=3`)** — Allows normal 1–3 rounds of rework per slice without interruption, then hard-stops runaway rework loops before they burn budget.

> [!WARNING]
> **Trusted local repositories only.** `AI_BRIDGE_ALLOW_FULL_ACCESS=1` lets Host landing/verify jobs run without an OS sandbox under your user privileges (Workers stay sandboxed by default). Never enable full access or write-network opt-ins on unfamiliar repos or external PRs. `allowed_paths`, digest-bound `candidate_approve`, managed locks, required independent review, and human final sign-off stay 100% active.

### Step 1 · Merge into `~/.config/go-work/config.json`

Keep your own `leader_model`, and merge these keys (optionally add `"default_call_cap": 30` and `"worker_timeout_sec": 7200` for large multi-module milestones):

```json
{
  "mode": "mcp",
  "small_task_policy": "auto",
  "worker_model": "gpt-6.1-sol",
  "worker_reasoning": "high",
  "mcp_bridge": "ai-codex",
  "host_integrator": "mcp-full"
}
```

- `small_task_policy: "auto"` enables guarded low-risk direct edits (separate from unattended `/go-work auto`).
- `host_integrator: "mcp-full"` applies to **Codex**, **Claude**, **AGY**, and **OpenCode** bridges (AGY hooks and OpenCode inherited configs/MCP stay unsealed — trusted local repos only; for DeepSeek setups, keep `"host_integrator": "auto"`).

### Step 2 · Register the Bridge with Full-Power Env Vars

The standard preset sets **4 environment variables** (2 core settings and 2 throughput/safety controls).

If nvm, pyenv or PostgreSQL tools live outside the system PATH, the operator can set `AI_BRIDGE_PATH` in the bridge launch environment. It **replaces PATH**. Include every required trusted absolute tool directory, including system tools. Never read this value from repo config.

**macOS / Linux (`agy` + Codex example)** — If `ai-codex` is already registered, remove or update the existing registration in its original scope first, then restart your AI session:

```bash
mkdir -p "$HOME/.cache/gw-wt"
chmod 700 "$HOME/.cache/gw-wt"
agy mcp add \
  --env AI_BRIDGE_WORKTREE_ROOT="$HOME/.cache/gw-wt" \
  --env AI_BRIDGE_ALLOW_FULL_ACCESS=1 \
  --env AI_BRIDGE_MAX_CONCURRENT_JOBS=16 \
  --env AI_BRIDGE_REWORK_CAP=3 \
  ai-codex -- python3 "$HOME/.local/share/go-work/mcp/ai-bridge-mcp/server.py" --mode codex
```

| Setting | Role | Notes |
|---|---|---|
| `AI_BRIDGE_WORKTREE_ROOT` | **Core** | Private external directory (`chmod 700` on POSIX) so parallel worktrees never collide with repo builds or scans |
| `AI_BRIDGE_ALLOW_FULL_ACCESS=1` | **Core** | Unlocks `candidate_approve` and `<e>_land_full_access` (Codex / Claude / AGY / OpenCode; paired with `"host_integrator": "mcp-full"`) |
| `AI_BRIDGE_MAX_CONCURRENT_JOBS=16` | **Recommended** | Doubles detached parallel slots from default `8` (max `32`, covers Workers + Reviews + Host) |
| `AI_BRIDGE_REWORK_CAP=3` | **Recommended** | Per-worktree hard fuse: warns at 3 resumes and blocks the 4th unless explicitly overridden with a reason |
| `AI_BRIDGE_CODEX_WRITE_NETWORK=1` | *Optional opt-in* | Add only if sandboxed Codex tests need local loopback sockets (note: also permits outbound network inside Codex sandbox) |

**Using another host CLI or Windows?**
- **Claude Code / Codex CLI / OpenCode**: swap `agy mcp add` for `claude mcp add --scope user`, `codex mcp add`, or `opencode mcp add --global` (keeping `ai-codex` and `--mode codex` for the Codex backend; to use Claude as the backend instead, register `ai-claude` + `--mode claude` and set `"mcp_bridge": "ai-claude"` and `"worker_model": "claude-opus-5-5"` in `config.json`).
- **Mixed engines on one MCP service (e.g., Codex Workers/Reviews + AGY or OpenCode Host)**: Mode A requires every bridge tool for a repository to come from **one** service — do not split Workers and Landing across two separate MCP servers. Pass comma-separated engines on that single registration (for example `--mode codex,agy` on `ai-codex`), keep `"mcp_bridge": "ai-codex"` in `config.json`, optionally set per-engine defaults such as `AI_BRIDGE_AGY_MODEL` / `AI_BRIDGE_AGY_EFFORT`, and state your preferred Host tool (for example `agy_land_full_access`) in your user instructions or turn prompt (the bridge and Skill never auto-switch Host engines). Restrict `agy`/`opencode` to trusted repositories; see [Mixed-engine single-service Host](mcp/ai-bridge-mcp/README.md#mixed-engine-single-service-host).
- **Windows (PowerShell)**: create a user-owned private directory **outside `%LOCALAPPDATA%` and `%TEMP%`** (for example `D:\gw-wt` with private ACL, no junctions) so Codex's Windows sandbox accepts it, set the same 4 env vars, and use `py -3 "$env:LOCALAPPDATA\go-work\mcp\ai-bridge-mcp\server.py" --mode codex` — see [Windows PowerShell full-access registration](mcp/ai-bridge-mcp/README.md#windows-powershell-install-upgrade-shims--registration).

<details>
<summary><strong>Optional Big-Repo / Monorepo Tuning</strong> (only if you actually hit a default ceiling)</summary>

All variables use the `AI_BRIDGE_` prefix. See [Operator Limits](mcp/ai-bridge-mcp/README.md#operator-limits) and [Optional Environment Variables](mcp/ai-bridge-mcp/README.md#optional-environment-variables) for defaults and hard bounds:

| Symptom in huge repos | Env vars to raise |
|---|---|
| Large changed diffs fail digest scan | `AI_BRIDGE_MAX_DIGEST_BYTES` (e.g. `4294967296`) |
| Massive tracked file counts | `AI_BRIDGE_MAX_RAW_MANIFEST_BYTES`, `AI_BRIDGE_MAX_RAW_MANIFEST_FILES` |
| Very large test logs / review output | `AI_BRIDGE_MAX_DIAG_BYTES`, `AI_BRIDGE_MAX_ANSWER_BYTES` |
| Broad multi-module slices or batches | `AI_BRIDGE_MAX_ALLOWED_PATHS` (default `256`), `AI_BRIDGE_MAX_LAND_CANDIDATES` (default `32`) |
| Multi-hour builds or heavy audits | `AI_BRIDGE_MAX_TIMEOUT_SEC`, `AI_BRIDGE_MAX_READ_TIMEOUT_SEC`, `AI_BRIDGE_MAX_ASK_TIMEOUT_SEC` |
| Heavy parallel CPU/RAM contention | `AI_BRIDGE_RESOURCE_PROFILE=balanced` (or `low-impact`; default is `off`) |

</details>

### Step 3 · Restart, Verify & Launch

1. **Restart** your AI client session once and confirm `initialize` reports `serverInfo.version == "2.2.0"` and `tools/list` exposes `worktree_prepare_patch`, `worktree_seal_patch`, `candidate_approve` (with `dismissed_contrived`), and `<e>_land_full_access` for your enabled Host engine (`codex`, `claude`, `agy`, or `opencode`).
2. **Run `/go-work auto <your goal>`** in any trusted local Git repo on a named branch (with `local/` git-ignored and untracked). `auto_cleanup_merged=true` is passed automatically by the Skill during managed landings — no extra env var required.

---

## Supported Tools, Engines & Platforms

### Agent Skill Hosts
Works with **Claude Code**, **Codex**, **Antigravity (`agy`)**, **Cursor**, **Windsurf**, **OpenCode**, and **GitHub Copilot** on **Git** and **SVN** across **macOS, Linux, and native Windows**.

### `ai-bridge-mcp` Engines & Built-in Default Presets

| Engine (`--mode`) | CLI Binary | Default Model | Isolation Tier |
|---|---|---|---|
| **Codex (`codex`)** | `codex` | `gpt-6.1-sol` (`high`) | Tier 1 — OS sandbox + sealed config/rules (offline by default) |
| **Claude Code (`claude`)** | `claude` | `claude-opus-5-5` (`high`) | Tier 1 — OS shell sandbox + disabled hooks/MCP inheritance |
| **Antigravity (`agy`)** | `agy` | `gemini-4-neon-high` (`high`) | Tier 1.5 — OS sandbox (trusted repos only; workspace hooks unsealed) |
| **OpenCode (`opencode`)** | `opencode` | `anthropic/claude-opus-5-5` (`high`) | Tier 2 — Fail-closed by default; app-policy read-only & **unsandboxed** write opt-ins (no OS kernel filesystem sandbox) |
| **DeepSeek Harness (`deepseek`)** | `dsh` | `deepseek-flash-max` (`high`) | Tier 2 — Fail-closed by default; isolation depends on explicit operator-verified read-only/write profiles |

Routine Worker floor: `gpt-6.1-sol medium` (qualified medium needs no warning); built-in default remains `gpt-6.1-sol high`. Leader retains flagship high/xhigh warning and risk confirmation. Primary, Delta, and Milestone Final Independent Reviewers strictly require flagship high/xhigh, with no downgrade; see [Strong-Model Requirement & Weak-Model Warning](skills/go-work/references/setup.md#strong-model-requirement--weak-model-warning).

---

## Built-In Engineering Guardrails

- **4 Core Ledgers + Optional Tier-R Hosts**: Durable rules in `AGENTS.md`, compact wave-archived handoffs (~20 KB) in ignored `local/`, immutable evidence-bound acceptance in `local/<phase>-criteria.json`, one repo-wide Regression Matrix, and Tier-R Hosts only for remote/multi-host/device projects.
- **Bounded convergence.** One cumulative `call_cap` covers all rounds. No self-top-ups or P2 rework. Only unlanded, non-small medium/high-risk slices can earn up to two extensions within the shared 100 non-test / 300 total line budget. Normally current P1 IDs `C` must be a subset of prior IDs `P`. The one-shot exception requires independent proof that the repair fixed every prior P1 (`F=P`, `|P|>=2`) and caused the sole fresh P1 (`|C|=1`). Both consecutive rounds must have zero P0s and zero evidence gaps. The next round cannot halve one ID and still have a blocker. Bloat limits and separate final review and Verify caps still apply. Auto continues independent work around local `blocked` slices. Rollbacks or external failures stop work immediately without retries.
- **Supply-Chain & Workspace Safety**: Pure Python stdlib (zero third-party dependencies). The Skill never downloads external code, installs packages, or edits your MCP config on its own; untrusted repos default to read-only sealed Tier-1 Codex/Claude bridges or sealed native read-only agents (never `agy`); `local/` is anti-leak checked before every write; external/privileged actions require fresh human authorization.
- **Honest Verification & Human Sign-Off**: Separates local unit/integration counts, contract checks, and live target evidence; supports Requirements-First blind verification for critical UI/user flows; keeps final milestone sign-off strictly with you.

---

## Documentation Map

The 11 Skill files total 127,556 UTF-8 bytes (71,057 bytes for the Git Mode A hot read set). Tests enforce a 138,000-byte package budget, per-file limits, and seven read-set limits.

| Guide | What it covers |
|---|---|
| [skills/go-work/SKILL.md](skills/go-work/SKILL.md) | Conditional entry kernel (≤15,000 UTF-8 bytes) |
| [mcp/ai-bridge-mcp/README.md](mcp/ai-bridge-mcp/README.md) | Full MCP bridge manual: 5 engines, tool schemas, env vars, `doctor.py`/`native.py` utilities, security boundaries, and tests |
| [skills/go-work/references/setup.md](skills/go-work/references/setup.md) | Onboarding, config schema, strong-model rules, and outage fallback |
| [skills/go-work/references/handoff-and-tables.md](skills/go-work/references/handoff-and-tables.md) | 4 Core Ledgers, wave compaction, Design Briefs, Review Severity Rubric, immutable criteria, and closeout |
| [skills/go-work/references/mode-a-bridge.md](skills/go-work/references/mode-a-bridge.md) | Mode A: live v2 schemas, Patch Lease, worktrees, review binding, approvals, and managed Host cleanup |
| [skills/go-work/references/mode-b-native.md](skills/go-work/references/mode-b-native.md) | Mode B: generic native CLI execution and Git isolation |
| [skills/go-work/references/vcs-svn.md](skills/go-work/references/vcs-svn.md) | SVN only: isolation, integration, verification, and publication boundaries |
| [skills/go-work/references/host-local.md](skills/go-work/references/host-local.md) · [host-remote.md](skills/go-work/references/host-remote.md) | Local Host landing, Step 0 pre-check, Two-Speed Verify, sharded testing, blind evaluation, and Tier-R remote/device checks |
| [skills/go-work/references/host-windows.md](skills/go-work/references/host-windows.md) | Windows hosts only — PowerShell, private ACLs, NTFS junctions, caches, and diagnostics |
| [skills/go-work/references/regress.md](skills/go-work/references/regress.md) · [retro.md](skills/go-work/references/retro.md) | `/go-work regress` scenario matrix and `/go-work retro` engineering retrospective playbooks |
| [CHANGELOG.md](CHANGELOG.md) | Version-by-version release notes |

---

## License

[MIT](LICENSE)
