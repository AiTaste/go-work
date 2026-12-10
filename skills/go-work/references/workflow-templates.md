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
  "max_landing_cycles": 3,
  "max_premerge_retries": 2
}
```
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
- `max_landing_cycles` *(optional, default `3`)*: hard cap on **completed** Host-Integrator landing cycles (`status: landed`) per Leader session; each dispatch also counts as 1 call toward `call_cap`. When reached while Leader context is still healthy and the goal is unfinished, offer an interactive top-up before closing out.
- `max_premerge_retries` *(optional, default `2`)*: per-batch cap on pre-merge Host-Integrator blocks (`status: blocked` with clean local abort and 0 remote side effects); pre-merge blocks do **not** increment `max_landing_cycles`. Any `status: rolled_back` aborts immediately for human decision without auto-retry.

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
- Silently fill the remaining defaults (`worker_timeout_sec: 1680`, `default_call_cap: 15`, `svn_isolation: "auto"`, `host_integrator: "auto"`, `max_landing_cycles: 3`, `max_premerge_retries: 2`). Ask about SVN isolation **only** when the active repository is SVN; never mention SVN on a Git repo.
- Save to `~/.config/go-work/config.json`. If the user chose cross-model pairing and the bridge tools are not loaded, confirm once before modifying host MCP config, then run §0b yourself (clone the pinned release tag, detect CLI/PATH, register MCP, symlink `ai-bridge-watch`, self-check), leaving the user exactly **one** step: restart the AI session once. Show manual commands only when shell execution is unavailable or fails.

### 0b. Guided `ai-bridge-mcp` & `ai-bridge-watch` Setup (With Explicit User Approval & Pinned Release)
Only run host setup **after the user explicitly chooses cross-model pairing and approves the local changes** (cloning a pinned release tag into `$HOME/.local/share/go-work`, registering the MCP bridge in the host agent, and optionally symlinking `$HOME/.local/bin/ai-bridge-watch`). Once approved, execute the steps cleanly yourself and self-check every piece so the user only needs to **restart the AI session once** to load the MCP tools.

Execute these steps in order:
1. **Check existing registration first**: run the active host's list command (`agy mcp list`, `codex mcp list`, or `claude mcp list`). If the chosen bridge (e.g., `ai-codex`, `ai-claude`, `ai-agy`) is already registered and points to an existing `server.py`, skip installation and simply tell the user to **restart the AI session once** to load it.
2. **Fetch a pinned release of `ai-bridge-mcp` into a stable user path** *(macOS/Linux, Python >= 3.9, Git >= 2.30)*:
   - If `$HOME/.local/share/go-work/mcp/ai-bridge-mcp/server.py` does not exist, clone the pinned release tag (never an unpinned floating branch without user consent):
     ```bash
     git clone --branch v1.3.3 --depth 1 https://github.com/AiTaste/go-work.git "$HOME/.local/share/go-work"
     ```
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
   - **Claude Code (`claude`)** *(`-e` flags after `<name>`, `--` before `python3`)*:
     ```bash
     claude mcp add ai-codex [-e KEY=VAL ...] -- python3 "$HOME/.local/share/go-work/mcp/ai-bridge-mcp/server.py" --mode codex
     ```
   - **Other hosts without an `mcp add` CLI**: if the host's MCP config file path is known, back it up and add the stdio server entry (`python3 "$HOME/.local/share/go-work/mcp/ai-bridge-mcp/server.py" --mode <engine>`) directly; otherwise display the minimal JSON/TOML snippet.
5. **Install the `ai-bridge-watch` live dashboard automatically**:
   ```bash
   mkdir -p "$HOME/.local/bin"
   ln -sf "$HOME/.local/share/go-work/mcp/ai-bridge-mcp/watch.py" "$HOME/.local/bin/ai-bridge-watch"
   chmod +x "$HOME/.local/share/go-work/mcp/ai-bridge-mcp/watch.py"
   ```
   *(Check whether `$HOME/.local/bin` is on `$PATH`; mention it in one short line only if missing.)*
6. **Run read-only self-checks**:
   - Verify:
     1. Host `mcp list` shows the newly registered bridge.
     2. `python3 "$HOME/.local/share/go-work/mcp/ai-bridge-mcp/server.py" --help` exits 0.
     3. `$HOME/.local/bin/ai-bridge-watch` resolves to an executable file.
   - Report a concise ✅ summary of what was configured and verified (including the checked-out commit SHA), and give the user the **only** remaining step: **restart the AI session once** so the newly registered MCP tools load, then re-send their `/go-work` request.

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
   - **Option 4 — Fix environment & retry** *(pause while the user refreshes login, tops up quota, or restarts proxy/MCP, then retry the same tool)*.
4. **Independent Review Fallback Variant**:
   - If only the risk-triggered second review (`*_review`) fails due to quota/MCP outage, ask the user to choose: **(a)** switch to an alternate review engine/subagent, **(b)** accept Leader-only review with the skipped second review logged honestly as a boundary, or **(c)** pause until the reviewer is back.

## 1. Five-Table Handoff Architecture, Initializer & Immutable Phase Criteria

| # | Visibility | Lifecycle | Conventional Path | Purpose |
|---|---|---|---|---|
| 1 | VCS-tracked (Git/SVN) | Fixed | `AGENTS.md` | Engineering rules, project safety redlines (secrets, live environments, protected hosts), canonical build/test commands, handoff & release checks |
| 2 | VCS-tracked (Git/SVN) | Fixed | `docs/CURRENT-STATUS.md` (top table) | **Single source of truth**: latest baseline commit/revision, live deployment/client versions & PIDs, acceptance boundaries |
| 3 | VCS-tracked (Git/SVN) | Fixed | `docs/TODO.md` | Unified backlog, known defects, release queue, closed items |
| 4 | Local (VCS-ignored) | Fixed (checkpoint on dispatch + refresh at closeout) | `local/master-handoff-YYYYMMDD.md` | Leader handoff memo: strategic progress, dispatched wave checkpoints (`job_id`/`branch`/`base_sha`/`allowed_paths`/deps), key metrics/hotspots, `round_metrics`, runtime/VCS rules, ready tracks & `candidate_digest`s, review verdicts, active Table 5 pointer, `rounds_since_retro`, next priorities |
| 5 | Local (VCS-ignored) | **Phase-specific** (replace when milestone ends) | `local/<phase-table>.md` *(e.g. `local/load-nodes.md`, `local/release-matrix.md`)* | Current milestone ops table: environment topology, non-secret connection commands, phase checklists & node redlines |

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
     - Capture canonical build, unit-test, race/lint, and smoke-check commands in Table 1 (`AGENTS.md`) or Table 4—separating **sandbox-safe test subsets** from **full Host verification commands** whenever OS sandboxes block tests (e.g., `ps` under macOS Seatbelt or loopback sockets).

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
        "result": ""
      }
    }
  ]
}
```
- **Immutable criteria, reversible state**:
  - Allowed statuses: `pending`, `passing`, `blocked`, `waived`.
  - **Reversible on regression or recovery**: `blocked → pending | passing` once unblocked; **`passing → pending | blocked`** immediately if later changes invalidate or regress a previously passing check.
  - **Evidence-bound `passing`**: every `passing` entry must bind `ref` (exact commit/revision/snapshot), `env` (sandbox/host/real-device), `command`, and `result`.
  - **Explicit user waiver**: a human-approved waiver is recorded as `waived` with reason—never disguised as `passing`.
  - **Never delete or weaken** `criterion` text without explicit user approval.

