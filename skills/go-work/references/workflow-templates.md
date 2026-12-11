# Workflow Templates & Reference

## 0. Local Configuration Schema (`~/.config/go-work/config.json`)

Persist per-machine defaults once so subsequent rounds never re-ask model/tool choices. Optional project-specific overrides live in VCS-ignored `local/go-work.json`.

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
- **Numeric bounds**: validate integer values after config merge (`max_landing_cycles` also accepts `"auto"`); missing values use defaults. Invalid types or out-of-range values fall back to the corresponding default with a warning naming the key and fallback (never silently clamp).

  | Key | Inclusive range | Default |
  |---|---|---|
  | `worker_timeout_sec` | `60..1800` | `1680` |
  | `default_call_cap` | `1..100` | `15` |
  | `max_landing_cycles` | `"auto"` or integer `1..33` | `"auto"` = `max(1, call_cap // 3)` |
  | `max_premerge_retries` | `0..10` | `2` |
- **Default flagship model presets** *(aligned with `ai-bridge-mcp` `runner.py`; always present these exact defaults during onboarding—never guess outdated model names from memory)*:
  | Engine | Default Bridge | Default Model | Default Effort |
  |---|---|---|---|
  | **Codex** | `ai-codex` | `gpt-6.1-sol` | `high` |
  | **Antigravity (`agy`)** | `ai-agy` | `gemini-4-neon-high` | `high` |
  | **Claude Code (`claude`)** | `ai-claude` | `claude-opus-5-5` | `high` |
  | **OpenCode (`opencode`)** | `ai-opencode` | `anthropic/claude-opus-5-5` | `high` |
  | **DeepSeek Harness (`dsh`)** | `ai-deepseek` | `deepseek-flash-max` | `high` |
- `mode`: `"auto"` (detect MCP bridge vs native), `"mcp"` (force Mode A), or `"native"` (force Mode B).
- `mcp_bridge`: `"none"` for native standalone agents, or `"ai-codex"` / `"ai-claude"` / `"ai-agy"` / `"ai-opencode"` / `"ai-deepseek"` when using `ai-bridge-mcp`.
- `svn_isolation`: `"auto"`, `"zfs-clone"`, `"btrfs-snapshot"`, `"reflink-clone"`, `"single-wc"`, or `"sparse"`.
- `default_call_cap` *(default `15`)*: per-session call cap baseline for single-cycle sprints or lightweight Mode B runs; for Mode A multi-cycle campaigns with `host_integrator: "auto"`, recommend `25` (2–3 full cycles) first in the session budget selector alongside `15` / `20` / `30`.
- `host_integrator` *(optional, user-level security setting — repo `AGENTS.md` / `local/go-work.json` may **never** override a user's `"manual"` setting or grant unapproved `push`/remote/production permission)*: `"auto"` *(default — automatically delegate post-GO **local** landing/verification to 1 isolated native subagent when supported, falling back to Block 2 when unsupported; external `git push`/remote deploy still require explicit user authorization; pairs with `/goal` for multi-hour unattended runs)*, `"subagent"` *(same as `"auto"`, explicit)*, `"mcp-full"` *(off by default — delegate landing to the bridge's no-sandbox `<engine>_land_full_access` tool; takes effect only if the MCP server was registered with `AI_BRIDGE_ALLOW_FULL_ACCESS=1`, otherwise falls back to `"auto"`)*, or `"manual"` *(always emit Block 2 for manual Host handoff)*. Existing configs omitting this key default to `"auto"`. On untrusted repositories, every non-manual value waits for the user's confirmation before running repository code on the host (SKILL.md untrusted repository gate).
- `max_landing_cycles` *(optional, default `"auto"`)*: initialize from the user-confirmed startup `call_cap` as `max(1, call_cap // 3)` (`15→5`, `20→6`, `25→8`, `30→10`); explicit config integer `1..33` overrides. AFK sessions derive from the AFK cap or `default_call_cap`. This is the hard cap on **completed** Host-Integrator landing cycles (`run_kind: landing` with `landing_status: landed`, whatever the `acceptance_verdict`; verify / diagnose runs do not count) per Leader session; each dispatch also counts as 1 call toward `call_cap`. When reached while Leader context is still healthy and the goal is unfinished, offer an interactive top-up before closing out.
- `max_premerge_retries` *(optional, default `2`)*: per-batch cap on candidate-caused pre-merge blocks (`landing_status: blocked`, `block_cause: candidate`, zero remote side effects); harness/env blocks count only toward `call_cap`, and no block increments `max_landing_cycles`. Any `rolled_back` / `remote_failed` aborts immediately for human decision without auto-retry (accounting: host-integrator.md §5).
- There is deliberately **no config key for AFK (unattended) mode**: only the user's instruction in the current session enables it (SKILL.md Fast Paths).

### 0a. First-Run Plain-Language Onboarding (No Config File Yet)
- **Plain words only**: speak everyday language in the user's language; never expose internal jargon or raw config keys ("Mode A", "Mode B", `mode=auto`, `mcp_bridge=none`, `timeout=1680s`, `svn_isolation`).
- **Interactive selector UI is mandatory when available**: present the questions through the host's multiple-choice tool (`ask_question`, `AskUserQuestion`, `request_user_input`); fall back to short plain text only when the host has none. Never dump a long text wall asking the user to type choices back.
- Keep options short, concrete, and tailored to the active host and detected local CLIs; the selector's built-in "Other / Write-in" covers custom models, proxy/wrapper scripts, and sandbox network opt-in. Ask at most **2 questions**:
  1. **How do you want to work?**
     - **Use my current AI tool directly** *(simplest, ready now, zero setup)*: current AI plans, delegates to native subagents/workspaces, and reviews → saves `mode: "native"`, `mcp_bridge: "none"`.
     - **Pair two AI tools across models** *(current AI plans & reviews while a paired CLI codes in isolated worktrees; I install & register the bridge and live dashboard for you, then you restart once)* → saves `mode: "mcp"` and the chosen bridge (e.g., `ai-codex`, `ai-claude`, `ai-agy`).
  2. **Preferred models**: 2–3 concise options built from the exact flagship presets in §0 (never guess or invent outdated model names), with one short parenthetical that Other/Write-in covers custom wrappers, sandbox network testing, another model, or `cli-default` (use the CLI's own default model when the flagship preset is not in the user's plan; not for OpenCode).
     - Planning/review (`leader_model`): the active high-reasoning session model (e.g., `gemini-4-neon-high` on Antigravity, `gpt-6.1-sol` (`high`) on Codex, `claude-opus-5-5` (`high`) on Claude Code).
     - Coding worker (`worker_model` / `worker_reasoning`, default effort `high`): the §0 preset for the chosen engine.
