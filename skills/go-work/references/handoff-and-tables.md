# Handoff, Milestone Criteria & Step 5 Closeout

## 1. 4 Core Ledgers + Optional Tier-R Hosts

### Core ledgers for every multi-round repo

1. **`AGENTS.md`** is fixed and VCS-tracked. Keep durable repo rules, canonical build/test commands, safety redlines and `Worker Environment` here.
2. **Cross-session handoff** is VCS-ignored. Use `local/master-handoff-YYYYMMDD.md` for a single topic or `local/handoff-<topic>-YYYYMMDD.md` per topic. Record the verified baseline and each track's `logical_track_id`, `depends_on`, `allowed_paths` and state (`queued|running|in_review|rework|go_ready|landing|landed|blocked`).
   - Checkpoint each dispatch with `job_id`, branch, workspace and `base_sha`. Append the summary, review verdicts, `candidate_digest` and `content_digest` on settlement. Link replacements to the prior worktree and increment `candidate_generation`. Preserve `logical_track_id`, prior landing batch ID and retries across generations and rebatching.
   - The manifest's `resume_count` governs the bridge cap for one worktree generation only. Replacements start at `resume_count=0`. The handoff's cumulative logical-track rework count governs workflow limits and escalation. Never reset it on replacement or rebatching.
   - Durably checkpoint all planned tracks before landing. During landing only the Host writes integration receipts, `criteria.json` and the Regression Matrix. Buffer Design Brief drafts in memory until settlement, then revalidate and record before use.
   - Before landing or backfill, check every active or proposed sibling's actual workspace and mutable artifacts against the `Worker Environment` exclusions below per [vcs-and-mode-b.md](./vcs-and-mode-b.md) §2 A-01. Serialize landing with any sibling whose in-repo paths lack proven exclusions.
   - During landing the Leader may dispatch and write dispatch rows only with A-01 isolation and documented Host exclusions for `local/`. Both handoff writers must use `<canonical-file-slug>.lock` per VCS §3 even within one session. Without these safeguards defer new dispatches and row updates until settlement, including with external worktrees.
   - Record `round_metrics`, `rounds_since_retro`, `last_retro_summary`, `last_regress_ref` and `rounds_since_regress` along with the active matrix path, any Tier-R Hosts path, the current milestone and next priorities.
3. **`local/<phase>-criteria.json`** is VCS-ignored and required for multi-round milestones. Freeze immutable acceptance criteria at kickoff, bind evidence to each result and require human final sign-off.
4. **Regression Matrix** is active by default for multi-round repos. One-off read-only audits and the Direct-Edit Fast Lane create zero ledgers.

### Regression Matrix placement

Keep exactly one active file per repo. Never use both placements or split by topic, phase or session. Record the active matrix path in the handoff.

- Reuse `docs/REGRESSION-MATRIX.md` in place if present. Never create a local copy. If both already exist, only the tracked file is active. Leave the local file untouched and flag the duplicate in the handoff.
- Otherwise reuse `local/regression-matrix.md` in place if present. Before any local write, pass the cold-start anti-leak gate below.
- In Auto Mode for trusted, owned multi-round repos, create missing tracked `AGENTS.md` and, if neither matrix exists, tracked `docs/REGRESSION-MATRIX.md` without prompting. Route both through normal review and landing. Apply the dual-lock initialization below to concurrent creation and recheck both placements at landing under both locks. If another session won, reuse its matrix and re-review any revised candidate. Log created ledgers in Autonomous Decisions.
- Never create tracked ledgers in untrusted repos, external PRs, one-off audits, the Auto-Gear fast lane or during `verify`. Respect read-only and scope restrictions. In other Auto Mode cases use the ignored placement only if neither matrix exists and ledger writes are allowed. Never initialize either placement during `verify`.
- Outside Auto Mode, if neither exists, recommend tracked `docs/REGRESSION-MATRIX.md` for owned long-lived repos and ask for confirmation before creating it, just as for a missing `AGENTS.md`. Default to VCS-ignored `local/regression-matrix.md` for external PRs, to avoid Git history changes or while confirmation is absent.
- For concurrent initialization when neither placement is known to exist, acquire `<canonical-file-slug>.lock` for both paths in order, first `docs/REGRESSION-MATRIX.md`, then `local/regression-matrix.md`. Recheck both paths under both locks before creating either file. Reuse any existing matrix and never create a second file. If both paths are still absent, create only the chosen matrix while holding both locks. Release in reverse order.
- For routine edits by concurrent sessions, lock the active path with `<canonical-file-slug>.lock` per [vcs-and-mode-b.md](./vcs-and-mode-b.md) §3. Re-read under lock, update only relevant rows and preserve other rows byte-for-byte. Follow [regress.md](./regress.md) for minimal coverage, maintenance and verification.

