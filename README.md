# go-work

**Turn your AI coding agent into a disciplined engineering team — with isolated Git worktrees & SVN workspaces, cross-model code review, and cross-session handoffs.**

English · [简体中文](README.zh-CN.md)

[![Release](https://img.shields.io/badge/release-v1.13.0-blue)](CHANGELOG.md)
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

**Auto Mode** requires an explicit request and lasts only for this session. First use saves detected defaults. Future sessions still require opt-in.

- `/go-work auto` estimates a cumulative `call_cap` after planning, honors a cap you give this turn and makes reversible decisions as work proceeds. Invoking it mid-session switches seamlessly for the rest of the session while preserving the existing budget, spend and in-flight worktrees. Kickoff, switch and pivot notices never pause the run. At either call or landing limit it hands off without adding budget.
- `/go-work regress auto` runs safe local suites and reports skipped checks and partial coverage.
- `/go-work retro auto` applies and verifies safe, evidence-backed improvements. Normal closeout never runs a retro automatically.

The final summary explains decisions and remaining human steps. Trust, sandbox, independent review and manual landing rules still apply. Pushes, deployments and milestone sign-off stay with you.

---

## Quick Start

> **Upgrading the bridge?** The four-tool interface was introduced in `v1.11.0`. Follow the [upgrade procedure](mcp/ai-bridge-mcp/README.md#register-as-an-mcp-server) before replacing the Skill.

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

**From v1.11.0, v1.11.1, or v1.12.0**, keep the same state base. A fresh base is only needed when crossing a state format boundary.

**Before upgrading**, stop dispatch and drain all jobs and child processes with the old version. Reconcile results and resolve pending candidates. If you cannot confirm that all work has settled, pause the upgrade. Then stop the old server, clients and helpers. Preserve the old installation, worktrees, snapshots, receipts and private state. Never share state across versions with different state formats.

**Verify the release.** Once published, obtain the `v1.13.0` release commit SHA from an independent trusted source. Set `GO_WORK_SHA` (PowerShell `$env:GO_WORK_SHA`) to all 40 lowercase hex digits. Never derive it from the tag being checked. Run just one block for your platform, either a fresh install or the upgrade below. Fresh installs also register `ai-codex` and install `ai-bridge-watch` and `ai-bridge-wait`.

**Fresh install · macOS and Linux (Bash / zsh)** — Put `~/.local/bin` on `PATH` and restart your AI session once:

```bash
( set -euo pipefail
  EXPECTED_SHA="${GO_WORK_SHA:?Set GO_WORK_SHA to the verified v1.13.0 release commit SHA}"
  test "${#EXPECTED_SHA}" -eq 40
  test -z "${EXPECTED_SHA//[0123456789abcdef]/}"
  git clone --no-checkout --branch v1.13.0 --depth 1 https://github.com/AiTaste/go-work.git "$HOME/.local/share/go-work"
  test "$(git -C "$HOME/.local/share/go-work" rev-parse 'v1.13.0^{commit}')" = "$EXPECTED_SHA"
  git -C "$HOME/.local/share/go-work" checkout --detach "$EXPECTED_SHA"
  agy mcp add ai-codex -- python3 "$HOME/.local/share/go-work/mcp/ai-bridge-mcp/server.py" --mode codex
  mkdir -p "$HOME/.local/bin"
  chmod +x "$HOME/.local/share/go-work/mcp/ai-bridge-mcp/watch.py" "$HOME/.local/share/go-work/mcp/ai-bridge-mcp/wait.py"
  ln -sf "$HOME/.local/share/go-work/mcp/ai-bridge-mcp/watch.py" "$HOME/.local/bin/ai-bridge-watch"
  ln -sf "$HOME/.local/share/go-work/mcp/ai-bridge-mcp/wait.py" "$HOME/.local/bin/ai-bridge-wait"
)
```

<details>
<summary><strong>Fresh install · Windows (PowerShell)</strong> — click to expand SHA-verified install &amp; shim script</summary>

Add `"$env:LOCALAPPDATA\go-work\bin"` to your user `PATH` and restart your AI session once:

```powershell
& {
    $ErrorActionPreference = 'Stop'
    $expectedSha = [string]$env:GO_WORK_SHA
    if ($expectedSha -cnotmatch '\A[0-9a-f]{40}\z') { throw 'Set GO_WORK_SHA to the verified v1.13.0 release commit SHA' }
    if (-not $env:LOCALAPPDATA) { throw 'LOCALAPPDATA is required' }
    $repo = "$env:LOCALAPPDATA\go-work"
    git clone -c core.autocrlf=false --no-checkout --branch v1.13.0 --depth 1 https://github.com/AiTaste/go-work.git "$env:LOCALAPPDATA\go-work"
    if ($LASTEXITCODE -ne 0) { throw 'Clone failed' }
    $actualSha = git -C $repo rev-parse 'v1.13.0^{commit}'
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

**macOS / Linux (Bash / zsh)**

```bash
( set -euo pipefail
  EXPECTED_SHA="${GO_WORK_SHA:?Set GO_WORK_SHA to the verified v1.13.0 release commit SHA}"
  test "${#EXPECTED_SHA}" -eq 40
  test -z "${EXPECTED_SHA//[0123456789abcdef]/}"
  dirty="$(git -C "$HOME/.local/share/go-work" status --short)"
  test -z "$dirty"
  git -C "$HOME/.local/share/go-work" fetch --tags --depth 1 origin tag v1.13.0
  test "$(git -C "$HOME/.local/share/go-work" rev-parse 'v1.13.0^{commit}')" = "$EXPECTED_SHA"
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
    if ($expectedSha -cnotmatch '\A[0-9a-f]{40}\z') { throw 'Set GO_WORK_SHA to the verified v1.13.0 release commit SHA' }
    if (-not $env:LOCALAPPDATA) { throw 'LOCALAPPDATA is required' }
    $repo = "$env:LOCALAPPDATA\go-work"
    if (-not (Test-Path -LiteralPath "$repo\.git" -PathType Container)) { throw 'Missing go-work checkout' }
    $dirty = git -C $repo status --short
    if ($LASTEXITCODE -ne 0 -or $dirty) { throw 'A clean checkout is required' }
    git -C $repo fetch --tags --depth 1 origin tag v1.13.0
    if ($LASTEXITCODE -ne 0) { throw 'Fetch failed' }
    $actualSha = git -C $repo rev-parse 'v1.13.0^{commit}'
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

The upgrade updates the checkout and both helpers. Update the Skill (including references), callers and prompts to the same release. Verify registration paths and permissions. When migrating from before v1.11, set a fresh private `AI_BRIDGE_STATE_DIR` for the server and its utilities. Restart the bridge server and client sessions, then check live schemas with `tools/list` before dispatch. For rollback, drain again, restore matching components and their own state, and restart.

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

## What's New in `v1.13.0`

- **Interactive Windows dashboard** — On supported native Windows consoles and ConPTY terminals, use `ai-bridge-watch` keyboard controls and quit with `Ctrl+C` or `q`. Redirected output still shows one snapshot per second.
- **Shared dependencies on Windows** — Worktrees can use ignored local-drive NTFS directory junctions for shared folders such as `node_modules`. Two-phase `worktree_cleanup` validates the tree first, then removes the junction without touching its target.
- **Windows runtime** — Python children default to UTF-8, Git uses `core.longpaths=true`, and the bridge can settle a Job Object faster when processes survive a dead leader. Only Windows hosts load [host-windows.md](skills/go-work/references/host-windows.md).
- **Reviews across waves** — The Review Severity Rubric ties severity to the approved contract and evidence. The cross-wave 2-Strike rule calls for revisiting the premise after two matching rounds, or immediately for a confirmed raw-input end-to-end regression.
- **Landing and rollback** — The mandatory `<3s` Step 0 Fail-Fast Environment Pre-Check catches environment blockers before merges or heavy tests. After a rollback, staging or committing unchanged pre-existing edits preserves `resume_scope_ok` under narrowed rework rules. Out-of-scope edits still block approval.

The four bridge tools and the `v1.11` state directory are unchanged.

Each enabled engine exposes just four ordinary tools. Use `<engine>_read` for questions and reviews or `<engine>_write` to edit an isolated Git worktree. Every model call is detached. With the returned `job_id`, follow `wait_hint` to run `ai-bridge-wait`, then get the result with the owning engine’s `<engine>_status`. Use its `<engine>_cancel` to stop early.

- **Questions and reviews** — `kind="ask"` is read-only and works outside Git. On success, check `answer`, its original length (`answer_full_chars`) and the clipping flag (`answer_truncated`). An answer cannot count as GO evidence. Use `kind="review"` to review Git changes.
- **Progress and privacy** — `ai-bridge-watch` distinguishes `[ASK]`, `[REVIEW]` and `[TASK]`. Ordinary logs, the dashboard and recent jobs omit prompts, answers and raw output.

<details>
<summary>Mode A schema checklist</summary>

Require `serverInfo.version >= 1.11.0` when available. Always check `tools/list` for the four ordinary tools and three shared tools `workspace_status`, `candidate_inspect` and `worktree_cleanup`. Reject mismatches in both directions and stop before dispatch. No aliases, field stripping or silent fallback.

- `<engine>_read` requires `kind` and `cwd`. The server validates fields by presence. Beyond common options, `ask` takes only a nonblank `prompt`. A `review` rejects `prompt` and accepts optional `instructions`, `expected_digest` and at most one of `uncommitted`, `base`, `commit` or `since_snapshot`.
- `<engine>_write` requires `prompt` and `repo_path`. Options include `base_ref`, `branch_name`, `worktree_root`, `keep_worktree`, `allowed_paths`, `resume_worktree`, `expected_digest`, `allow_extra_rework` and `extra_rework_reason`. Both read and write accept `model`, `effort` (`reasoning_effort` for Codex), `title` and `timeout_sec`.
- `<engine>_status` and `<engine>_cancel` require `job_id`. Status accepts `wait_sec`. Cancel accepts `graceful` and `drain_sec`.

</details>

Read the full release history in **[CHANGELOG.md](CHANGELOG.md)**.

---

## Documentation Map

| Guide | What it covers |
|---|---|
| [skills/go-work/SKILL.md](skills/go-work/SKILL.md) | Core workflow specification (~12 KB) |
| [mcp/ai-bridge-mcp/README.md](mcp/ai-bridge-mcp/README.md) | Full MCP bridge setup, all 5 engines, tool schemas, env vars, security boundaries, and tests |
| [skills/go-work/references/setup.md](skills/go-work/references/setup.md) | Onboarding, config schema, Mode A capability checks, and outage fallback |
| [skills/go-work/references/handoff-and-tables.md](skills/go-work/references/handoff-and-tables.md) | 4 Core Ledgers, conditional Design Briefs, Review Severity Rubric, immutable criteria, and Step 5 closeout |
| [skills/go-work/references/vcs-and-mode-b.md](skills/go-work/references/vcs-and-mode-b.md) | Git/SVN isolation matrix, Mode A micro-rework cheatsheet, and Mode B `native_idle` guards |
| [skills/go-work/references/host-local.md](skills/go-work/references/host-local.md) · [host-remote.md](skills/go-work/references/host-remote.md) | Local Host landing with the Step 0 environment pre-check, verify-only blind evaluation, and optional Tier-R remote/device checks |
| [skills/go-work/references/host-windows.md](skills/go-work/references/host-windows.md) | Windows hosts only — PowerShell, junctions, caches and diagnostics |
| [skills/go-work/references/regress.md](skills/go-work/references/regress.md) · [retro.md](skills/go-work/references/retro.md) | `/go-work regress` scenario matrix and `/go-work retro` engineering retrospective playbooks |
| [CHANGELOG.md](CHANGELOG.md) | Version-by-version release notes |

---

## License

[MIT](LICENSE)
