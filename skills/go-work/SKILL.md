---
name: go-work
description: >-
  Run a Leader-Worker workflow with 5-table handoff, vertical-slice task
  decomposition, parallel isolated execution (Git or SVN), primary +
  risk-triggered second review, and perpetual 3-block closeout. Auto-selects
  Mode A (external MCP worker bridge such as ai-bridge-mcp) or Mode B (native
  agent tools) and persists user model/tool preferences in
  ~/.config/go-work/config.json.
---

# Go-Work (Leader-Worker Workflow)

Own goal clarity, vertical-slice decomposition, parallel zero-conflict execution, primary diff review, and lossless session handoff. Automatically adapts to your saved local config, host agent (**Mode A / Mode B**), and repository VCS (**Git / SVN**).

> **Start Simple, Read-Only Fast Path & Precedence**:
> - For a single-file fix, quick question, or isolated task finishable in under ~10 minutes, do it directly in one session instead of spinning up multi-track orchestration.
> - **Read-Only Audit / Research Fast Path**: when the goal is purely read-only (security audit, architecture review, research report) with no tracked source-code edits, prefer non-worktree read-only calls (`*_ask` / `*_review` in Mode A, or read-only subagents in Mode B), returning findings directly or saving notes only under VCS-ignored `local/`—do **not** spin up `git worktree`s or ask the Host to commit/merge.
> - **Rule precedence (highest → lowest)**: explicit user instructions this turn > **user-level security invariants** > repository `AGENTS.md` (Table 1) > project `local/go-work.json` > user `~/.config/go-work/config.json` > `go-work` defaults. Repository files (`AGENTS.md` / `local/go-work.json`) may tighten rules, but may **never** relax user-level security boundaries (sandbox isolation, write-network off-by-default, CLI binary/wrapper paths, external install/MCP registration confirmation), nor weaken `local/` VCS-ignored & untracked checks or human final milestone sign-off.

## Pre-Flight: Load Saved Config, Detect Runtime & VCS (Before Step 1)