### Optional Tier-R Hosts

Enable only for Tier-R remote, multi-host, load or physical-device projects. Reuse legacy `local/<phase>.md` in place or use `local/<phase>-hosts.md`. Keep topology, non-secret connection commands, node redlines and the user-approved test-host allowlist VCS-ignored. Permissions are never self-granted. Never infer authorization from connection commands.

Saved allowances cover only authorized native operations, bounded Leader probes and Auto Mode reversible resets on listed hosts. They never authorize `mcp-full` `authorized_actions`, which require explicit user authorization this turn. See [host-remote.md](./host-remote.md).

### Conditional Design Brief & Durable Decisions

Before slicing agree on scope, gates and criteria outside Auto Mode. In Auto Mode derive them from the actionable goal and log assumptions. With an empty command and no actionable unfinished handoff, stop and report the missing goal.

Before dispatch, freeze a Design Brief if **any one** risk applies. Check for shared cross-module contracts, external protocol/wire/MCP schema or cross-version behavior, persistence semantics or migrations, critical invariants (ownership, mutex, concurrency, lifecycle), hard-to-reverse operations, or two or more architectural routes needing explicit trade-offs. File count alone never triggers a brief. Mechanical renames across many files need none, while a one-line persistence or contract change does.

Use five lines in the active handoff. Aim for 100–200 words and expand for complex decisions. No extra planning agent, mandatory standalone file or extra approval round.

```markdown
### Design Brief — <id>

- Goal / non-goal:
- Decision / rejected alternative:
- Contracts / invariants:
- Compatibility / rollback:
- Acceptance / evidence:
```

Freeze observable behavior, module contracts, invariants, compatibility and acceptance. Workers choose internal helper decomposition, private naming and local implementation details.

Before splitting producer and consumer tracks, bind both to a shared canonical schema in the Design Brief or freeze exact field names, nesting, types, errors, defaults and edge-case examples under **Contracts / invariants**. Never guess the contract from mocks or invent mock payloads to fill gaps. If unclear, complete a contract-first slice before splitting. Under **Acceptance / evidence**, name the primary flow that connects both real endpoints and its expected result.

Every affected Worker brief (initial, resumed, rework or replacement) must include the relevant frozen contracts, invariants and acceptance criteria inline. A decision ID is optional. Never send only a `local/` path or “see handoff”. Omit unrelated notes.

On conflict, the Worker pauses affected work and reports the conflicting clause, code location or reproducible evidence, and blast radius to the Leader for a decision. Workers must never unilaterally weaken contracts, edit acceptance criteria or relax tests. If the Leader revises a shared contract, update the handoff, re-notify all affected tracks and re-check prior results for validity. Independent work may continue.

**6-month rule** — Track only decisions a maintainer six months later without session logs must know to change the system safely. Examples include long-term module boundaries, persisted formats and compatibility commitments, concurrency and ownership invariants, and durable trade-offs. Update existing `ARCHITECTURE.md`, ADRs or module docs in VCS when present. Never scaffold an ADR directory by default. Keep temporary plans, Worker splits, temporary test workarounds and round-only rejected options in `local/` handoffs.