### Phase Table Rotation & Clean Termination Rule
When all phase criteria are `passing` (with fresh evidence) or explicitly `waived`, the Leader submits a **Milestone Sign-Off Proposal**; only after **human sign-off**:
1. Mark the old Table 5 and its criteria JSON archived/completed in Table 4;
2. If another milestone is authorized, create the next Table 5 (and criteria JSON if multi-round) and point the next handoff to it; **if all user goals are complete**, record `No active milestone — awaiting new goal` in Table 4 and end cleanly without inventing a next phase.

## 2. Pre-Dispatch Vertical-Slice Decomposition Rules (Built-In Standalone)

Apply these built-in first-party rules before dispatching any Worker (if the user already has optional companion skills such as `ask-matt` installed locally, you may also leverage them, but never require or auto-install external third-party repositories):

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
- Optional 1-line `/retro` nudge (only when triggered: milestone sign-off, round hit timeout/blocker/avoidable friction, `rounds_since_retro >= 5`, or major model upgrade).

### Block 2 — 【Privileged Host Landing Prompt / 宿主收尾 Prompt】
*(Emit only when host write/release privileges live outside this session or human-only steps remain; omit steps already executed directly with user approval.)*
- **Multi-window mutex warning (first line)**: *"While running Host Landing (Block 2), do not execute parallel cleanup or reset commands in the original Leader window."*
- Exact list of ready track/workspace paths, branch names (if any), non-overlapping directories, verified `candidate_digest`s, and **any target-branch base-drift commits** (`git -C <repo_root> log --oneline <base_sha>..<target_ref>`, re-checked by the Host right before merge) detected during Step 4.
- Exact per-track native verification commands (unit/integration/race/E2E/lint/diff checks, explicitly covering any `[sandbox-boundary]` checks that could not run in Worker sandboxes).
- VCS landing instructions: **Git** (commit per branch, merge into target branch, non-force `push`) **or SVN** (`svn update`, serialize `svn add/rm` & verify `svn status`/`svn diff --cl <track>`, apply patches if ZFS/Btrfs/CoW/sparse clones were used, `svn commit`).
- **Mandatory post-merge joint verification & integration-edit review**: after integrating all kept tracks together (and updating any shared registry/provenance manifest deferred from parallel tracks), run cross-module / shared-path build, manifest-gate, and regression tests before any deploy, packaging, or release step. If conflict resolution or integration introduces new edits beyond the reviewed candidates, record and review/verify those integration edits specifically.
- Deployment, packaging, or real-device verification checklist + project safety redlines + **post-merge cleanup** (for Git worktrees committed and merged by the Host, remove directly via `git worktree remove <path> && git branch -d <branch>`; reserve MCP `worktree_cleanup` for unmerged/discarded worktrees).
- Instruction to refresh `docs/CURRENT-STATUS.md` top table and `docs/TODO.md` with actual receipts (when those tables are tracked for this project).

