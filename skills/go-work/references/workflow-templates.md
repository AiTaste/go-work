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
  "svn_isolation": "auto"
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

### 0b. Automated `ai-bridge-mcp` & `ai-bridge-watch` Setup (AI-Executed First)
**Never dump shell commands for the user to copy-paste when you have shell execution capability.** Once the user chooses cross-model pairing during onboarding (or confirms automated setup on a later run), execute the entire setup yourself, self-check every piece, and leave the user with only **one** step: restart the AI session once so the newly registered MCP tools load.

Execute these steps in order:
1. **Check existing registration first**: run the active host's list command (`agy mcp list`, `codex mcp list`, or `claude mcp list`). If the chosen bridge (e.g., `ai-codex`, `ai-claude`, `ai-agy`) is already registered and points to an existing `server.py`, skip installation and simply tell the user to **restart the AI session once** to load it.
2. **Fetch `ai-bridge-mcp` into a stable user path** *(macOS/Linux, Python >= 3.9, Git >= 2.30)*:
   - If `$HOME/.local/share/go-work/mcp/ai-bridge-mcp/server.py` does not exist, run:
     ```bash
     git clone https://github.com/AiTaste/go-work.git "$HOME/.local/share/go-work"
     ```
   - *(Always install to `$HOME/.local/share/go-work` by default—do not point the MCP config at a temporary project checkout unless the user explicitly asks to develop against a local checkout.)*