**Auto Mode** — Resolve requirement clarifications, product/API micro-decisions and Design Brief trade-offs without pausing. Pick the best reversible option consistent with repo conventions and log it per §2. Never change frozen obligations to unblock work. After two consecutive identical peripheral blockers or rollbacks check physical limits and drop the workaround for the best viable route or topology within `call_cap`. Keep security, tests and acceptance gates intact. Stop and hand off if no viable route remains, the bounded pivot fails or progress requires a weaker gate or human-only action.

### `Worker Environment` Section

Record once in `AGENTS.md` so Workers and Host-Integrators inherit it: repo-local toolchain paths, required flags, host-only suites (e.g., Playwright/Chromium under macOS Seatbelt), read-only dependency dirs Workers may use but never rebuild (e.g., `node_modules`), and ignored build-output dirs the Host cleans (`obj/`, `bin/`, generated `artifacts/`). Machine-specific absolute paths live in VCS-ignored `local/go-work.json`.

For large repos, document L1 slice-targeted fast checks, L2 cross-module smoke (≤5 min) and opt-in L3 full `/go-work regress`. At cold start record the canonical L2 command and any repo-mandated cheap runtime guards in `AGENTS.md`. When enabled, routine L2 runs every 2–3 landing cycles during Step 4.5a. Risk triggers in [host-local.md](./host-local.md) §2 override that cadence. Run ordinary fast suites once post-merge.

For A-01 prefer every active sibling workspace and its mutable artifacts outside the repo via a validated external `AI_BRIDGE_WORKTREE_ROOT`. Document explicit exclusions in `AGENTS.md` for all Host build, test, lint, packaging, inventory and cleanup commands. Cover `local/` and every actual in-repo sibling path, including default `local/worktrees.*`, native worktrees and any explicit ignored `worktree_root`. Never clean sibling workspaces or artifacts as build outputs. Serialize landing with any unexcluded sibling.

Document canonical sharded verification commands, `max_parallel_shards`, per-shard worker caps and sensitive suites reserved for serial Stage 3 where applicable.

### Review Severity Rubric

Optionally add a `Review Severity Rubric` to `AGENTS.md`. Anchor severity in the approved contract. For each finding Reviewers must cite file/location, supported input/environment, violated invariant/criterion, observable consequence and evidence.

- **P0** — Security defect, data loss, crash or core contract failure on a supported path.
- **P1** — Practically reachable defect, regression, resource or concurrency issue, or missing critical test.
- **P2** — Improvement, unsupported hypothetical or behavior demonstrably permitted by the approved spec or tolerance contract. Never force a real contract or security defect down to P2.

### Multi-Topic / Multi-AI Repositories

Key local files by topic: `local/handoff-<topic>-YYYYMMDD.md`, `local/<topic>-<phase>-hosts.md` (or existing `local/<topic>-<phase>.md`) for Tier-R Hosts, `local/<topic>-criteria.json`, and Mode A branches `ai-bridge/<topic>/<track>` (use a session-qualified `<topic>` when concurrent sessions share a topic). The Regression Matrix stays repo-wide. For Mode B ownership, concurrent file updates and landing locks see [vcs-and-mode-b.md](./vcs-and-mode-b.md) and [host-local.md](./host-local.md) §1. Single-topic repos keep plain names.

### Cold-Start Initializer