### Block 3 — 【Next Leader Handoff Prompt / 下一任总控接力 Prompt】
Must include:
- Activation cue: open with `/go-work` on the first line, then follow the `go-work` skill (load `~/.config/go-work/config.json` + optional `local/go-work.json`, auto-select Mode A / Mode B, discover Git / SVN root & target branch dynamically).
- Updated baseline commit/revision, VCS root & target branch, and next-round priorities.
- Exact 5-table read list (Tables 1–4 + current Table 5 path, plus `local/<phase>-criteria.json` if active) and matching VCS baseline verification command.
- Handoff readiness note: explicitly state any pending Host-landing tracks in Table 4 so the next Leader checks for Host receipts before dispatching overlapping or dependent work.
- Requirement to confirm/clarify mission if unclear, decompose all Worker tasks into vertical slices (using built-in rules or locally installed `ask-matt` skills), and **always ask the user once for the session/round Worker/review call cap (default from config) before dispatching** — all waves in that session share this single cumulative upper cap (never re-ask or reset per wave; stop dispatching early → still run Step 4 review; on blockers, try multiple distinct approaches and escalate to the user if unresolved).
- Review policy: full-surface review (committed + staged + unstaged + untracked), Leader primary Candidate GO review on all tracks + 1× risk-triggered independent second review (~40% typical share; gate on in-scope acceptance criteria + P0/P1, log P2, default max 1 remediation cycle).
- **Verbatim perpetual handoff rule (aligned with conditional Block 2 / Block 3)**:
  > Before ending this session, refresh Table 4 (if active) and output the applicable closeout blocks in strict order: always output **(1) Plain-Language Summary**; emit **(2) Privileged Host Landing Prompt** only when unmerged code/worktrees await landing outside this session's privileges (or a Host-Integrator aborted) or human-only steps remain (omit if already landed & verified directly with user approval or via Step 4.5 Host-Integrator, or on pure read-only audits); emit **(3) Next Leader Handoff Prompt** whenever multi-round or follow-up work remains—carrying this exact conditional closeout rule forward verbatim into Block 3 for perpetual handoff—or omit Block 3 and state *"Task complete — no next Leader handoff required."* when the goal is complete.