3. **Auto-detect target CLI & non-standard `PATH`**:
   - Locate the target CLI (`command -v codex` / `claude` / `agy` / `opencode` / `dsh`) and its runtime (e.g., `node` for `codex`).
   - If the binary or its runtime lives outside `/usr/bin:/bin:/usr/sbin:/sbin` (such as `~/.nvm/...`, `/opt/homebrew/bin`, `/usr/local/bin`, or `~/.local/bin`), automatically pass `--env AI_BRIDGE_PATH="<detected_dirs>:/usr/bin:/bin:/usr/sbin:/sbin"` during MCP registration so non-interactive MCP processes always find both the CLI and its runtime after restart.
   - Apply optional user-requested env vars only when the user asks for them:
     - Custom wrapper/proxy script: `--env AI_BRIDGE_<ENGINE>_BIN="/path/to/wrapper"`
     - Required background process check: `--env AI_BRIDGE_REQUIRED_PROCESS="<process_name>"`
     - Codex write loopback/network opt-in (keep **OFF** by default unless the user explicitly opts in, and note it also enables outbound network in Codex's sandbox): `--env AI_BRIDGE_CODEX_WRITE_NETWORK=1`
4. **Register the MCP bridge using the active host's verified native syntax**:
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
6. **Check `ask-matt` in the same pass + run read-only self-checks**:
   - If `ask-matt` is missing, install it right now via §2 so the user never has to restart twice.
   - Verify:
     1. Host `mcp list` shows the newly registered bridge.
     2. `python3 "$HOME/.local/share/go-work/mcp/ai-bridge-mcp/server.py" --help` exits 0.
     3. `$HOME/.local/bin/ai-bridge-watch` resolves to an executable file.
   - Report a concise ✅ summary of what was configured and verified, and give the user the **only** remaining step: **restart the AI session once** so the newly registered MCP tools load, then re-send their `/go-work` request.

> **Manual Fallback (only when shell execution is unavailable or an automated step fails)**: report the exact error concisely and show only the remaining command(s) needed to finish setup.

## 1. Five-Table Handoff Architecture, Initializer & Immutable Phase Criteria

| # | Visibility | Lifecycle | Conventional Path | Purpose |
|---|---|---|---|---|
| 1 | VCS-tracked (Git/SVN) | Fixed | `AGENTS.md` | Engineering rules, project safety redlines (secrets, live environments, protected hosts), canonical build/test commands, handoff & release checks |
| 2 | VCS-tracked (Git/SVN) | Fixed | `docs/CURRENT-STATUS.md` (top table) | **Single source of truth**: latest baseline commit/revision, live deployment/client versions & PIDs, acceptance boundaries |
| 3 | VCS-tracked (Git/SVN) | Fixed | `docs/TODO.md` | Unified backlog, known defects, release queue, closed items |
| 4 | Local (VCS-ignored) | Fixed (refresh every closeout) | `local/master-handoff-YYYYMMDD.md` | Leader handoff memo: strategic progress, key metrics/hotspots, runtime/VCS rules, ready tracks, `rounds_since_retro`, next priorities |
| 5 | Local (VCS-ignored) | **Phase-specific** (replace when milestone ends) | `local/<phase-table>.md` *(e.g. `local/load-nodes.md`, `local/release-matrix.md`)* | Current milestone ops table: environment topology, non-secret connection commands, phase checklists & node redlines |

### Cold-Start Initializer Procedure (New Project Without Tables)
On a brand-new repository, run a lightweight **Initializer pass** before heavy coding so every future session boots in seconds:
1. **Verify `local/` is VCS-ignored AND contains no already-tracked files**:
   - Git: run `git check-ignore -q local/ && [ -z "$(git ls-files local/)" ]`. If ignored fails or any tracked file exists under `local/`, stop and fix before writing Table 4, Table 5, or criteria JSON.
   - SVN: verify `svn propget svn:ignore <repo-root>` contains `local` and `local/` has no versioned entries before writing private files.
2. **Ensure an initial baseline commit exists (empty repo guard)**:
   - On an unborn Git repo without `HEAD`, create an initial baseline commit via an authorized writer before creating any worktrees.
3. **Map or scaffold Tables 1–3**:
   - If the project already uses equivalent docs under different paths, confirm and record the mapping in Table 4.
   - If missing completely, confirm with the user before scaffolding minimal stubs (in Mode A, delegate creation to a Worker or Host Prompt; in Mode B, create directly once confirmed).
4. **Record canonical verification commands**:
   - Capture the repo's exact build, unit-test, race/lint, and smoke-check commands in Table 1 (`AGENTS.md`) or Table 4 so subsequent Leaders never waste turns rediscovering them.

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

## 2. `ask-matt` Installation Guide & Pre-Dispatch Decomposition

### Installing `ask-matt` (`mattpocock/skills`) When Missing
If `ask-matt` is not found in the active agent, **install it automatically via shell once the user confirms** (or in the same pass as §0b setup)—only print manual commands if shell execution is unavailable:
- **Universal (`skills.sh`, works with Claude Code, Cursor, Codex, Antigravity, Copilot, etc.)**:
  ```bash
  npx skills@latest add mattpocock/skills -y
  ```
- **On Codex**:
  ```bash
  codex plugin marketplace add mattpocock/skills
  codex plugin add mattpocock-skills@mattpocock
  ```
- **On Antigravity (AGY)**:
  ```bash
  git clone https://github.com/mattpocock/skills.git "$HOME/.gemini/config/plugins/mattpocock-skills"
  ```
After installing, ask the user to restart/reload the session once (if not already restarting for MCP setup).

### Pre-Dispatch Decomposition Rules (Active `ask-matt` + Offline Fallback)
Use the installed `ask-matt` skills (`/grill-with-docs`, `/to-spec`, `/to-tickets`, `/diagnosing-bugs`, `/codebase-design`, `/tdd`). Only if the user explicitly asks to proceed offline without installing, apply these equivalent rules directly:

1. **Unclear scope or unmade trade-offs** *(fallback for `/grill-with-docs`)*:
   - Inspect existing docs/code for facts first; interview the user only on genuine decisions (one focused decision at a time) until acceptance criteria and non-goals are unambiguous.
2. **Multi-track build** *(fallback for `/to-spec` → `/to-tickets`)*:
   - Break work into **tracer-bullet vertical slices** (each slice independently testable end-to-end), declare explicit **blocking edges** (what must land before what), and separate both **directory write boundaries** and **logical/protocol/schema dependencies**.
3. **Bug or regression** *(fallback for `/diagnosing-bugs`)*:
   - Refuse to patch blindly; require the Worker to build a **tight red feedback loop** (one deterministic command/test that fails on the bug) first, then apply the minimal root-cause fix and prove RED → GREEN.
4. **Module or hot-path refactor** *(fallback for `/codebase-design` + `/tdd`)*:
   - Keep interfaces small and seams clean (deep modules), verify baseline health before editing, write failing behavioral/concurrency/benchmark tests before changing production logic, and avoid speculative abstractions.
5. **Privileged / human-only steps**:
   - Separate out commits/pushes, production deploys, credentials, and physical-device checks into Block 2 (Host Prompt) rather than leaking them into Worker sandboxes.

## 3. Mandatory 3-Block Closeout Skeleton

### Block 1 — 【Plain-Language Summary / 简明汇报】
- Baseline & total real Worker/review calls used vs cap.
- Per-track plain-language summary: root cause / change, measured numbers (before → after), review verdict (Leader primary + independent second review if run; acceptance completeness, P0/P1 status & any logged P2), and explicit unverified boundaries.
- Clear status note: this closes **round handoff**, not final delivery until Host landing & verification finish.
- Optional 1-line `/retro` nudge (only when triggered: milestone sign-off, round hit timeout/blocker/avoidable friction, `rounds_since_retro >= 5`, or major model upgrade).

### Block 2 — 【Privileged Host Landing Prompt / 宿主收尾 Prompt】
- Exact list of ready track/workspace paths, branch names (if any), and non-overlapping directories.
- Exact per-track native verification commands (unit/integration/race/E2E/lint/diff checks).
- VCS landing instructions: **Git** (commit per branch, merge into target branch, non-force `push`) **or SVN** (`svn update`, serialize `svn add/rm` & verify `svn status`/`svn diff --cl <track>`, apply patches if ZFS/Btrfs/CoW/sparse clones were used, `svn commit`).
- **Mandatory post-merge joint verification & integration-edit review**: after integrating all kept tracks together, run cross-module / shared-path build & regression tests before any deploy, packaging, or release step. If conflict resolution or integration introduces new edits beyond the reviewed candidates, record and review/verify those integration edits specifically.
- Deployment, packaging, or real-device verification checklist + project safety redlines + **post-merge** workspace/clone/snapshot cleanup.
- Instruction to refresh `docs/CURRENT-STATUS.md` top table and `docs/TODO.md` with actual receipts.

### Block 3 — 【Next Leader Handoff Prompt / 下一任总控接力 Prompt】
Must include:
- Activation cue: follow `go-work` skill (load `~/.config/go-work/config.json` + optional `local/go-work.json`, auto-select Mode A / Mode B, discover Git / SVN root & target branch dynamically).
- Exact 5-table read list (Tables 1–4 + current Table 5 path, plus `local/<phase>-criteria.json` if active) and matching VCS baseline verification command.
- Handoff readiness note: explicitly state any pending Host-landing tracks in Table 4 so the next Leader checks for Host receipts before dispatching overlapping or dependent work.
- Requirement to confirm/clarify mission if unclear, decompose all Worker tasks with `ask-matt` (guide installation if missing), and **always ask the user for the session Worker/review call cap (default from config) before dispatching** — treat it strictly as an upper cap (stop dispatching early → still run Step 4 review; on blockers, try multiple distinct approaches and escalate to the user if unresolved).
- Review policy: full-surface review (committed + staged + unstaged + untracked), Leader primary Candidate GO review on all tracks + 1× risk-triggered independent second review (~40% typical share; gate on in-scope acceptance criteria + P0/P1, log P2, default max 1 remediation cycle).
- **Verbatim perpetual handoff rule**:
  > Before ending this session, refresh Table 4 and output the 3 closeout blocks in strict order: (1) Plain-Language Summary, (2) Privileged Host Landing Prompt, and (3) Next Leader Handoff Prompt—carrying this exact 3-block closeout rule forward verbatim into Block 3 for perpetual handoff.