1. **Anti-leak gate before any `local/` write**: verify `local/` is VCS-ignored and has zero tracked files (Git: `git check-ignore -q local/ && tracked=$(git ls-files local/) && [ -z "$tracked" ]`; SVN: `svn propget svn:ignore <repo-root>` contains `local` and no versioned entries). Stop and fix if it fails.
2. **One-off audit / evaluation**: create zero ledgers. Keep only explicitly authorized notes in ignored `local/`.
3. **Ongoing multi-round repo**:
   - Unborn Git repo without `HEAD` → create an initial baseline commit via an authorized writer before worktrees.
   - Outside Auto Mode confirm before creating a missing `AGENTS.md` where permitted. Check for existing handoffs, criteria and both matrix placements first. Apply the placement rules above outside verify.
   - Record canonical build/test/race/smoke commands in `AGENTS.md` or the handoff, separating **sandbox-safe subsets** from **full Host commands**, plus `Worker Environment`.
   - POSIX cold start stays unchanged. Only on Windows hosts load [host-windows.md](./host-windows.md), populate `host_profile` in `local/go-work.json` with `python_bin`, `cache_and_temp_root`, `readonly_dep_dirs` and `python_envs`, and add compact `Windows Host Notes` under `AGENTS.md` → `Worker Environment` for shell, junction and cache rules.

### Immutable Phase Criteria (`local/<phase>-criteria.json`)

Required for any milestone spanning **>1 round** (optional for 1-round tasks), agreed with the user at kickoff or derived from their goal in Auto Mode without weakening requirements.

```json
{
  "phase": "<milestone-name>",
  "items": [
    {
      "id": "C1",
      "criterion": "Exact measurable pass condition",
      "status": "pending",
      "evidence": { "ref": "", "env": "", "command": "", "result": "", "verified_at": "" }
    }
  ]
}
```

- **Statuses**: `pending`, `passing`, `blocked`, `waived`.
- **Reversible**: `blocked → pending | passing` when unblocked; **`passing → pending | blocked`** immediately on regression or stale evidence.
- **Evidence-bound `passing`** — Bind exact `ref`, `env` (sandbox/host/device), `command`, `result`, and ISO-8601 UTC `verified_at`. Identify the input, processing chain, effective config, shipped artifact and target where relevant in the existing evidence or linked report. Omit secrets. Older `ref` or superseded deploy = stale (`passing → pending`). Drift in any of those dependencies invalidates affected evidence even at the same ref. Rerun affected checks before restoring `passing`.
- Recheck freshness on every rolling target advance (`M1 → M2`). Disjoint paths cannot keep an older ref's `passing` evidence fresh.
- **Waivers**: record human-approved waivers as `waived` with reason—never `passing`. Never delete or weaken `criterion` text without user approval.
- **Rotation & termination**: when all items are fresh `passing` or `waived`, submit a **Milestone Sign-Off Proposal**. Only after **human sign-off**: archive criteria and any active Tier-R Hosts pointer in the handoff, then either open the next authorized milestone or record `No active milestone — awaiting new goal` and stop without inventing a next phase.

If all criteria are `passing` or `waived` and the user introduces a new goal or ad-hoc task in the same chat before sign-off, offer one line outside Auto Mode. In Auto Mode automatically choose Option (2), keep the old milestone open and start a separate topic for the new work. Never overwrite or discard an unarchived milestone.

> (1) Sign off & archive now, or (2) Keep it open and track the new work under a separate topic.

## 2. Step 5 Structured Closeout

Output applicable blocks in strict order. Always give Block 1. Silently omit inapplicable Blocks 2 and 3. Never print omission notices or internal block labels. Distinguish round handoff from final delivery. Delivery needs Host merge and verification receipts or, for verified Direct-Edit Fast Lane micro-edits, Leader full-surface diff + targeted verification receipts.

When ledgers are active, put the machine audit trail in **the handoff** (`local/master-handoff-YYYYMMDD.md` or the active topic file).