### 3b. Delegated Host-Integrator Dispatch & Compact Receipt Contract (Mode A Auto by Default)
Automatically used in Mode A when the host supports an isolated native subagent (e.g., `invoke_subagent(TypeName="self")`) unless the user set `"host_integrator": "manual"` in `~/.config/go-work/config.json` (pairs with `/goal` for multi-hour autonomous cycles). Local tests, commits, merges, shared-manifest sync, cleanup, and doc refreshes run automatically; external `git push`, remote SSH/deploys, or physical-device actions run only when explicitly authorized by the user. On untrusted repositories, nothing runs until the user confirms (SKILL.md untrusted repository gate).

- **Dispatch payload**: hand the subagent the exact Block 2 checklist above plus explicit abort redlines (abort cleanly and return `status: blocked` with 0 remote side effects on pre-merge test/contract/Base-Drift failure; abort immediately and return `status: rolled_back` on any post-deploy health-check failure, rollback, or safety-redline conflict). While running, the Leader holds strict mutex and does not touch those worktrees.
- **Cycle accounting**: only `status: landed` increments `max_landing_cycles`; clean pre-merge `status: blocked` retries are bounded per batch by `max_premerge_retries` (default `2`); `status: rolled_back` never auto-retries and escalates immediately to the human.
- **`mcp-full` variant**: after Step 4, call `candidate_approve` once per Candidate GO track (`repo_path`, `worktree_path`, its `candidate_digest`, short GO note); then call `<engine>_land_full_access` with `prompt` (the Block 2 checklist), `repo_path`, `candidate_worktrees`, matching `expected_digests`, and `authorized_actions` (subset of `push`, `remote-deploy`, `load-test`, `physical-device`, `credentialed` that the user authorized this turn); the bridge refuses unapproved, unowned, busy, branch-switched, or digest-mismatched candidates, holds candidate leases until the job is published, consumes each approval once (re-approve before a retry), and logs an audit receipt without the prompt. Read the receipt from `<engine>_task_status` `summary`.
- **Required return receipt (strictly `<= 20` lines — never dump raw build/SSH logs into Leader context)**:
  ```text
  status: landed | blocked | rolled_back
  new_base_sha: <commit-or-revision>
  merged_tracks: <track list + cleanup confirmed>
  shared_manifest_sync: <updated & verified | n/a>
  native_verification: <commands + pass/fail counts incl. former [sandbox-boundary] checks>
  key_metrics: <before -> after throughput/latency/memory/pprof highlights>
  artifact_paths: <pprof / load-log / report paths if any>
  docs_updated: <docs/CURRENT-STATUS.md, docs/TODO.md, criteria.json>
  blockers_or_anomalies: <none | exact blocker requiring Leader or human decision>
  ```

## 4. VCS Command Matrix (Git vs SVN)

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