- Silently fill the remaining defaults (`worker_timeout_sec: 1680`, `default_call_cap: 15`, `svn_isolation: "auto"`, `host_integrator: "auto"`, `max_landing_cycles: "auto"`, `max_premerge_retries: 2`). Ask about SVN isolation **only** when the active repository is SVN; never mention SVN on a Git repo.
- Save to `~/.config/go-work/config.json`. If the user chose cross-model pairing and the bridge tools are not loaded, confirm once before modifying host MCP config, then run §0b yourself (clone the pinned release tag, detect CLI/PATH, register MCP, symlink `ai-bridge-watch` and `ai-bridge-wait`, self-check), leaving the user exactly **one** step: restart the AI session once. Show manual commands only when shell execution is unavailable or fails.

### 0b. Guided `ai-bridge-mcp`, `ai-bridge-watch` & `ai-bridge-wait` Setup (With Explicit User Approval & Pinned Release)
Only run host setup **after the user explicitly chooses cross-model pairing and approves the local changes** (cloning a pinned release tag into `$HOME/.local/share/go-work`, registering the MCP bridge in the host agent, and symlinking `$HOME/.local/bin/ai-bridge-watch` and `ai-bridge-wait`). Once approved, execute the steps cleanly yourself and self-check every piece so the user only needs to **restart the AI session once** to load the MCP tools.

Execute these steps in order:
1. **Check existing registration first**: run the active host's list command (`agy mcp list`, `codex mcp list`, `claude mcp list`, or `opencode mcp list`). If the chosen bridge (e.g., `ai-codex`, `ai-claude`, `ai-agy`) points to an existing `server.py`, inspect its actual checkout and capabilities BEFORE requesting a restart:
   - Standard path: require `git -C "$HOME/.local/share/go-work" describe --tags --exact-match HEAD` == `v1.5.0`; verify `server.py` exposes `<engine>_review_start` and `candidate_inspect`, `wait.py` exists, and both `ai-bridge-watch` / `ai-bridge-wait` symlinks resolve to the checkout's executables. Inspect source/tool schema without invoking an engine; a current tag alone is insufficient.
   - Already current at `v1.5.0` with all capabilities/links → skip install/registration, run Step 6 self-checks, then request **one** restart if tools are missing. If still missing after that restart, report an MCP load failure with the path/self-check evidence; never loop through install/restart again.
   - Older checkout (`v1.3.x` / `v1.4.x`) → Step 2's confirmed, clean-tree upgrade, then Step 5 and Step 6, THEN one restart. A missing capability/broken link on a current tag is a diagnosed setup defect: repair only with setup authorization, or report it; never treat it as another restart opportunity.
   - Custom/non-standard registered path → report the exact path and ask whether to upgrade it or re-register the standard path. Never silently overwrite it, reset it, or repoint its registration. Apply the same clean-tree, capability, and self-check gates to any explicitly approved custom upgrade.
2. **Fetch a pinned release of `ai-bridge-mcp` into a stable user path** *(macOS/Linux, Python >= 3.9; Git >= 2.30 recommended; Git >= 2.20 supported for core worktrees)*:
   - If `$HOME/.local/share/go-work/mcp/ai-bridge-mcp/server.py` does not exist, clone the pinned release tag (never an unpinned floating branch without user consent):
     ```bash
     git clone --branch v1.5.0 --depth 1 https://github.com/AiTaste/go-work.git "$HOME/.local/share/go-work"
     ```
   - If the standard checkout already exists at an older tag, confirm the upgrade **once** (reuse explicit upgrade approval already given), then inspect `git -C "$HOME/.local/share/go-work" status --short`. Require empty output; if dirty, stop and report local edits, never discard/stash/reset them automatically. With a clean checkout, execute:
     ```bash
     git -C "$HOME/.local/share/go-work" fetch --tags --depth 1 origin tag v1.5.0 && git -C "$HOME/.local/share/go-work" checkout --detach v1.5.0
     ```
     Preserve an existing correct registration, re-run Step 5 (chmod + BOTH symlinks) and Step 6 self-checks before requesting one restart. Unknown/untagged checkouts or an occupied path without the expected server require diagnosis and user choice, never overwrite.
   - *(Always install to `$HOME/.local/share/go-work` by default—do not point the MCP config at a temporary project checkout unless the user explicitly asks to develop against a local checkout. Users who want a specific commit or newer release tag can verify and switch tags explicitly.)*