- **Autonomous Decisions** — In Auto Mode keep the full structured log in the active `local/` handoff. For each decision record decision point, chosen option, rejected alternative, rationale and reversibility. Include configuration, ledger creation, budget, assumptions, design, pivots and outages. Preserve the audit trail when pruning stale guidance. Buffer until anti-leak and lock checks pass. Where ledgers are forbidden keep decisions in session and summarize in chat.
- In Auto Mode after Step 2 give a non-blocking 3–5 line kickoff with goal/plan, chosen `call_cap` and `max_landing_cycles`, and key initial decisions. Start Step 3 immediately. Give one non-blocking line per major pivot including 2-Strike route changes and runtime outage fallbacks.
- On a mid-session switch into Auto Mode past Step 2, omit a repeat Step 2 kickoff and emit a single non-blocking switch notice naming the active mode, inherited or updated `call_cap` and `max_landing_cycles`, spent budget and in-flight tracks. Preserve the existing handoff ledger and log the mid-session switch in Autonomous Decisions.
- Save the baseline, commit SHAs, job IDs, `candidate_digest`, reviewed `content_digest`, per-track receipts, verification commands/results, scope and drift, outstanding checks and any Host or direct-edit receipts.
- Reuse the factual handoff for the same objective. Update the existing track with verified scope, base, digests, resume history, test results and open checks. Reconcile against current VCS and receipts. Never treat a handoff as automatic acceptance, approval, GO or human sign-off. Keep reports out of blind scenario design.
- Record `round_metrics` (`calls_used / cap`, `elapsed`, `rework_count`, `review_p0p1_caught`, `split_conflicts`), before/after measurements, review verdicts and coverage, open P0/P1, logged P2 and proven sandbox limits. Keep unverified checks distinct from broken baselines.
- Update criteria with fresh evidence. Increment `rounds_since_regress` once per normal multi-round closeout and follow [regress.md](./regress.md) §2 for selective maintenance and the optional nudge. Lock shared files only when concurrent sessions edit the same repository per [vcs-and-mode-b.md](./vcs-and-mode-b.md) §3.
- If the repo already has a tracked status or backlog doc, sync only affected rows on material Landing changes (only your topic's rows in multi-topic repos), never scaffold by default and never edit any tracked doc during `verify`.
- After 3–4 landing cycles or when context grows heavy, recommend a fresh session before forced compaction. Use Block 3 only under its existing conditions below.
- Increment `rounds_since_retro` once per normal round. Reset to zero and record `last_retro_summary` only after completed [retro.md](./retro.md). A milestone sign-off, timeout, blocker, avoidable friction, major model upgrade or `rounds_since_retro >= 5` permits one short retro suggestion in Block 1. Never launch retro automatically.
- **Handoff subtraction** — Before emitting handoff state, actively prune obsolete workarounds, superseded test patches and recurring friction notes from the handoff so only valid goals, architectural facts and redlines carry forward into future rounds.

### Block 1 — Plain-Language Summary / 面向人类

Write in the user's language with no forced English labels. Make it scannable in **10 seconds**.

1. Explain what finished and the core outcome in **3–5 plain-language bullets**. Say what was actually verified, landed or released.
2. State risks or open issues needing attention, or “None” in the user's language.
3. Tell the user what to do right now in **one clear sentence**. If nothing is needed, say so.

In Auto Mode add a concise Autonomous Decisions summary (typically ≤6 bullets, grouped by theme when needed). Explain key choices, reasons and remaining human-only actions such as `git push`, external operations and milestone sign-off. After local landing and real verification mark evidenced criteria `passing` and present the Milestone Sign-Off Proposal here when all qualify. Never auto-sign off or archive.

Link to the handoff exactly once when active. Never create a ledger or invent a link for a chat-only audit. **Never dump machine audit trails into Block 1**. No 40-character commit SHAs, `job_id` values, `candidate_digest` strings, raw metrics, per-track receipts or wide four-column per-track tables.

When all waves, verification and landing are complete and only human milestone sign-off remains, offer sign-off here in the user's language. Say “You can reply right here in this session to sign off and archive” or “直接在本会话回复确认，即可签收并归档。” Never require a new session for sign-off. Omit both prompts in this case, even at a budget limit. Archive only after explicit human confirmation.

### Block 2 — Privileged Host Landing Prompt / 宿主收尾

Only when unmerged code or worktrees await landing outside this session's privileges, a Host aborted with work outstanding, or human-only operational steps remain. Skip completed steps. Omit for landed and verified work with no remaining operations, and for pure read-only audits.

Above the copyable prompt, give a **one-line note in the user's language** explaining why and where to paste it. For example, “The changes passed review, but this session cannot merge them. Paste the prompt below into a privileged terminal session.”

Inside the prompt, start with a mutex warning to avoid parallel cleanup or reset in the Leader window. Point to named handoff sections for the checklist. Apply [host-local.md](./host-local.md) §§3–4, including the ban on manual bridge digest reconstruction and empty `HOME` workarounds. Require the 16-field receipt. Keep chat short. Include the following in the handoff.

- Open every Host landing checklist with the mandatory <3s Step 0 Fail-Fast Environment Pre-Check per [host-local.md](./host-local.md) §§1–2. Run it under lock before candidate merges or heavy verification. Abort on failure with the environment blocker receipt in HL §1.5.
- Applicable [host-local.md](./host-local.md) §1 rules verbatim, including merged bridge cleanup. For Tier-R only add [host-remote.md](./host-remote.md) safeguards.
- Workspace paths, branches, disjoint directories, reviewed digests, re-approval per [host-local.md](./host-local.md) §3, ignored outputs and target-branch drift commits.
- Separate pre-merge checks per track from mandatory post-merge joint verification. Specify native commands including former `[sandbox-boundary]` suites, applicable [host-local.md](./host-local.md) §2 gates, manifest updates and review of all integration edits.
- Git commit per branch and merge, or SVN update, serialized add/remove, status, changelist diff, any clone patches and commit. Apply [vcs-and-mode-b.md](./vcs-and-mode-b.md) ownership checks. Include authorized deploy/device steps, safety redlines and applicable ledger and tracked doc updates with actual receipts.

### Block 3 — Next Leader Handoff Prompt / 下一任总控接力

At either Auto Mode budget limit (`call_cap` or `max_landing_cycles`), stop new dispatches and settle outstanding jobs. Never self-top-up. Apply the omissions below to all commands. Give Block 1 + Block 3 only with an active handoff ledger when incomplete work, unmerged tracks or an unfinished Active Milestone remains. Never carry Auto Mode activation into the next session.

**Silently omit Block 3** if any of these conditions holds, even if a handoff would otherwise qualify.

- No handoff ledger is active. For a ledger-free one-off read-only audit give Block 1 only.
- Work completed cleanly on the final call with nothing left to continue. Give Block 1 only.
- The Active Milestone is `No active milestone — awaiting new goal` and no work remains.
- A single-round task or `/go-work retro` completed cleanly.
- Only human milestone sign-off remains. Invite the user to reply right here in this session to sign off and archive.
- The repo is just waiting for an external event, such as an upstream release.

In these cases, save state to the handoff if active. End Block 1 with a concise plain-language completion note. If waiting, name the event or invite sign-off here.

Otherwise, **emit Block 3 only when** (a) work remains at either Auto Mode limit, (b) an incomplete Active Milestone needs a fresh session (`call_cap`, approaching context compaction, hard blocker or user stop) or (c) unmerged or active in-flight tracks remain for the next Leader to continue.

Use only a **5–10 line delta-context pointer**. Line 1 (`/go-work`) loads `SKILL.md` automatically, so leave standard workflow instructions out. Fill in the values, use the actual handoff path (`local/handoff-<topic>-YYYYMMDD.md` for an active topic) and omit the tracks line if none remain. Give just one top priority for the next round.

Place a one-line note in the user's language immediately above the copyable box. Use plain language a new user can follow, as in this example.

The task isn't finished yet. Open a fresh session and paste the prompt below to continue.

```text
/go-work
Repo <path> | Target branch <branch> | Current baseline SHA <sha>
Handoff → local/master-handoff-YYYYMMDD.md
Unmerged or active tracks → <tracks>
Next round's top priority → <one action>
rounds_since_retro=<count> | last_retro_summary=<summary>
Follow SKILL.md Step 5 closeout rules.
```