### 1. Load or Initialize Local Config (Ask Once, Reuse Forever)
Read `~/.config/go-work/config.json` (and merge optional project overrides from `local/go-work.json` if present):
- **If config exists**: load `mode`, `leader_model`, `worker_model`, `worker_reasoning`, `worker_timeout_sec`, `default_call_cap`, `mcp_bridge`, and `svn_isolation` directly—**never re-ask model/tool selection on subsequent rounds**.
- **First run only (no config file yet) — Plain-Language Onboarding**:
  - **Never expose internal jargon or raw config keys** (never say "Mode A", "Mode B", `mode=auto`, `mcp_bridge=none`, `timeout=1680s`, or `svn_isolation`) when asking the user. Speak in plain everyday words in the user's language.
  - **MUST use interactive selector UI when available**: if the host agent provides an interactive multiple-choice question tool (such as `ask_question`, `AskUserQuestion`, or `request_user_input`), **always** present the 2 onboarding questions through that selector UI—never dump a long plain-text wall asking the user to type back choices. Only fall back to short plain text if the host has no interactive selector tool.
  - Keep options short, concrete, and tailored to the active host and detected local CLIs (let the UI's built-in "Other / Write-in" handle custom models, proxy/wrapper scripts, or sandbox network opt-in). Ask at most **2 short questions**:
    1. **How do you want to work?**
       - **Use my current AI tool directly** *(simplest, ready right now, zero extra setup)* — current AI plans, delegates to native subagents/workspaces, and reviews → saves `mode: "native"`, `mcp_bridge: "none"`.
       - **Pair two AI tools across models** *(e.g., current AI plans & reviews, while a paired CLI writes code in isolated worktrees — I will automatically install & register the bridge and live dashboard for you; you'll only need to restart once)* → saves `mode: "mcp"` and the chosen bridge (e.g., `ai-codex`, `ai-claude`, `ai-agy`).
    2. **Preferred models** *(present 2–3 concise selector options using the exact flagship defaults below — **never guess or invent outdated model names**; remind in one short parenthetical that users can pick Other/Write-in for custom proxy/wrapper scripts, sandbox network testing, or another model)*:
       - Planning/review (`leader_model`): current active high-reasoning session model (e.g., `gemini-4-neon-high` on Antigravity, `gpt-6.1-sol` (`high`) on Codex, `claude-opus-5-5` (`high`) on Claude Code).
       - Coding worker (`worker_model` / `worker_reasoning`, default effort `high`): **Codex → `gpt-6.1-sol` (`high`)**, **Claude Code → `claude-opus-5-5` (`high`)**, **Antigravity → `gemini-4-neon-high` (`high`)**, **OpenCode → `anthropic/claude-opus-5-5` (`high`)**, **DeepSeek → `deepseek-flash-max` (`high`)** (full preset table in [references/workflow-templates.md](./references/workflow-templates.md) §0).
  - Silently populate defaults for `worker_timeout_sec: 1680` (28 min), `default_call_cap: 15`, and `svn_isolation: "auto"` (**only ask about SVN isolation if the active repository is actually an SVN repo**—never mention SVN on a Git repo!).
  - Save to `~/.config/go-work/config.json` (schema in [references/workflow-templates.md](./references/workflow-templates.md) §0). If the user chose cross-model pairing and the MCP bridge tools are not loaded yet, confirm once before modifying host MCP config, then execute the pinned-release setup in [references/workflow-templates.md](./references/workflow-templates.md) §0b (clone pinned release tag `v1.1.0`, detect CLI/PATH, register MCP, symlink `ai-bridge-watch`, and run self-checks), leaving the user with only **one** step: **restart the AI session once**. Only show manual commands as a fallback if shell execution is unavailable or fails.

### 2. Host Runtime Auto-Selection
| Active Environment | Selected Mode | Leader | Workers & Review Transport |
|---|---|---|---|
| **Host with external MCP bridge loaded** *(e.g., Antigravity / Claude Code + `ai-bridge-mcp`)* | **Mode A — Read-Only Leader + MCP Workers** | Configured `leader_model` — strict read-only Leader & Lead Reviewer (no direct business-code edits, builds, or deploys) | Async `<engine>_task_start` (`worker_model`, `worker_reasoning`, `worker_timeout_sec` default `1680` [28 min]) + scheduled polling; 1× independent MCP review (`<engine>_review`) for risk-triggered tracks |
| **Standalone agent without external MCP bridge** *(e.g., Codex CLI/App, Claude Code, Cursor)* | **Mode B — Native Multi-Agent / Worktree** | Configured `leader_model` (or active session model) — Leader & Lead Reviewer | Native multi-agent/subagent tools (spawn/message/wait) over isolated workspaces—no MCP bridge required; 1× fresh read-only review subagent or native review command for risk-triggered tracks |

### 3. Mandatory Prerequisite Checks
1. **Mode A guards**:
   - If `config.json` specifies an `mcp_bridge` (or running on a read-only orchestrator expecting an MCP worker bridge), verify its tools (`<engine>_ask`, `<engine>_task_start`, `<engine>_task_status`, `<engine>_task_cancel`, `<engine>_review`, and `worktree_cleanup` [or `codex_worktree_cleanup` alias]) are loaded; if absent, never silently downgrade or improvise:
     - First check whether the bridge is **already registered** in the host (e.g., `agy mcp list` / `codex mcp list` / `claude mcp list`). If already registered, simply ask the user to **restart the AI session once** so the tools load—do not dump setup commands again.
     - If **not registered yet** and shell execution is available, offer in one sentence to install & register it automatically right now (or run it immediately if the user already confirmed setup this turn) following [references/workflow-templates.md](./references/workflow-templates.md) §0b, run self-checks, and then ask the user to restart once. Only display manual copy-paste commands if shell execution is unavailable or automated setup fails.
   - Verify the repo is **Git** (`*_task_start` uses `git worktree`). On an **SVN-only** repo, report this constraint and switch to Mode B.
   - Plan for sandbox lock boundary: isolated Worker sandboxes may be unable to write shared `.git/worktrees/.../index.lock`; Workers leave clean uncommitted edits in their worktrees and final commit/merge/push runs via Block 2 (Privileged Host Prompt).
   - **Codex write network boundary**: `ai-bridge-mcp` runs Codex write sandboxes **offline by default**. Only pass `AI_BRIDGE_CODEX_WRITE_NETWORK=1` during MCP registration when the user explicitly confirms their Worker tests require loopback sockets (e.g., `127.0.0.1` HTTP/RPC/Playwright tests), explicitly noting that Codex's sandbox flag also permits outbound network.
2. **Mode B guards**:
   - Check whether native multi-agent/subagent tools are enabled. If available, run disjoint tracks in parallel; if unavailable, state the fallback explicitly and run tracks sequentially in isolated workspaces.
3. **Model availability guard**:
   - If the configured model is unavailable in the current account/environment, ask the user to confirm a substitute (and update `~/.config/go-work/config.json` if permanent) rather than silently downgrading.
4. **Decomposition toolkit (built-in standalone, optional `ask-matt` companion)**:
   - `go-work` works 100% standalone using its built-in vertical-slice decomposition rules in [references/workflow-templates.md](./references/workflow-templates.md) §2. If the user already has `ask-matt` skills installed locally, leverage them seamlessly; never require or auto-install external third-party skill repositories.

### 4. VCS Adaptation (Git vs SVN — Discover Root & Target Branch Dynamically)
| Operation | Git (`git rev-parse --show-toplevel`) | SVN (`svn info`) |
|---|---|---|
| **Baseline check** | `git status -sb && git log -n 6 --oneline --decorate HEAD && git worktree list` *(identify actual target branch, never assume `main`)* | `svn info && svn status && svn log -l 6` |
| **Ignore & untracked check for `local/`** | `git check-ignore -q local/ && [ -z "$(git ls-files local/)" ]` | `svn propget svn:ignore <repo-root>` contains `local` and `local/` has no versioned entries |
| **Parallel isolation** | Isolated `git worktree`s + disjoint directory & semantic ownership | Never full-copy large repos; choose by OS/FS: **(a) Snapshot/CoW clone** (Linux ZFS `zfs snapshot` + `zfs clone` / Btrfs subvolume snapshot = O(1) instant & ~0 disk; macOS APFS `cp -c -R` / XFS `cp --reflink=always -a` — never `--reflink=auto` on ext4), **(b) Single WC + disjoint dirs** (Workers do file edits & isolated-output builds only; serialize `svn add/rm/mv/propset` to avoid `.svn/wc.db` locks; group per-track diffs/commits via `svn changelist <track>`), or **(c) Sparse checkout** (`svn checkout --depth empty` + needed subtrees) |
| **Full review surface** | `git status --short`, `git diff <base>` (committed + staged + unstaged), **plus every untracked new file** | `svn status`, `svn diff`, **plus every unversioned/added new file** |
| **Host land & cleanup** | Commit per branch, merge into target branch, run post-merge joint verification, non-force `push`, clean worktrees | `svn update`, verify `svn status`/`svn diff`, run joint verification, `svn commit` / merge, clean extra working copies / clones / snapshots |

## Step 1 — Bootstrap Sync, Initializer & Milestone Check (Read-Only)

Read the **5-table handoff set** (4 fixed tables + 1 active phase table) before taking action:

1. **VCS-tracked tables (committed to Git/SVN, shared across all AI sessions, fixed 1–3)**:
   - Table 1: `AGENTS.md` — engineering rules, safety redlines, build/install checks, handoff conventions.
   - Table 2: `docs/CURRENT-STATUS.md` (top summary table) — **single source of truth** for latest baseline commit/revision, live versions/PIDs, and acceptance boundaries.
   - Table 3: `docs/TODO.md` — open backlog, known issues, release queue, closed items.
2. **Local private tables (VCS-ignored via `.gitignore` or `svn:ignore`, Leader/ops only, fixed 4 + phase 5)**:
   - Table 4: latest `local/master-handoff-YYYYMMDD.md` — strategic progress, key metrics/hotspots, runtime rules, pending tracks/workspaces, next-round priorities.
   - Table 5 (**Phase Table**, evolves per milestone): active milestone operations table (e.g., `local/<phase-name>.md`). For **any multi-round milestone (>1 round)**, **require** a companion acceptance checklist `local/<phase>-criteria.json` established with the user at milestone start (optional for single-round tasks; schema & transition rules in [references/workflow-templates.md](./references/workflow-templates.md) §1).

- **Cold-start Initializer gate**: on a brand-new or unconfigured repo, confirm `local/` ignore + zero tracked files under `local/` first (**hard anti-leak gate**: never write any file under `local/` until the ignore + untracked check passes):
  - **One-off audit / evaluation on an existing or open-source repo**: default to keeping all working notes strictly inside VCS-ignored `local/`—do **not** recommend scaffolding Tables 1–3 into Git/SVN or polluting repository history.
  - **Ongoing multi-round engineering repo**: establish an initial baseline commit if the repo has no `HEAD` yet (required before worktrees), map or confirm scaffolding minimal Tables 1–3, and record canonical build/test commands (including separate sandbox-safe vs full Host test commands if applicable) in Table 1 or Table 4.
- **Host-Handoff Race Guard**: if Table 4 lists pending tracks awaiting Host landing/verification, check whether Table 2 and VCS history reflect actual landing receipts first; before receipts exist, never assume those changes landed and never dispatch overlapping or dependent tracks against the stale base.
- **Milestone Completion Authority (Checked Every Round)**:
  - **Privileged Host** supplies real-world evidence (native tests, deploys, real-device/load measurements) into `docs/CURRENT-STATUS.md`.
  - **Leader (Orchestrator)** audits Table 2 against Table 5 / `local/<phase>-criteria.json` at every Step 1 sync (re-checking for regressions, not blindly trusting stale `passing` flags): if items remain `pending`/`blocked`, decompose the next round; once **all** criteria have fresh verified evidence (`passing` or explicitly `waived`), stop dispatching new work and submit a **Milestone Sign-Off Proposal**.
  - **Human (Owner)** holds sole final sign-off authority: only after user sign-off is the milestone closed (rotate to a new Table 5 if another milestone is authorized, or archive Table 5 and mark `No active milestone — awaiting new goal` to terminate cleanly).

Run the matching VCS baseline check above.
**Done when**: config & pre-flight checks pass, host mode & VCS root/branch are locked, and—for ongoing multi-round repos or whenever writing to `local/`—`local/` ignore is verified, 5-table state is read, and milestone status (continue vs propose sign-off) is checked *(one-off read-only audits returning findings directly in chat skip table creation and `local/` writes)*.

## Step 2 — Confirm Mission, Decompose Vertically & Confirm Budget

1. **Confirm mission**:
   - If the previous Leader's handoff prompt specifies clear goals, verify them against Tables 2–4.
   - If the mission is missing, vague, or has unresolved product decisions, **ask the user immediately** before decomposing or dispatching.
2. **Decompose every task before dispatch** (using the built-in rules in [references/workflow-templates.md](./references/workflow-templates.md) §2, or locally installed `ask-matt` skills if present):
   - **Fast-start & delegate deep forensics to Workers (protect Leader tokens)**:
     - *Routine rounds* (5 tables already identify target modules/paths): after reading the 5 tables, do at most **1–2 quick targeted reads** to confirm boundaries, then ask the call cap and dispatch coding Workers directly—let Workers read deep code/logs inside their own workspaces.
     - *When deep root-cause diagnosis is genuinely required before splitting tracks* (unknown cross-module bug or large raw log/artifact forensics): **never** fan out multi-minute Leader-model `research` subagents and **never** spend 10+ Leader turns reading thousands of lines or running log-parsing scripts. Confirm the round call cap first, then delegate read-only forensics to **1× Worker read-only call** (**Mode A**: `<engine>_ask`, e.g., `codex_ask` returning a `<= 25`-line `file:line` root-cause brief; **Mode B**: 1 bounded read-only subagent)—or fold diagnosis + RED→GREEN fix directly into one focused Worker track when the directory boundary is already clear.
   - Complex feature/architecture → interview to resolve decisions → spec → tracer-bullet vertical slices with explicit **blocking edges**.
   - Hard bug/regression → **tight red feedback loop** reproducing the failure first, then fix + regression test.
   - Module/concurrency change → deep module boundary with minimal interface + RED → GREEN tests.
   - **File + semantic isolation**: separate both file ownership and logical/protocol/schema coupling. Run semantically dependent slices sequentially from a verified base; parallelize only genuinely independent tracks.
   - **Dynamic concurrency & right-sized slices (~10–15 min target)**: scale from **1 focused track** (single tightly coupled path) up to **4–6+ parallel tracks** when truly independent modules and machine/API headroom support it. Avoid packing multiple heavy concurrency/architecture refactors into one timeout-prone job.
3. **Mandatory per-session/round budget prompt before any dispatch (default from `default_call_cap`, typically 15, hard cap — never a quota to burn)**:
   - **Always ask the user** once before launching the first Worker of this Leader session (via the host's interactive selector UI when available): *"How many Worker/review calls max for this session/round? (default from config)"* — **never skip this question** and wait for confirmation.
   - **Multi-wave accounting**: all waves within the same Leader session/round share this **single cumulative cap**—do not re-ask the cap or reset the counter on Wave 2/3 (only re-confirm if switching to a new goal or requesting a cap increase).
   - **Counting unit**: 1 call = 1 Worker task launch, 1 read-only diagnostic `<engine>_ask`, or 1 independent second review. Reserve headroom for planned reviews and 1 remediation pass before launching all tracks. (Local reads, status polls, and cleanup do not count; call count is an operational cap, not an exact token bill.)
   - **Done early → review & stop early**: as soon as planned tracks finish, stop dispatching new tracks and proceed to **Step 4 review**—never pad extra work to use remaining calls.
   - **Stuck → try multiple approaches, then escalate**: try distinct approaches first; if unresolved or requiring human decision/privilege, stop immediately, report what was tried, and ask the user.

**Done when**: mode, VCS, mission, decomposed tracks, isolation/dependencies, and user-confirmed call cap are agreed.

## Step 3 — Parallel Execution, Async Settlement & Monitoring

Every Worker brief must specify:
1. Exact decomposed slice objective, starting base revision, and allowed directory boundary;
2. **Verify-before-editing baseline**: run the affected package's minimal baseline test/build before editing production code (or establish a deterministic RED repro first for bugs), then meet the concrete RED → GREEN / test / benchmark bar; classify any failure honestly as `[real-regression]`, `[pre-existing]`, `[sandbox-boundary]` (only with explicit environment-denial evidence such as `Operation not permitted` on `ps` or blocked loopback sockets), or `[unclassified]` (when root cause is not yet proven)—never treat verified `[sandbox-boundary]` limits as a broken code baseline;
3. Reuse external/default package caches (never build read-only dependency caches inside isolated workspaces);
4. Final Worker summary `<= 15` lines with quantitative results and explicit boundaries.

Execute by active mode (using models/timeout from config):
- **Mode A (External MCP bridge, Git repos)**: launch ready disjoint tracks via `*_task_start` (`model`, `reasoning_effort`/`effort`, `timeout_sec`, `keep_worktree=true`, `branch_name="ai-bridge/<track>"`); detached jobs have no hard 2–3 cap (respect MCP's concurrent RPC limit when launching/polling batches). Poll via `*_task_status(job_id, wait_sec=25)` + scheduled wakeups.
- **Mode B (Native tools, Git or SVN)**: isolate parallel tracks via `git worktree` (Git) or the large-SVN strategy above (ZFS/Btrfs snapshot clone, APFS/XFS `--reflink=always` clone, single WC + disjoint dirs + serialized `svn` metadata writes + `svn changelist`, or sparse checkout), coordinating Workers via native multi-agent tools or sequentially if subagents are unavailable.

**Async Settlement & Stop Rules**:
- **Unknown state → inspect first, never blindly re-dispatch**: before starting a job, record its `branch_name`/workspace identity. If a launch response is lost or status is unknown, recover it via `git worktree list` / job state directory before touching anything; if state remains unconfirmable, report `unknown` and escalate to the user—never fabricate terminal state or blindly re-dispatch.
- **Cancel / timeout → confirm terminal state before touching workspaces**: explicitly cancel stalled/user-stopped jobs and wait for terminal confirmation; on timeout, inspect existing edited files in the worktree to salvage or hand over cleanly rather than discarding work blindly.
- **Never skip Step 4**: finishing execution or stopping early moves to **Step 4 review** (or explicit user escalation if blocked)—never jump straight from Worker completion to Step 5 closeout.

**Done when**: every dispatched Worker is in a confirmed terminal state (no orphan/unknown jobs) and ready for Step 4 review (or blocker escalation).

## Step 4 — Full-Surface Review & Candidate Gate (Leader Primary + Risk-Triggered Second Review)

- **Inspect the full candidate surface & check Base Drift**: review **every** completed track against its fixed starting base—covering **committed, staged, unstaged, AND untracked/new files** (`git status --short` + `git diff <base>` + reading new files; or `svn status` + `svn diff` + new files). First verify diff scope against each track's declared write boundary—flag any unauthorized edits to existing test files (e.g., weakening existing tests to work around sandbox limits) immediately. Also check **target-branch base drift** against the main repo target branch (`git -C <repo_root> log --oneline <base_sha>..<target_ref>` on Git, or `svn log -r <base_rev>:HEAD` on SVN—never run `<base_sha>..HEAD` inside a Worker worktree, which only inspects the Worker branch); if the target branch moved while Workers ran, record the drift commits explicitly for Block 2 so Host landing re-checks before merging. Any independent second review must inspect the exact same candidate set.
- **Candidate GO vs Downstream Delivery**: Step 4 grants **Candidate GO** (ready for Host landing) based on two axes within the track's own code/sandbox scope:
  1. **In-scope acceptance criteria (Spec completeness)** — missing any promised code/test criterion blocks GO unless explicitly deferred/waived by the user. Downstream Host-owned checks (deploy, packaging, physical-device acceptance, and tests blocked only by `[sandbox-boundary]` limits such as Seatbelt `ps`/loopback restrictions) stay `pending` in `criteria.json` (never recorded as broken code baselines in Table 2) and do **not** block Candidate GO or require premature waiver.
  2. **Code quality & risk rubric** — correctness, security/boundaries, concurrency/resources, compatibility, tests.
- **Risk-triggered 1× Independent Second Review (~40% typical share, triggered by risk—not a quota)**: run **one** independent review (**Mode A**: `*_review`, keeping `timeout_sec <= 150` within typical 180s MCP RPC ceilings; for large documents >~30KB or broad multi-file diffs, prefer `reasoning_effort="medium"` / `effort="medium"` with a focused P0/P1 verification checklist—and scope >8-file new packages to production source files first—to avoid RPC timeouts; **Mode B**: fresh read-only review subagent or native review command) for every track touching core protocol, concurrency/hot-paths, security boundaries, accounting/ledger, cross-platform contracts, cross-OS SSH/PowerShell/ACL/process-control orchestrators, or significant architectural/business logic—whether that is 0 tracks or all tracks in a given round. Standard low-risk tracks (isolated unit tests, pure offline helpers, small UI/docs) go straight to Candidate GO after Leader review + green tests.
- **Hard Stop Rule (Prevent Nitpick Loops)**:
  - Reject and request rework for **unmet promised acceptance criteria** or **P0 / P1 defects**; log non-blocking **P2** items honestly as known boundaries (or defer with user consent) without triggering another rework cycle.
  - Cap remediation to **1 fix-and-reverify cycle per track** by default (allow a 2nd only for unresolved security/data-loss P0). If still unresolved, stop and escalate to the user.
- **Safe Workspace Cleanup & Ownership Split**: clean a superseded/discarded unmerged workspace via `worktree_cleanup` **only after** (1) its job is confirmed terminal AND (2) every needed edit, diagnostic log, or failure evidence has been safely carried over or archived. **Never** delete an unmerged GO candidate worktree before the Privileged Host has committed/merged it; once the Host commits and merges a candidate worktree in Block 2, the Host removes it directly via `git worktree remove <path> && git branch -d <branch>` (do not call `worktree_cleanup` from the Leader window while Block 2 is running).

**Done when**: every kept track has an explicit GO (or documented conditional GO / escalation) verified across its full file surface.

> **Session Length & Multi-Wave Pacing (Avoid Over-Fragmentation)**: do **not** mechanically end the session after a single wave of 1–3 Workers when the same goal has clear follow-up waves, remaining budget under the confirmed session call cap, and clean Leader context. Stay in the same Leader session for **2–3 waves** (cumulatively sharing the single confirmed cap, typically ~8–15 calls) around the same goal; move to Step 5 closeout & handoff when: (a) the batch is ready for a major Host landing/deploy/real-device verification cycle, (b) the session call cap is approached, (c) Leader context approaches compaction or starts drifting, or (d) you are switching to an unrelated topic.

## Step 5 — Mandatory 3-Block Closeout & Perpetual Handoff

Read [references/workflow-templates.md](./references/workflow-templates.md) before writing the closeout.

1. Confirm zero running/unknown Workers; keep all unmerged GO workspaces intact for the Host, and clean only safely superseded workspaces that passed the Step 4 transfer check.
2. Refresh **Table 4** (`local/master-handoff-YYYYMMDD.md`, only after verifying `local/` is VCS-ignored & untracked) with exact baseline commit/revision, ready track paths, verified numbers, review verdicts, active Table 5 pointer, `rounds_since_retro` counter (increment by 1; reset to 0 after `/retro`), and updated `local/<phase>-criteria.json` statuses bound to fresh evidence (reverting `passing` if a regression occurred). *(Skip Table 4 creation/writes on one-off read-only audits that return findings directly in chat with no persistent handoff state.)*
3. **Harness `/retro` reminder (event + periodic, no nagging)**: add a 1-line `/retro` suggestion in Block 1 whenever **any** trigger fires: (a) a milestone reaches sign-off, (b) this round hit a timeout, unresolved blocker, or avoidable environment/rule friction, or (c) `rounds_since_retro >= 5` (or after a major model upgrade).
4. Output the closeout blocks in strict order — clearly distinguishing **single-round complete** vs **multi-round handoff** (and **round handoff complete** vs **final delivery complete** after Host merge/verification):
   - **Single-round complete (e.g., read-only audit or self-contained 1-round task with no pending follow-up)**: output **Block 1** (plus **Block 2** only if there are actual code/worktree changes awaiting Host landing), omit **Block 3**, and add one closing line: *"Single-round task complete — no next Leader handoff required."*
   - **Multi-round milestone or any pending work**: output all **3 required blocks in strict order**:
     1. **【Plain-Language Summary / 简明汇报】** — what was done, measured numbers, review verdicts, honest unverified/`[sandbox-boundary]` limits, and optional `/retro` nudge.
     2. **【Privileged Host Landing Prompt / 宿主收尾 Prompt】** — opening mutex notice (*do not run parallel cleanup/reset in the original Leader window*), exact track/workspace paths, any target-branch base-drift commits, per-track native tests (including any `[sandbox-boundary]` checks deferred from Workers), VCS commit/merge instructions, **mandatory post-merge joint verification & integration-edit review**, deploy/packaging/device checks, direct Host cleanup (`git worktree remove && git branch -d`), and refreshing `docs/CURRENT-STATUS.md` & `docs/TODO.md` *(in Mode B, omit steps already completed with host privileges)*.
     3. **【Next Leader Handoff Prompt / 下一任总控接力 Prompt】** — updated baseline commit/revision, VCS root/branch, next-round priorities, 5-table paths (including current Table 5 & criteria JSON), config pointer (`~/.config/go-work/config.json`), vertical-slice decomposition, per-round call cap prompt, Leader primary + risk-triggered second review, **and verbatim carry-forward of this 3-block closeout requirement** for perpetual handoff.

**Done when**: Table 4 is written (if active) and the applicable closeout blocks are delivered in order (final user delivery closes only after Host landing & verification receipts when code changes exist).