3. **Auto-detect target CLI & non-standard `PATH`**:
   - Locate the target CLI (`command -v codex` / `claude` / `agy` / `opencode` / `dsh`) and its runtime (e.g., `node` for `codex`).
   - If the binary or its runtime lives outside `/usr/bin:/bin:/usr/sbin:/sbin` (such as `~/.nvm/...`, `/opt/homebrew/bin`, `/usr/local/bin`, or `~/.local/bin`), automatically pass `--env AI_BRIDGE_PATH="<detected_dirs>:/usr/bin:/bin:/usr/sbin:/sbin"` during MCP registration so non-interactive MCP processes always find both the CLI and its runtime after restart.
   - Apply optional user-requested env vars only when the user asks for them:
     - Custom wrapper/proxy script: `--env AI_BRIDGE_<ENGINE>_BIN="/path/to/wrapper"`
     - Required background process check: `--env AI_BRIDGE_REQUIRED_PROCESS="<process_name>"`
     - Codex write loopback/network opt-in (keep **OFF** by default unless the user explicitly opts in, and note it also enables outbound network in Codex's sandbox): `--env AI_BRIDGE_CODEX_WRITE_NETWORK=1`
4. **Register the MCP bridge using the active host's verified native syntax** *(if the user works on untrusted third-party repositories, prefer the Tier-1 `codex` / `claude` bridges)*:
   - **Antigravity (`agy`)** *(flags MUST come before `<name>`, `--` before `python3`)*:
     ```bash
     agy mcp add [--env KEY=VAL ...] ai-codex -- python3 "$HOME/.local/share/go-work/mcp/ai-bridge-mcp/server.py" --mode codex
     ```
   - **Codex (`codex`)**:
     ```bash
     codex mcp add [--env KEY=VAL ...] ai-agy -- python3 "$HOME/.local/share/go-work/mcp/ai-bridge-mcp/server.py" --mode agy
     ```
   - **Claude Code (`claude`)** *(user scope persists across repos; `-e` flags after `<name>`, `--` before `python3`)*:
     ```bash
     claude mcp add --scope user ai-codex [-e KEY=VAL ...] -- python3 "$HOME/.local/share/go-work/mcp/ai-bridge-mcp/server.py" --mode codex
     ```
   - **OpenCode 2.5.1 (`opencode`)** *(global registration persists across repos)*:
     ```bash
     opencode mcp add --global
     ```
     In the native prompts, name the server `ai-codex`, choose local/stdio, and enter `python3 "$HOME/.local/share/go-work/mcp/ai-bridge-mcp/server.py" --mode codex` with the stable absolute path expanded and any requested environment variables. Use the native registration flow rather than assuming another CLI's positional flags.
   - **Other hosts without an `mcp add` CLI**: if the host's MCP config file path is known, back it up and add the stdio server entry (`python3 "$HOME/.local/share/go-work/mcp/ai-bridge-mcp/server.py" --mode <engine>`) directly; otherwise display the minimal JSON/TOML snippet.
5. **Install the `ai-bridge-watch` dashboard and zero-token `ai-bridge-wait` automatically**:
   ```bash
   mkdir -p "$HOME/.local/bin"
   chmod +x "$HOME/.local/share/go-work/mcp/ai-bridge-mcp/watch.py" "$HOME/.local/share/go-work/mcp/ai-bridge-mcp/wait.py"
   ln -sf "$HOME/.local/share/go-work/mcp/ai-bridge-mcp/watch.py" "$HOME/.local/bin/ai-bridge-watch"
   ln -sf "$HOME/.local/share/go-work/mcp/ai-bridge-mcp/wait.py" "$HOME/.local/bin/ai-bridge-wait"
   ```
   *(Check whether `$HOME/.local/bin` is on `$PATH`; mention it in one short line only if missing.)*
6. **Run read-only self-checks**:
   - Verify:
     1. Host `mcp list` shows the intended registered bridge and actual `server.py` path (new or existing).
     2. `python3 "$HOME/.local/share/go-work/mcp/ai-bridge-mcp/server.py" --help` exits 0.
     3. Both symlinks resolve to executables; `ai-bridge-watch --once --color never` and `ai-bridge-wait --help` exit 0. Watch defaults to brief 20 jobs; `-d/--detail` shows 6 jobs (four lines each). Live `top`-style keys: `b` brief, `d` detail, `Tab`/`Space` toggle, `a` all history, `n<digits><Enter>` row limit, `q` quit.
     4. `git --version` meets the version guidance above; in a Git repo, `git worktree list` succeeds (worktree capability check).
     5. Re-check exact tag `v1.5.0`, `<engine>_review_start`, `candidate_inspect`, and `wait.py` as in Step 1; both symlinks must resolve to the intended checkout, not an older install.
   - Report a concise ✅ summary of what was configured and verified (including path, exact tag and commit SHA), and request **one** restart if needed to load tools, then re-send `/go-work`. Record that request in the handoff; after a confirmed restart, still-missing tools mean **load failure**, not another install/restart cycle. Self-check failure blocks a success claim and restart request until diagnosed.

> **Manual Fallback (only when shell execution is unavailable or an automated step fails)**: report the exact error concisely and show only the remaining command(s) needed to finish setup.

### 0c. Runtime Failure & Human-Confirmed Fallback Playbook
Use this gate immediately whenever a Worker CLI, model, MCP bridge, or native subagent fails due to infrastructure/account issues (**quota exhausted**, **sustained rate limit**, **auth expired**, **model unavailable**, **MCP server disconnected/crashed**, or **required process missing**).

1. **Stop & Preserve First**:
   - Do not dispatch new tracks or retry in a loop; do **not** silently switch a read-only Leader into editing code directly or silently swap models.
   - Check the state of any other in-flight tracks and keep all existing worktrees/edits intact.
2. **Explain Plainly (Zero Jargon)**:
   - State which tool/model/bridge failed, the exact observed symptom (e.g., Codex quota exhausted / `ai-codex` MCP unreachable), which tracks already finished, and which tracks are still pending.
3. **Ask the Human via Interactive Selector UI** *(use `ask_question` / `AskUserQuestion` / `request_user_input` whenever available; tailor options to tools actually present on the machine)*:
   - **Option 1 — Switch to another available Worker engine / model** *(e.g., switch to Claude Code `claude-opus-5-5 (high)` or a substitute model; clarify whether this is for this session only or should also update `~/.config/go-work/config.json`)*. If the configured preset model name itself is rejected (renamed upstream or not in the user's plan), offer `model: "cli-default"`: the bridge then passes no model flag and the CLI resolves its own default model (Codex still skips user `config.toml`; OpenCode does not support `cli-default`). To make it stick, register the bridge with `AI_BRIDGE_<ENGINE>_MODEL=cli-default` (restart required) or set `worker_model: "cli-default"` in `config.json`. Otherwise ask for a valid model name, or switch to native execution with the user's confirmation.
   - **Option 2 — Temporarily continue natively with the current AI (this session only)** *(execute remaining tracks in isolated Git worktrees / SVN workspaces directly; **do not** modify `~/.config/go-work/config.json`)*.
   - **Option 3 — Pause & hand off cleanly** *(run Step 4 review on any already-completed tracks, refresh Table 4, and deliver closeout blocks so work resumes once quota/MCP is restored)*.
   - **AFK session**: take Option 3 without asking, and note the failure at the top of Block 1.
   - **Option 4 — Fix environment & retry** *(pause while the user refreshes login, tops up quota, or restarts proxy/MCP, then retry the same tool)*.
4. **Independent Review Fallback Variant**:
   - If only the risk-triggered second review (`*_review`) fails due to quota/MCP outage, ask the user to choose: **(a)** switch to an alternate review engine/subagent, **(b)** accept Leader-only review with the skipped second review logged honestly as a boundary, or **(c)** pause until the reviewer is back.

## 1. Five-Table Handoff Architecture, Initializer & Immutable Phase Criteria

| # | Visibility | Lifecycle | Conventional Path | Purpose |
|---|---|---|---|---|
| 1 | VCS-tracked (Git/SVN) | Fixed | `AGENTS.md` | Engineering rules, project safety redlines (secrets, live environments, protected hosts), canonical build/test commands, handoff & release checks, and a `Worker Environment` section (below) |
| 2 | VCS-tracked (Git/SVN) | Fixed | `docs/CURRENT-STATUS.md` (top table) | **Single source of truth**: latest baseline commit/revision, live deployment/client versions & PIDs, acceptance boundaries |
| 3 | VCS-tracked (Git/SVN) | Fixed | `docs/TODO.md` | Unified backlog, known defects, release queue, closed items |
| 4 | Local (VCS-ignored) | Fixed (checkpoint on dispatch + refresh at closeout) | `local/master-handoff-YYYYMMDD.md` (per topic: `local/handoff-<topic>-YYYYMMDD.md`) | Leader handoff memo: strategic progress, dispatched wave checkpoints (`job_id`/`branch`/`base_sha`/`allowed_paths`/deps), key metrics/hotspots, `round_metrics`, runtime/VCS rules, ready tracks & `candidate_digest`s (plus reviewed `content_digest` when present), review verdicts, active Table 5 pointer, `rounds_since_retro`, `last_retro_summary`, next priorities |
| 5 | Local (VCS-ignored) | **Phase-specific** (replace when milestone ends) | `local/<phase-table>.md` *(e.g. `local/load-nodes.md`, `local/release-matrix.md`)* | Current milestone ops table: environment topology, non-secret connection commands, phase checklists & node redlines, and the **test-host allowlist** (user-approved, never self-granted; hosts eligible for Bounded Leader probes and AFK environment resets) |

### `Worker Environment` Section (Table 1)
Record once in `AGENTS.md` so every Worker brief and Host-Integrator run reads it instead of having it restated each round: toolchain paths (e.g., a repo-local `tools/dotnet`), required flags/conventions (e.g., `scp -O`, no locked-mode restore), suites that only run on the Host (e.g., Playwright/Chromium under macOS Seatbelt), read-only dependency dirs Workers may use but never rebuild (e.g., `Desktop/WebUI/node_modules`), and ignored build-output dirs the Host cleans before verification (`obj/`, `bin/`, generated `artifacts/`). Machine-specific absolute paths go in VCS-ignored `local/go-work.json` instead.

### Multiple Topics or AIs in One Repository
When more than one topic or AI works the same repository concurrently, key the local tables by topic: `local/handoff-<topic>-YYYYMMDD.md` (Table 4), `local/<topic>-<phase>.md` (Table 5), `local/<topic>-criteria.json`, and Worker branches `ai-bridge/<topic>/<track>`. In shared Tables 2–3, edit only your topic's rows and keep other topics' rows byte-for-byte. Use a session-qualified topic slug when sessions share a topic. Mode B workspace/branch ownership and atomic shared-file updates are defined in §4; Mode A retains its bridge-owned branch convention. Landing to a shared target branch in either mode takes the landing lock and checkout ownership check (host-integrator.md §1.2). A single-topic repository keeps the plain names.

### Cold-Start Initializer Procedure (New or Unconfigured Project)
Adapt to the user's intent so one-off reviews never pollute an existing repository:
1. **Verify `local/` is VCS-ignored AND contains no already-tracked files**:
   - Git: run `git check-ignore -q local/ && [ -z "$(git ls-files local/)" ]`. If ignored fails or any tracked file exists under `local/`, stop and fix before writing Table 4, Table 5, or criteria JSON.
   - SVN: verify `svn propget svn:ignore <repo-root>` contains `local` and `local/` has no versioned entries before writing private files.
2. **Choose scope — One-Off Task vs Ongoing Multi-Round Project**:
   - **One-off audit / read-only review / temporary evaluation**: default to keeping notes strictly under VCS-ignored `local/`—do **not** recommend scaffolding `AGENTS.md` / `docs/CURRENT-STATUS.md` / `docs/TODO.md` into Git/SVN history.
   - **Ongoing multi-round engineering repo**:
     - On an unborn Git repo without `HEAD`, create an initial baseline commit via an authorized writer before creating any worktrees.
     - If the project already uses equivalent docs under different paths, confirm and record the mapping in Table 4; if missing completely, confirm with the user before scaffolding minimal Tables 1–3.
     - Capture canonical build, unit-test, race/lint, and smoke-check commands in Table 1 (`AGENTS.md`) or Table 4—separating **sandbox-safe test subsets** from **full Host verification commands** whenever OS sandboxes block tests (e.g., `ps` under macOS Seatbelt or loopback sockets)—and the `Worker Environment` section.

### Immutable Phase Criteria (`local/<phase>-criteria.json` — Required for Multi-Round Milestones)
To prevent premature completion ("early victory") and stop the 5 tables from turning into an endless log, **require** a strict JSON acceptance checklist in `local/` for any milestone spanning **more than one round** (optional for single-round tasks), agreed with the user at milestone kickoff:
```json
{
  "phase": "<milestone-name>",
  "items": [
    {
      "id": "C1",
      "criterion": "Exact measurable pass condition",
      "status": "pending",
      "evidence": {
        "ref": "",
        "env": "",
        "command": "",
        "result": "",
        "verified_at": ""
      }
    }
  ]
}
```
- **Immutable criteria, reversible state**:
  - Allowed statuses: `pending`, `passing`, `blocked`, `waived`.
  - **Reversible on regression or recovery**: `blocked → pending | passing` once unblocked; **`passing → pending | blocked`** immediately if later changes invalidate or regress a previously passing check.
  - **Evidence-bound `passing`**: every `passing` entry must bind `ref` (exact commit/revision/snapshot), `env` (sandbox/host/real-device), `command`, `result`, and `verified_at` (ISO-8601 UTC timestamp, e.g. `2026-12-11T08:00:00Z`). Evidence from an older `ref` or a superseded deploy/environment is stale: revert `passing → pending` until re-verified against the current target.
  - **Explicit user waiver**: a human-approved waiver is recorded as `waived` with reason—never disguised as `passing`.
  - **Never delete or weaken** `criterion` text without explicit user approval.

### Phase Table Rotation & Clean Termination Rule
When all phase criteria are `passing` (with fresh evidence) or explicitly `waived`, the Leader submits a **Milestone Sign-Off Proposal**; only after **human sign-off**:
1. Mark the old Table 5 and its criteria JSON archived/completed in Table 4;
2. If another milestone is authorized, create the next Table 5 (and criteria JSON if multi-round) and point the next handoff to it; **if all user goals are complete**, record `No active milestone — awaiting new goal` in Table 4 and end cleanly without inventing a next phase.

## 2. Pre-Dispatch Vertical-Slice Decomposition Rules (Built-In Standalone)

Apply these self-contained built-in rules before dispatching any Worker:

1. **Unclear scope or unmade trade-offs**:
   - Inspect existing docs/code for facts first; interview the user only on genuine decisions (one focused decision at a time) until acceptance criteria and non-goals are unambiguous.
2. **Multi-track build**:
   - Break work into **tracer-bullet vertical slices** (each slice independently testable end-to-end), declare explicit **blocking edges** (what must land before what), and separate both **directory write boundaries** and **logical/protocol/schema dependencies**.
   - **Shared manifests / registries**: when parallel tracks touch directories validated by a central manifest or provenance registry (e.g., vendor/fork provenance manifest), keep parallel Workers strictly off that shared file and defer its update + gate check to the post-merge integration step.
   - **Runtime test resources**: local `git worktree` + OS sandbox isolates files and processes, not a separate cloud VM. Require parallel Workers to use ephemeral/disjoint ports (`:0`), isolated temp dirs (`TMPDIR` / `t.TempDir()`), and isolated test DBs/namespaces; serialize or defer shared exclusive resources (physical devices, singleton services, shared test accounts) to Host landing.
3. **Bug or regression**:
   - Refuse to patch blindly; require the Worker to build a **tight red feedback loop** (one deterministic command/test that fails on the bug) first, then apply the minimal root-cause fix and prove RED → GREEN.
4. **Module or hot-path refactor**:
   - Keep interfaces small and seams clean (deep modules), verify baseline health before editing, statically inspect existing contract tests in the package and direct downstream consumers (e.g., `*_test.go`, `*.test.*`, `test_*.py`) even when `[sandbox-boundary]` prevents running them, write failing behavioral/concurrency/benchmark tests before changing production logic, and avoid speculative abstractions. Flag any genuine conflict with an existing contract test explicitly instead of deferring discovery to Host landing.
5. **Privileged / human-only steps**:
   - Separate out commits/pushes, production deploys, credentials, and physical-device checks into Block 2 (Host Prompt) rather than leaking them into Worker sandboxes.

## 3. Structured Closeout Skeleton (Perpetual Handoff & Conditional Blocks)

> **Conditional Block Rules (consistent across every round)**:
> - **Block 1** is always required.
> - **Block 2** is emitted **only** when unmerged code/worktrees remain outside this session's privileges (e.g., `host_integrator: "manual"` or an aborted Host-Integrator) or human-only steps (credentials/physical devices/deploy) remain; omit Block 2 when already landed & verified directly with user approval or via Step 4.5 Host-Integrator, or on pure read-only audits.
> - **Block 3** is emitted **only** when multi-round milestone or follow-up work remains; omit Block 3 when the goal is complete and end with: *"Task complete — no next Leader handoff required."*

### Block 1 — 【Plain-Language Summary / 简明汇报】
- Baseline & lightweight `round_metrics` (`calls_used / cap`, `elapsed`, `rework_count`, `review_p0p1_caught`, `split_conflicts`).
- Per-track plain-language summary: root cause / change, measured numbers (before → after), machine scope check (`scope_ok` / `out_of_scope_files`), review verdict (Leader primary + `Full` vs `Scoped/Partial` independent review if run, bound `candidate_digest`, acceptance completeness, P0/P1 status & any logged P2), and explicit unverified boundaries (tagging verified sandbox-only failures clearly as `[sandbox-boundary]`, never as broken code baselines).
- Clear status note: this closes **round handoff** (or **single-round complete** when no Host landing or follow-up remains), not final delivery until Host landing & verification finish.
- Host-Integrator or direct landing receipts, when the batch already landed this session.
- Optional 1-line `/go-work retro` nudge (only when triggered: milestone sign-off, round hit timeout/blocker/avoidable friction, `rounds_since_retro >= 5`, or major model upgrade). Increment the counter once per round; accepting the nudge runs §5; completed selected changes reset `rounds_since_retro` to `0`, records `last_retro_summary`, and clears the nudge.

### Block 2 — 【Privileged Host Landing Prompt / 宿主收尾 Prompt】
*(Emit only when host write/release privileges live outside this session or human-only steps remain; omit steps already executed directly with user approval.)*
- **Multi-window mutex warning (first line)**: *"While running Host Landing (Block 2), do not execute parallel cleanup or reset commands in the original Leader window."*
- **Landing discipline**: paste the applicable VCS items of [host-integrator.md](./host-integrator.md) §1 verbatim (pristine candidates, clean-tree verification, probe before gate, cheap before expensive, remote cleanup traps), and ask for the §4 receipt.
- Exact list of ready track/workspace paths, branch names (if any), non-overlapping directories, verified `candidate_digest`s with Step 4 review/task `content_digest`s when present (re-approval: host-integrator.md §3), unexpected `ignored_new_count` / `ignored_new_entries` for clean-tree cleanup (§1.4 there), and **any target-branch base-drift commits** (`git -C <repo_root> log --oneline <base_sha>..<target_ref>`, re-checked by the Host right before merge) detected during Step 4.
- Exact per-track native verification commands (unit/integration/race/E2E/lint/diff checks, explicitly covering any `[sandbox-boundary]` checks that could not run in Worker sandboxes).
- VCS landing instructions: **Git** (commit per branch, merge into target branch, non-force `push`) **or SVN** (`svn update`, serialize `svn add/rm` & verify `svn status`/`svn diff --cl <track>`, apply patches if ZFS/Btrfs/CoW/sparse clones were used, `svn commit`).
- **Mandatory post-merge joint verification & integration-edit review**: after integrating all kept tracks together (and updating any shared registry/provenance manifest deferred from parallel tracks), run cross-module / shared-path build, manifest-gate, and regression tests before any deploy, packaging, or release step. If conflict resolution or integration introduces new edits beyond the reviewed candidates, record and review/verify those integration edits specifically.
- Deployment, packaging, or real-device verification checklist + project safety redlines + **post-merge cleanup** (for Git worktrees committed and merged by the Host, remove directly via `git worktree remove <path> && git branch -d <branch>`; use Mode A `worktree_cleanup` or the ownership-checked Mode B native discard procedure in §4 for unmerged/discarded worktrees).
- Instruction to refresh `docs/CURRENT-STATUS.md` top table and `docs/TODO.md` with actual receipts (when those tables are tracked for this project).

### Block 3 — 【Next Leader Handoff Prompt / 下一任总控接力 Prompt】
Must include:
- Activation cue: open with `/go-work` on the first line, then follow the `go-work` skill (load `~/.config/go-work/config.json` + optional `local/go-work.json`, auto-select Mode A / Mode B, discover Git / SVN root & target branch dynamically).
- Updated baseline commit/revision, VCS root & target branch, and next-round priorities.
- Exact 5-table read list (Tables 1–4 + current Table 5 path, plus `local/<phase>-criteria.json` if active) and matching VCS baseline verification command.
- Handoff readiness note: explicitly state any pending Host-landing tracks in Table 4 so the next Leader checks for Host receipts before dispatching overlapping or dependent work.
- Requirement to confirm/clarify mission if unclear, decompose all Worker tasks into vertical slices (using built-in §2 rules only), and **always ask the user once for the session/round Worker/review call cap (default from config) before dispatching** — all waves in that session share this single cumulative upper cap (never re-ask or reset per wave; stop dispatching early → still run Step 4 review; on blockers, try multiple distinct approaches and escalate to the user if unresolved).
- Carry `rounds_since_retro` and `last_retro_summary` forward; accepted `/go-work retro` nudges use §5 and reset the counter only on closeout.
- Review policy: full-surface review (committed + staged + unstaged + untracked), Leader primary Candidate GO review on all tracks + 1× risk-triggered independent second review (~40% typical share; gate on in-scope acceptance criteria + P0/P1, log P2, default max 1 remediation cycle).
- **Verbatim perpetual handoff rule (aligned with conditional Block 2 / Block 3)**:
  > Before ending this session, refresh Table 4 (if active) and output the applicable closeout blocks in strict order: always output **(1) Plain-Language Summary**; emit **(2) Privileged Host Landing Prompt** only when unmerged code/worktrees await landing outside this session's privileges (or a Host-Integrator aborted) or human-only steps remain (omit if already landed & verified directly with user approval or via Step 4.5 Host-Integrator, or on pure read-only audits); emit **(3) Next Leader Handoff Prompt** whenever multi-round or follow-up work remains—carrying this exact conditional closeout rule forward verbatim into Block 3 for perpetual handoff—or omit Block 3 and state *"Task complete — no next Leader handoff required."* when the goal is complete.

### 3b. Delegated Host-Integrator (Step 4.5)
Dispatch payload, landing discipline, landing vs verify / diagnose runs, the `mcp-full` call contract, the `<= 20`-line receipt (`landing_status` + `acceptance_verdict` + `block_cause`), and cycle accounting all live in [host-integrator.md](./host-integrator.md) (HI). These rules apply to Mode A / Mode B and Git / SVN without changing their isolation or privilege boundaries:

- **First-class verify / diagnose (4.5b, `run_kind: verify`)**: read-only remote diagnostics/logs/health/metrics, healthy deployed-build re-tests, ownership-checked leftover merged-worktree cleanup, or harness-only re-verification. No prior landing needed. In `mcp-full`, call `<engine>_land_full_access(run_kind="verify")` with 0 candidates, 0 approvals, 1 `call_cap`, 0 `max_landing_cycles`; landing lock, audit log and `authorized_actions` remain intact. Zero HEAD/revision and tracked-tree mutation, fail closed; ignored/untracked `local/` diagnostic artifacts permitted after its gate. Tracked `docs/` or harness commits require explicit landing/local commit outside verify; native Git/SVN checks enforce the same rule (HI §2–3).
- **Zero-Business-Diff / Harness-Only Fast Path**: only test/load harness changes + 0 business-runtime diff vs the already-deployed healthy build + reusable baseline unit-test evidence → skip redundant product rebuild/redeploy and heavy full suite; use 4.5b against that live build. Record fingerprints, zero-diff and baseline evidence; no tracked-mutation exception (HI §2).
- **Single tested harness source**: recurring ops/health/start-stop/baseline/load scripts have ONE canonical source in `devtools/` or ignored `local/harness/`, with offline unit tests. Pass parameters per run; record path + version/hash in `harness_source` in receipts. Never copy/hand-edit throwaway clones into `artifacts/<run>/scripts/` (HI §1.5).
- **Harness Verification Anti-Patterns**: never exact-match full `ExecStart`/command strings with dynamic `pid`/`start_time`; separate `fatal`/`panic` hard gates from historical noise using log deltas since test start (never lifetime `journalctl` errors == 0); verify business readiness after every restart, not PID alone; outer wrapper timeout strictly exceeds inner SSH/HTTP `ConnectTimeout` (e.g., `>= ConnectTimeout + 5s`).
- **Smoke Before Scale**: before >2 min prep (bulk account/device login, full build/distribution) or large load, and after every service restart / `pprof` debug-port toggle, check same-protocol reachability/clock prerequisites, internal process readiness AND 1-unit real E2E business transaction through the full path. Unready/failing → abort within ~30s before scale effects: `blocked`, `block_cause: env`. Earlier remote effects instead trigger HI §1.11; writeful smoke needs separate authorization outside verify (HI §1.6, §2).
- **Failure stop + bounded harness fix**: ANY remote write or core health/restore failure → registered cleanup + documented rollback, `rolled_back` / `remote_failed`, ZERO retries. Only after ALL remote effects are restored and ALL core health assertions are independently verified PASS may a proven sole defect in final read-only verification receive one script-only correction + read-only rerun, zero remote writes; preserve original log, record `harness_fixes`, finish cleanup/receipts (HI §1.7/§1.11). Tracked corrections stay outside verify. This exception never hides an actual health/restore/write failure.
- **Anti-Thrash Circuit Breaker**: 2 consecutive landing aborts before core business/acceptance with 0 core output due to `env`/`harness`/scaffold, even different errors → forbid patch-one-script/full-landing loops; mandate one read-only full-chain verify / diagnose + full static harness audit, batch all scaffold fixes + 1-unit E2E smoke, or escalate. Resume full landing ONLY after smoke passes; same cause twice still goes to the human. Calls count; no landing cycles for blocks/verify; candidate blocks still consume `max_premerge_retries`, and remote failures escalate immediately (HI §5).

## 4. VCS Command Matrix (Git vs SVN)

### Mode A execution, waiting & micro-rework

- **Step 3 Workers and Step 4.5 Host-Integrators**: primary wait is a background shell command, `ai-bridge-wait --job-id <id...> --mode any|all --timeout-sec ...` (choose `any` or `all`), giving zero-token <1s wakeup. Exit `0` means the wait condition was met, including `unsettled`, `corrupt`, or `needs_reconcile`; it does not imply job success. Exit `124` means timeout; `2` means invalid input or missing/unreadable receipt. After wakeup, call `*_task_status(job_id, wait_sec=0)` once per completed ID to reconcile (especially `needs_reconcile`) and read compact results; never treat unsettled/unknown work as safe to clean up.
- **Fallback** when `ai-bridge-wait` is unavailable: poll `*_task_status(job_id, wait_sec=90..120)`. NEVER read/cat/grep raw undocumented state files under `~/.local/state/ai-bridge-mcp/` directly. `stage`, `stage_progress`, and `command_category` supply structured heartbeat; graceful cancellation is described in host-integrator.md §1.9.
- **Step 4 P0/P1 micro-rework**: `*_task_start(repo_path=..., prompt=..., resume_worktree=..., expected_digest=...)` reuses an owned idle worktree. Supply both resume parameters; omit `base_ref`, `branch_name`, and `worktree_root`, retain `keep_worktree=true`, and never widen manifest `allowed_paths`. Save `prior_digest` and pre-resume `snapshot_ref`; final results add `delta_files` (up to 200) and full `delta_files_count`. Re-review via `*_review(cwd=..., since_snapshot=<snapshot_ref>, expected_digest=<new candidate_digest>)` or `*_review_start(...)`; `since_snapshot` excludes `base`, `commit`, and `uncommitted`. Snapshot refs under `refs/ai-bridge-snap/` reject symbolic refs and use a zero-OID creation guard; `worktree_cleanup` removes owned snapshot refs automatically.
- **Async reviews**: `*_review_start` detaches a read-only review without creating a worktree. Use the same wait/status/cancel tools; its default timeout is 600s (maximum 900s), avoiding the 150s synchronous RPC budget without silently lowering effort.


Discover the root (`git rev-parse --show-toplevel` / `svn info`) and the actual target branch dynamically; never assume `main`.

| Operation | Git | SVN |
|---|---|---|
| **Baseline check** | `git status -sb && git log -n 6 --oneline --decorate HEAD && git worktree list` | `svn info && svn status && svn log -l 6` |
| **`local/` ignore & untracked check** | `git check-ignore -q local/ && [ -z "$(git ls-files local/)" ]` | `svn propget svn:ignore <repo-root>` contains `local`, and `local/` has no versioned entries |
| **Parallel isolation** | Isolated `git worktree`s + disjoint directory & semantic ownership | See SVN strategies below |
| **Full review surface** | `git status --short`, `git diff <base>` (committed + staged + unstaged), **plus every untracked new file** | `svn status`, `svn diff`, **plus every unversioned/added new file** |
| **Host land & cleanup** | Commit per branch, merge into target branch, post-merge joint verification, non-force `push`, clean worktrees | `svn update`, verify `svn status` / `svn diff`, joint verification, `svn commit` / merge, clean extra working copies / clones / snapshots |

**Large-SVN parallel isolation** (never full-copy large repos; pick by OS/FS, recorded as `svn_isolation`):
- **(a) Snapshot / CoW clone**: Linux ZFS `zfs snapshot` + `zfs clone`, or a Btrfs subvolume snapshot (O(1), ~0 disk); macOS APFS `cp -c -R`; XFS `cp --reflink=always -a`. Never `--reflink=auto` on ext4.
- **(b) Single working copy + disjoint dirs**: Workers do file edits and isolated-output builds only; serialize `svn add/rm/mv/propset` to avoid `.svn/wc.db` locks; group per-track diffs/commits via `svn changelist <track>`.
- **(c) Sparse checkout**: `svn checkout --depth empty` plus only the needed subtrees.

### Mode B Native Worktrees & Concurrent Sessions

These are native Git conventions, not bridge APIs. Choose a unique `<session-id>` per standalone CLI session (e.g., UTC timestamp plus random suffix); sanitize topic/session/track names for paths and Git refs. Resolve `<main-repo-root>` from `git worktree list --porcelain`; all sessions use its shared `local/`, not a linked worktree's private `local/`. Verify that directory is ignored and untracked before writing.

- **Path & branch ownership**: create worktrees at `local/worktrees.native/<session-id>/<track>` under the main root, on `go-work/<session-id>/<track>` or `go-work/<topic>/<session-id>/<track>`. Never reuse another session's path or branch. Before dispatch, create a small sibling sidecar `local/worktrees.native/<session-id>/<track>.owner.json` (the worktree's `.owner.json` record, kept outside its source tree):
  ```json
  {
    "session_id": "<session-id>",
    "track": "<track>",
    "branch": "go-work/<session-id>/<track>",
    "base_sha": "<exact starting commit>",
    "created_at": "<ISO-8601 UTC timestamp>"
  }
  ```
  Record the path, sidecar, branch, and base in Table 4. Cross-check the record against `git worktree list --porcelain`, the actual checked-out branch, and base ancestry before mutations; missing/mismatched ownership means stop, preserve the workspace, and ask the owner/human.
- **Separate local state first**: use `local/handoff-<topic>-YYYYMMDD.md`, `local/<topic>-criteria.json`, and topic-specific Table 5 files. Include the session ID in `<topic>` when concurrent sessions cover the same topic. Do not overwrite a shared default handoff memo.
- **Shared-file updates**: when sessions must update one `local/` file, first create the common `local/locks/` parent, then acquire `mkdir <main-repo-root>/local/locks/<file-slug>.lock` atomically (or use an equivalent `flock` on hosts providing it). Derive a stable unique slug from the canonical file path so every writer uses the same lock. Write session/PID/time ownership inside. Under the lock, re-read the latest file, modify only owned rows/keys, and atomically replace it; never write a pre-lock snapshot. Release only your own lock in a trap/finally after the write. Contention means wait or pause; clear stale locks only after proving their owner inactive or obtaining human confirmation. This read-modify-write discipline applies to retro counters and criteria as well as handoff memos.
- **Shared target landing**: every Mode A Host and independent Mode B CLI uses `<main-repo-root>/local/locks/landing-<target-branch-slug>.lock` and the checkout ownership check in HI §1.2. Hold the lock through base-drift recheck, merge, joint verification, receipt/table updates, and cleanup. Another session's checked-out target is never permission to switch/reset its workspace; hand landing to its owner or pause. Shared Tables 2–3 also need serialized read-modify-write updates preserving other topics' rows (use their own common file locks).
- **Native discard cleanup (Step 4 carry-over gate)**: only after the track is confirmed terminal, every needed edit/log/failure receipt is carried over, and the sibling `.owner.json` matches this session/track/branch/base and actual worktree identity, discard an unmerged worktree with `git worktree remove <path> && git branch -D <branch>`. Do not add `--force` to remove dirty work; preserve or explicitly resolve it first. Remove only the matching sidecar after successful cleanup. Mode A uses `worktree_cleanup` for its own unmerged/discarded candidates. Keep every unmerged GO candidate for landing; merged candidates use `git worktree remove <path> && git branch -d <branch>` after the same ownership checks. Never clean while landing holds the mutex.

### Mode B CLI Native Capability & Flag Notes

Use only capabilities actually exposed by the installed CLI/session; availability may depend on version, configuration, and permissions. Without native subagents, execute tracks sequentially in owned worktrees; a self-check is not an independent review. If no fresh read-only reviewer is available for a risk-triggered track, use §0c's review fallback.

| CLI | Native subagents | Native review capability | Flag notes |
|---|---|---|---|
| `codex` | Native agent tools when enabled/exposed by the host | `codex review` or a fresh read-only review agent | Bind review to the fixed base and include untracked files explicitly; inspect the installed command's supported flags. |
| `claude` | Agent/subagent tool when available | Fresh read-only review subagent; do not assume a dedicated `claude review` command | With `--allowedTools ...`, put `--` before the positional prompt: `claude --allowedTools ... -- <prompt>`. |
| `agy` | Native `invoke_subagent` when exposed | Fresh read-only subagent review; do not assume a dedicated CLI review command | `--model gemini-4-neon-high` conflicts with separate `--effort`: pick one, never mix them. |
| `opencode` | Task/subagent support when available (e.g., general/explore agents) | Fresh agent configured for read-only review; do not assume a dedicated CLI review command | Agent permissions must enforce read-only review; registration uses the §0b OpenCode 2.5.1 native flow. |


## 5. Native Retro Playbook (/go-work retro)

### Entry & Principles

Enter on `/go-work retro`, an explicit retrospective request, or the user accepting Block 1's nudge. Start with **read-only diagnosis and ranked proposals**; write only after explicit human selection. Improve the engineering environment, deterministic checks, and 5-table navigation; never bundle unreviewed business feature code edits. Any business fix becomes a separate normal track.

**Deterministic Checks > Prose Rules**: prefer repo pre-check scripts, linters/hooks, or test assertions that catch a demonstrated failure. Add or prune a short rule only when a deterministic check is unsuitable; avoid growing `AGENTS.md` with repeated narrative.

### Primary Evidence Only

Read only evidence available for this repo/session; cite concrete receipts, paths, or log excerpts. Missing evidence is a gap to report, never grounds for generic speculation:

- Table 4 `round_metrics`: `calls_used`, `rework_count`, `review_p0p1_caught`, `split_conflicts`, plus `rounds_since_retro` and prior `last_retro_summary`.
- Tables 2–3 recent receipts and `local/<phase>-criteria.json` regression/block history, including evidence `ref`, environment, and `verified_at` freshness.
- Current session logs and `artifacts/<batch>/result.json`: correlate `landing_status` (especially `blocked`) with `block_cause` (`candidate`, `harness`, `env`) and `acceptance_verdict`. `landed` + `fail` is an acceptance miss, not a pre-merge block. Keep proven `[sandbox-boundary]` failures separate from `[pre-existing]` flakes and unclassified failures.
- Mode A bridge log summaries: 0-edit hesitations, timeouts, rework, and P0/P1 caught by independent review. Use `candidate_inspect` / reviewed `content_digest` receipts to distinguish commit/stage-only drift from content changes; `ignored_new_entries` inventories inform clean-tree checks, not source-digest proof. Read summaries first and expand only the relevant bounded excerpt.

### Six Three-Layer Audit Dimensions

| Dimension | Evidence to look for | Minimal response |
|---|---|---|
| **1. Layer-3 Harness & Environment Fast-Fail** | Missing `<5s` same-protocol probes before expensive phases; harness bugs eating retries; transient host-state predicates; unisolated `[pre-existing]` flakes; `uncommitted → committed` digest drift | Harden reusable `local/harness/` templates and probe-before-gate checks. Isolate known flakes; preserve first-failure evidence. Use reviewed `content_digest` equality for commit/stage-only drift per HI §3 rather than paying for redundant review. |
| **2. Layer-2 Sandbox & Contract Pointers** | Repeated `GOCACHE`/`TMPDIR` denials, blocked loopback, downstream contract breaks | Record proven one-line workarounds and exact contract test paths in Table 1 `Worker Environment` / brief template. Keep machine-specific paths private; do not weaken sandbox rules. |
| **3. Slicing & Review Signal** | `split_conflicts`, shared registry contention, recurring P0/P1 patterns caught by independent review | Tighten §2-style slice boundaries or a focused review checklist; serialize shared registry integration. |
| **4. Call & Token Economy** | 0-edit hesitations, unnecessary `*_review` calls instead of `candidate_inspect`/`content_digest`, oversized `*_ask`, noisy polling | Tighten briefs, bounded diagnosis, and polling hygiene; retain required review when content changes. |
| **5. 5-Table Routing & `AGENTS.md` Diet** | Durable rules mixed with phase topology, secrets, stale prose, or next-round notes | Route by lifecycle and secrecy: durable repo-wide build/test commands, redlines, and `Worker Environment` → Table 1 `AGENTS.md`; prune stale/redundant prose into short `docs/` pointers. Phase-specific test-host topology/SSH commands/allowlist → VCS-ignored Table 5; next-round notes → Table 4. Never copy secrets into tracked docs. |
| **6. Upstream Tool/Bridge Gaps** | Friction belonging to `go-work` or `ai-bridge-mcp` rather than this business repo | Record an upstream backlog note with concrete evidence and a minimal repro; do not hack around it in business repo rules or file upstream automatically. |

### Four-Step Closeout Loop

1. **Rank proposals**: output a shortlist of 3–7 items maximum (fewer if evidence supports fewer; never pad). Each item is `[Severity] concrete evidence → proposed action [script/check vs rule edit/prune] → target file & minimal diff preview`. Include the deterministic verification command and any privilege boundary. Diagnosis itself makes no edits.
2. **Human selection**: use the interactive Selector UI with **Apply all recommended** / **Pick by number** / **Record only (no edits)**. Wait for an explicit selection; where the UI is unavailable, present those same choices in text. Selection authorizes only the shown scope; a later scope change needs a new selection. Record-only returns the findings in chat, with no file edits or persisted counter reset.
3. **Safe write & anti-leak check**: immediately before any selected write, re-verify `local/` is VCS-ignored and contains no tracked files (Git: `git check-ignore -q local/ && [ -z "$(git ls-files local/)" ]`; SVN: §1 checks). If that fails, stop before writing. Apply §4 shared-file locks and read-modify-write discipline. A Mode A read-only Leader may update selected `local/` tables directly within its local-state privileges; tracked scripts or `AGENTS.md` changes go through a narrow Worker/Host patch or an emitted diff according to mode privileges. In Mode B, use only the session's authorized write scope. Verify selected scripts/checks on minimal owned fixtures, inspect the diff for leaks, and keep phase-only details out of tracked files. Do not claim an emitted patch was applied or tested.
4. **Close the lifecycle**: after the selected retro work is applied and verified, reset Table 4 `rounds_since_retro` to `0`, record one-line `last_retro_summary` (`<UTC date> — <hardened checks>`), and clear the Block 1 `/go-work retro` nudge under the same file lock. Show these metadata changes in the selection preview too. A chat-only **Record only (no edits)** selection or pending/unapplied patch leaves persisted state unchanged; report that boundary and do not claim the counter was reset. Normal round closeout increments the counter once per round before any retro reset; never re-increment for the retro itself.
