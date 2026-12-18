# go-work

**Turn your AI coding agent into a disciplined engineering team — with isolated Git worktrees & SVN workspaces, cross-model code review, and cross-session handoffs.**

English · [简体中文](README.zh-CN.md)

[![Release](https://img.shields.io/badge/release-v1.10.0-blue)](CHANGELOG.md)
[![License: MIT](https://img.shields.io/badge/license-MIT-green)](LICENSE)
[![Platforms](https://img.shields.io/badge/platforms-macOS%20%7C%20Linux%20%7C%20Windows-lightgrey)](mcp/ai-bridge-mcp/README.md)
[![Python](https://img.shields.io/badge/MCP%20bridge-Python%203.9%2B%20%7C%20zero--deps-informational)](mcp/ai-bridge-mcp/README.md)
[![VCS](https://img.shields.io/badge/VCS-Git%20%26%20SVN-orange)](skills/go-work/references/vcs-and-mode-b.md)

`go-work` is a portable **Agent Skill** plus an optional zero-dependency **MCP server (`ai-bridge-mcp`)** for **Claude Code, Codex, Antigravity, Cursor, Windsurf, OpenCode, and GitHub Copilot**.

Use it for multi-round features, refactors, and high-risk changes where a single chat session loses context, breaks `main`, or rubber-stamps its own bugs. Skip it for routine one-off edits.

---

## Why `go-work`?

| Pain point in ordinary AI coding sessions | How `go-work` fixes it |
|---|---|
| **Context bloat & multi-day amnesia** — Long projects overflow the context window; fresh chats forget decisions and what was actually verified. | **Cross-session handoffs & immutable criteria** — Tracks repo rules in `AGENTS.md`, dispatches and digests in ignored `local/` handoffs, and milestone sign-off in evidence-bound `criteria.json`. |
| **Self-review blind spots** — The same AI writes code and approves its own bugs, races, or weakened tests. | **Leader–Worker split & cross-model review** — Your main AI plans and reviews while isolated Workers implement, with risk-triggered independent second review (even across different models, e.g. Claude/Gemini + Codex). |
| **Messy parallel edits & scope drift** — Concurrent tasks collide in the working tree or silently touch unrelated files. | **Isolated Git worktrees & large-SVN strategies** — Parallel Git tasks stay out of your main checkout (SVN supports CoW clones, sparse checkouts, or disjoint directories + changelists); Git bridge mode adds `allowed_paths` out-of-scope detection (blocking GO/approval), `candidate_digest` tamper detection, and serialized landing locks. |
| **"Green in mock" ≠ shipped & working** — Offline sandbox mocks hide broken integrations, config drift, or real-target regressions. | **Layered real verification** — Fast slice checks in Workers, real post-merge integration on the Host, mixed-version compatibility gates, and on-demand `/go-work regress`. |
| **Token-burning polling & black-box runs** — Checking background agents burns tokens and hides progress. | **Zero-token wait & live dashboard** — `ai-bridge-wait` wakes on completion with zero model calls; `ai-bridge-watch` gives you a live `top`-style terminal view. |

---

## How It Works

```mermaid
flowchart LR
    U["You"] --> L["Leader AI<br/>Clarify · Slice · Freeze Contracts"]
    L --> W1["Worker 1<br/>Isolated Worktree / SVN"]
    L --> W2["Worker 2<br/>Isolated Worktree / SVN"]
    W1 --> R["Leader + Independent<br/>Cross-Model Review"]
    W2 --> R
    R -->|"P0/P1 found<br/>(bounded rework)"| W1
    R -->|"GO"| H["Host Integrator<br/>Merge & Real Verification"]
    H --> C["10-Second Summary<br/>+ Handoff / Sign-Off"]
    C --> U
```

Three slash commands cover the full lifecycle:

- **`/go-work`** — Plan, execute, review, and land a multi-round task (automatically detects tiny low-risk edits for a guarded fast lane).
- **`/go-work regress`** — Run your repository's scenario-level regression matrix (`auto:`, `live:`, `visual:`, `compat:`, `perf:`) without editing business code.
- **`/go-work retro`** — Run an evidence-based engineering retrospective to harden scripts, checks, and `AGENTS.md`.

---

## Quick Start

### 1. Install the `go-work` Skill (Zero Dependencies, Works Immediately)

- **Universal (`skills.sh` — works with Claude Code, Codex, Antigravity, Cursor, Windsurf, Copilot, OpenCode)**:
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

</details>

### 2. Run `/go-work` in Any Git or SVN Repo

Invoke `/go-work` in your AI coding session. On the first run, it asks **at most 2 plain-language questions** (plus an SVN isolation choice in SVN repos) and saves your defaults to `~/.config/go-work/config.json` (with optional per-project overrides in ignored `local/go-work.json`), so future sessions skip onboarding and respect your saved preferences.

### 3. (Optional) Add Cross-Model Pairing, Sandboxed Git Worktrees & Live Dashboard (`ai-bridge-mcp`)

`npx skills add` installs only the Skill. To pair your Leader AI with external CLI Workers (for example Antigravity + Codex, Claude Code + Codex, or single-tool Git users adding tamper detection and scope checks), install `ai-bridge-mcp`. Tier 1 engines (`codex`, `claude`) run in sealed OS sandboxes; see the isolation table below for Tier 1.5 and Tier 2 boundaries.

- **Prerequisites**: macOS, Linux (POSIX), or native Windows (no WSL2); Python >= 3.9 (zero third-party packages); authenticated CLI(s) for the engine(s) you enable; Git >= 2.30 recommended; Git >= 2.20 supported for core worktrees. On Windows, use Git for Windows and the `py -3` launcher.

Both blocks below verify the pinned `v1.10.0` release commit SHA (`10907207bdf07d2ce923ba4cad66dde64d7d6bea`) before checkout, register `ai-codex`, and install `ai-bridge-watch` and `ai-bridge-wait`.

**macOS and Linux (Bash / zsh)** — Put `~/.local/bin` on `PATH` and restart your AI session once:

```bash
( set -euo pipefail
  EXPECTED_SHA="10907207bdf07d2ce923ba4cad66dde64d7d6bea"
  git clone --no-checkout --branch v1.10.0 --depth 1 https://github.com/AiTaste/go-work.git "$HOME/.local/share/go-work"
  test "$(git -C "$HOME/.local/share/go-work" rev-parse 'v1.10.0^{commit}')" = "$EXPECTED_SHA"
  git -C "$HOME/.local/share/go-work" checkout --detach "$EXPECTED_SHA"
  agy mcp add ai-codex -- python3 "$HOME/.local/share/go-work/mcp/ai-bridge-mcp/server.py" --mode codex
  mkdir -p "$HOME/.local/bin"
  chmod +x "$HOME/.local/share/go-work/mcp/ai-bridge-mcp/watch.py" "$HOME/.local/share/go-work/mcp/ai-bridge-mcp/wait.py"
  ln -sf "$HOME/.local/share/go-work/mcp/ai-bridge-mcp/watch.py" "$HOME/.local/bin/ai-bridge-watch"
  ln -sf "$HOME/.local/share/go-work/mcp/ai-bridge-mcp/wait.py" "$HOME/.local/bin/ai-bridge-wait"
)
```

<details>
<summary><strong>Windows (PowerShell)</strong> — click to expand SHA-verified install &amp; shim script</summary>

Add `"$env:LOCALAPPDATA\go-work\bin"` to your user `PATH` and restart your AI session once:

```powershell
& {
    $ErrorActionPreference = 'Stop'
    $expectedSha = '10907207bdf07d2ce923ba4cad66dde64d7d6bea'
    if ($expectedSha -cnotmatch '\A[0-9a-f]{40}\z') { throw 'Invalid pinned v1.10.0 release commit SHA' }
    if (-not $env:LOCALAPPDATA) { throw 'LOCALAPPDATA is required' }
    $repo = "$env:LOCALAPPDATA\go-work"
    git clone -c core.autocrlf=false --no-checkout --branch v1.10.0 --depth 1 https://github.com/AiTaste/go-work.git "$env:LOCALAPPDATA\go-work"
    if ($LASTEXITCODE -ne 0) { throw 'Clone failed' }
    $actualSha = git -C $repo rev-parse 'v1.10.0^{commit}'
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

> Using **Claude Code**, **Codex CLI**, or **OpenCode** as your Leader (or pairing single-tool Git with `--mode codex` / `--mode claude`)? Adapt the `mcp add` host command and `--mode <engine>` flag using the examples in [`mcp/ai-bridge-mcp/README.md`](mcp/ai-bridge-mcp/README.md#quick-setup) (also covers upgrades, all 5 engines, the [Mode A tool & schema checklist](mcp/ai-bridge-mcp/README.md#exposed-tools-per-enabled-engine-e), optional Codex write-network access via `AI_BRIDGE_CODEX_WRITE_NETWORK=1` for loopback tests — which also permits outbound network inside the Codex sandbox — and optional full-access host landing).

---

## Two Modes, One Workflow

`go-work` adapts automatically to your environment when `mode` is `"auto"` (or follows your saved `"mcp"` / `"native"` setting):

| | Native Mode (Mode B) | Bridge Mode (Mode A · `ai-bridge-mcp`) |
|---|---|---|
| **Setup** | Zero install — Skill only | Local stdio Python MCP server (zero dependencies) |
| **Best for** | Zero-install use, **SVN repositories**, IDEs without a headless CLI (Cursor, Windsurf, Copilot), heavy native toolchains (Xcode, .NET/WPF) | **Cross-model pairing** (e.g. Claude/Antigravity + Codex) or **single-tool Git users** (Codex + `ai-codex`, Claude Code + `ai-claude`) wanting bridge-level tamper/scope checks |
| **Isolation** | Native Git worktrees with ownership sidecars; SVN CoW clones (ZFS, Btrfs, APFS, XFS), disjoint single-WC `svn changelist`, or sparse checkout | Detached Git worktrees, process-group / Windows Job Object cleanup, OS sandboxing on Tier 1/1.5 engines (Tier 2 fail-closed by default), `allowed_paths` out-of-scope detection blocking GO & full-access approval/landing (read-only review still allowed) |
| **Verification & UX** | Native subagents / sequential reviewers, public Git `native_idle` checks, shared landing locks | Cryptographic `candidate_digest` tamper detection, incremental micro-rework (`resume_worktree` + `since_snapshot`), zero-token `ai-bridge-wait`, `ai-bridge-watch` live dashboard |

---

## Supported Tools, Engines & Platforms

### Agent Skill Hosts
Works with **Claude Code**, **Codex**, **Antigravity (`agy`)**, **Cursor**, **Windsurf**, **OpenCode**, and **GitHub Copilot** on **Git** and **SVN**.

### `ai-bridge-mcp` Engines & Built-in Default Presets

| Engine (`--mode`) | CLI Binary | Default Model | Isolation Tier |
|---|---|---|---|
| **Codex (`codex`)** | `codex` | `gpt-6.1-sol` (`high`) | Tier 1 — OS sandbox + sealed config/rules (offline by default) |
| **Claude Code (`claude`)** | `claude` | `claude-opus-5-5` (`high`) | Tier 1 — OS shell sandbox + disabled hooks/MCP inheritance |
| **Antigravity (`agy`)** | `agy` | `gemini-4-neon-high` (`high`) | Tier 1.5 — OS sandbox (trusted repos; workspace hooks unsealed) |
| **OpenCode (`opencode`)** | `opencode` | `anthropic/claude-opus-5-5` (`high`) | Tier 2 — Fail-closed by default; app-policy read-only & **unsandboxed** write opt-ins (no OS kernel filesystem sandbox) |
| **DeepSeek Harness (`deepseek`)** | `dsh` | `deepseek-flash-max` (`high`) | Tier 2 — Fail-closed by default; isolation depends on explicit operator-verified read-only/write profiles |

---

## Built-In Engineering Guardrails

- **4 Core Ledgers + Optional Tier-R Hosts**: Keep durable repo rules in `AGENTS.md`, dispatches and review receipts in ignored `local/` handoffs, milestone acceptance in `local/<phase>-criteria.json`, and one repo-wide Regression Matrix (`docs/REGRESSION-MATRIX.md` or `local/regression-matrix.md`) — with optional remote/device host specs only when needed.
- **Smart sizing (Auto-Gear)**: Low-risk micro-edits (1–2 files, ≤50 lines) or strictly mechanical presentation/docs sync can use a guarded direct-edit path after idle and lock checks. Parallel work keeps isolated workspaces (Git worktrees or SVN isolation strategies) and high-risk work always gets independent second review.
- **Bounded rework & 2-Strike stops**: Bundles confirmed P0/P1 fixes into one rework loop (reserving a second rework only for unresolved security/data-loss P0), stops infinite review loops early, and challenges broken premises after two identical blockers.
- **Supply-chain & workspace safety**: Pure Python stdlib (zero third-party dependencies). The Skill never downloads external code, installs packages, or edits your MCP config on its own; untrusted repos default to read-only, `local/` is anti-leak checked before every write, Tier 2 engines stay fail-closed by default, and any privileged remote/host action requires explicit human authorization.
- **10-second closeout in your language**: No 40-character SHA dumps or raw logs in chat. Every round ends with a 3–5 bullet plain-language summary, plus a 5–10 line `/go-work` handoff prompt only when a fresh session is genuinely needed.

---

## What's New in `v1.10.0`

- **Schema-First & fresh evidence gates** — Freeze shared contracts before splitting tracks, verify real producer-to-consumer flows and raw normal/failing inputs, and batch compatible same-goal hotfixes safely.
- **Bridge preflight & resource controls** — Separate `required_actions` from `authorized_actions` (splitting `remote-read` and `credentialed`), return `wait_hint` on async starts, and opt into `AI_BRIDGE_NICE` / `AI_BRIDGE_BUILD_JOBS`.
- **Cleaner sibling inspection & POSIX launch cleanup** — Read-only `candidate_inspect` isolates unrelated settled sibling history in the same repo, and POSIX launch-failure cleanup preserves active child registration.

Read the full release history in **[CHANGELOG.md](CHANGELOG.md)**.

---

## Documentation Map

| Guide | What it covers |
|---|---|
| [skills/go-work/SKILL.md](skills/go-work/SKILL.md) | Core workflow specification (~12 KB) |
| [mcp/ai-bridge-mcp/README.md](mcp/ai-bridge-mcp/README.md) | Full MCP bridge setup, all 5 engines, tool schemas, env vars, security boundaries, and tests |
| [skills/go-work/references/setup.md](skills/go-work/references/setup.md) | Onboarding, config schema, Mode A capability checks, and outage fallback |
| [skills/go-work/references/handoff-and-tables.md](skills/go-work/references/handoff-and-tables.md) | 4 Core Ledgers, conditional Design Briefs, immutable criteria, and Step 5 closeout |
| [skills/go-work/references/vcs-and-mode-b.md](skills/go-work/references/vcs-and-mode-b.md) | Git/SVN isolation matrix, Mode A micro-rework cheatsheet, and Mode B `native_idle` guards |
| [skills/go-work/references/host-local.md](skills/go-work/references/host-local.md) · [host-remote.md](skills/go-work/references/host-remote.md) | Local Host landing, verify-only blind evaluation, and optional Tier-R remote/device checks |
| [skills/go-work/references/regress.md](skills/go-work/references/regress.md) · [retro.md](skills/go-work/references/retro.md) | `/go-work regress` scenario matrix and `/go-work retro` engineering retrospective playbooks |
| [CHANGELOG.md](CHANGELOG.md) | Version-by-version release notes |

---

## License

[MIT](LICENSE)
