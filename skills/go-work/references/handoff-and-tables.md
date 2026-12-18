# Handoff, Milestone Criteria & Step 5 Closeout

## 1. 4 Core Ledgers + Optional Tier-R Hosts

### Core ledgers for every multi-round repo

1. **`AGENTS.md`** is fixed and VCS-tracked. Keep durable repo rules, canonical build/test commands, safety redlines and `Worker Environment` here.
2. **Cross-session handoff** is VCS-ignored. Use `local/master-handoff-YYYYMMDD.md` for a single topic or `local/handoff-<topic>-YYYYMMDD.md` per topic. Keep the baseline and audit trail here. Checkpoint each dispatch with `job_id`, branch, workspace, `base_sha`, `allowed_paths` and dependencies. Append the summary, review verdicts, `candidate_digest` and `content_digest` on settlement.
   - Record `round_metrics`, `rounds_since_retro`, `last_retro_summary`, `last_regress_ref` and `rounds_since_regress` along with the active matrix path, any Tier-R Hosts path, the current milestone and next priorities.
3. **`local/<phase>-criteria.json`** is VCS-ignored and required for multi-round milestones. Agree on immutable acceptance criteria at kickoff, bind evidence to each result and require human final sign-off.
4. **Regression Matrix** is active by default for multi-round repos. One-off read-only audits and the Direct-Edit Fast Lane create zero ledgers.

### Regression Matrix placement

Keep exactly one active file per repo. Never use both placements or split by topic, phase or session. Record the active matrix path in the handoff.

- Reuse `docs/REGRESSION-MATRIX.md` in place if present. Never create a local copy. If both already exist, only the tracked file is active. Leave the local file untouched and flag the duplicate in the handoff.
- Otherwise reuse `local/regression-matrix.md` in place if present. Before any local write, pass the cold-start anti-leak gate below.
- If neither exists, recommend tracked `docs/REGRESSION-MATRIX.md` for owned long-lived repos and ask for confirmation before creating it, just as for a missing `AGENTS.md`. Default to VCS-ignored `local/regression-matrix.md` for external PRs, to avoid Git history changes or while confirmation is absent.
- For concurrent initialization when neither placement is known to exist, acquire `<canonical-file-slug>.lock` for both paths in order, first `docs/REGRESSION-MATRIX.md`, then `local/regression-matrix.md`. Recheck both paths under both locks before creating either file. Reuse any existing matrix and never create a second file. If both paths are still absent, create only the chosen matrix while holding both locks. Release in reverse order.
- For routine edits by concurrent sessions, lock the active path with `<canonical-file-slug>.lock` per [vcs-and-mode-b.md](./vcs-and-mode-b.md) §3. Re-read under lock, update only relevant rows and preserve other rows byte-for-byte. Follow [regress.md](./regress.md) for minimal coverage, maintenance and verification.

### Optional Tier-R Hosts

Enable only for Tier-R remote, multi-host, load or physical-device projects. Reuse legacy `local/<phase>.md` in place or use `local/<phase>-hosts.md`. Keep topology, non-secret connection commands, node redlines and the user-approved test-host allowlist VCS-ignored. Permissions are never self-granted. Never infer authorization from connection commands.

Saved allowances cover only authorized native operations, bounded Leader probes and AFK reversible resets on listed hosts. They never authorize `mcp-full` `authorized_actions`, which require explicit user authorization this turn. See [host-remote.md](./host-remote.md).

### Conditional Design Brief & Durable Decisions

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

### `Worker Environment` Section

Record once in `AGENTS.md` so Workers and Host-Integrators inherit it: repo-local toolchain paths, required flags, host-only suites (e.g., Playwright/Chromium under macOS Seatbelt), read-only dependency dirs Workers may use but never rebuild (e.g., `node_modules`), and ignored build-output dirs the Host cleans (`obj/`, `bin/`, generated `artifacts/`). Machine-specific absolute paths live in VCS-ignored `local/go-work.json`.

For large repos, document L1 slice-targeted fast checks, L2 cross-module smoke (≤5 min) and opt-in L3 full `/go-work regress`. At cold start record the canonical L2 command and any repo-mandated cheap runtime guards in `AGENTS.md`. When enabled, routine L2 runs every 2–3 landing cycles during Step 4.5a. Risk triggers in [host-local.md](./host-local.md) §2 override that cadence. Run ordinary fast suites once post-merge.

### Multi-Topic / Multi-AI Repositories

Key local files by topic: `local/handoff-<topic>-YYYYMMDD.md`, `local/<topic>-<phase>-hosts.md` (or existing `local/<topic>-<phase>.md`) for Tier-R Hosts, `local/<topic>-criteria.json`, and Mode A branches `ai-bridge/<topic>/<track>` (use a session-qualified `<topic>` when concurrent sessions share a topic). The Regression Matrix stays repo-wide. For Mode B ownership, concurrent file updates and landing locks see [vcs-and-mode-b.md](./vcs-and-mode-b.md) and [host-local.md](./host-local.md) §1. Single-topic repos keep plain names.

### Cold-Start Initializer

1. **Anti-leak gate before any `local/` write**: verify `local/` is VCS-ignored and has zero tracked files (Git: `git check-ignore -q local/ && tracked=$(git ls-files local/) && [ -z "$tracked" ]`; SVN: `svn propget svn:ignore <repo-root>` contains `local` and no versioned entries). Stop and fix if it fails.
2. **One-off audit / evaluation**: create zero ledgers. Keep only explicitly authorized notes in ignored `local/`.
3. **Ongoing multi-round repo**:
   - Unborn Git repo without `HEAD` → create an initial baseline commit via an authorized writer before worktrees.
   - Confirm before creating a missing `AGENTS.md`. Check for existing handoffs, criteria and both matrix placements first. Apply the placement rules above outside verify.
   - Record canonical build/test/race/smoke commands in `AGENTS.md` or the handoff, separating **sandbox-safe subsets** from **full Host commands**, plus `Worker Environment`.

### Immutable Phase Criteria (`local/<phase>-criteria.json`)

Required for any milestone spanning **>1 round** (optional for 1-round tasks), agreed with the user at kickoff:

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
- **Waivers**: record human-approved waivers as `waived` with reason—never `passing`. Never delete or weaken `criterion` text without user approval.
- **Rotation & termination**: when all items are fresh `passing` or `waived`, submit a **Milestone Sign-Off Proposal**. Only after **human sign-off**: archive criteria and any active Tier-R Hosts pointer in the handoff, then either open the next authorized milestone or record `No active milestone — awaiting new goal` and stop without inventing a next phase.

If all criteria are `passing` or `waived` and the user introduces a new goal or ad-hoc task in the same chat before sign-off, offer one line. Never overwrite or discard an unarchived milestone.

> (1) Sign off & archive now, or (2) Keep it open and track the new work under a separate topic.

## 2. Step 5 Structured Closeout

Output applicable blocks in strict order. Always give Block 1. Silently omit inapplicable Blocks 2 and 3. Never print omission notices or internal block labels. Distinguish round handoff from final delivery. Delivery needs Host merge and verification receipts or, for verified Direct-Edit Fast Lane micro-edits, Leader full-surface diff + targeted verification receipts.

When ledgers are active, put the machine audit trail in **the handoff** (`local/master-handoff-YYYYMMDD.md` or the active topic file).

- Save the baseline, commit SHAs, job IDs, `candidate_digest`, reviewed `content_digest`, per-track receipts, verification commands/results, scope and drift, outstanding checks and any Host or direct-edit receipts.
- Reuse the factual handoff for the same objective. Update the existing track with verified scope, base, digests, resume history, test results and open checks. Reconcile against current VCS and receipts. Never treat a handoff as automatic acceptance, approval, GO or human sign-off. Keep reports out of blind scenario design.
- Record `round_metrics` (`calls_used / cap`, `elapsed`, `rework_count`, `review_p0p1_caught`, `split_conflicts`), before/after measurements, review verdicts and coverage, open P0/P1, logged P2 and proven sandbox limits. Keep unverified checks distinct from broken baselines.
- Update criteria with fresh evidence. Increment `rounds_since_regress` once per normal multi-round closeout and follow [regress.md](./regress.md) §2 for selective maintenance and the optional nudge. Lock shared files only when concurrent sessions edit the same repository per [vcs-and-mode-b.md](./vcs-and-mode-b.md) §3.
- If the repo already has a tracked status or backlog doc, sync only affected rows on material Landing changes (only your topic's rows in multi-topic repos), never scaffold by default and never edit any tracked doc during `verify`.
- After 3–4 landing cycles or when context grows heavy, recommend a fresh session before forced compaction. Use Block 3 only under its existing conditions below.
- Increment `rounds_since_retro` once per normal round. Reset to zero and record `last_retro_summary` only after completed [retro.md](./retro.md). A milestone sign-off, timeout, blocker, avoidable friction, major model upgrade or `rounds_since_retro >= 5` permits one short retro suggestion in Block 1.
- **Handoff subtraction** — Before emitting handoff state, actively prune obsolete workarounds, superseded test patches and recurring friction notes from the handoff so only valid goals, architectural facts and redlines carry forward into future rounds.

### Block 1 — Plain-Language Summary / 面向人类

Write in the user's language with no forced English labels. Make it scannable in **10 seconds**.

1. Explain what finished and the core outcome in **3–5 plain-language bullets**. Say what was actually verified, landed or released.
2. State risks or open issues needing attention, or “None” in the user's language.
3. Tell the user what to do right now in **one clear sentence**. If nothing is needed, say so.

Link to the handoff exactly once when active. Never create a ledger or invent a link for a chat-only audit. **Never dump machine audit trails into Block 1**. No 40-character commit SHAs, `job_id` values, `candidate_digest` strings, raw metrics, per-track receipts or wide four-column per-track tables.

When all waves, verification and landing are complete and only human milestone sign-off remains, offer sign-off here in the user's language. Say “You can reply right here in this session to sign off and archive” or “直接在本会话回复确认，即可签收并归档。” Never require a new session for sign-off. Omit both prompts in this case. Archive only after explicit human confirmation.

### Block 2 — Privileged Host Landing Prompt / 宿主收尾

Only when unmerged code or worktrees await landing outside this session's privileges, a Host aborted with work outstanding, or human-only operational steps remain. Skip completed steps. Omit for landed and verified work with no remaining operations, and for pure read-only audits.

Above the copyable prompt, give a **one-line note in the user's language** explaining why and where to paste it. For example, “The changes passed review, but this session cannot merge them. Paste the prompt below into a privileged terminal session.”

Inside the prompt, start with a mutex warning to avoid parallel cleanup or reset in the Leader window. Point to named handoff sections for the checklist. Apply [host-local.md](./host-local.md) §§3–4, including the ban on manual bridge digest reconstruction and empty `HOME` workarounds. Require the 16-field receipt. Keep chat short. Include the following in the handoff.

- Applicable [host-local.md](./host-local.md) §1 rules verbatim, including merged bridge cleanup. For Tier-R only add [host-remote.md](./host-remote.md) safeguards.
- Workspace paths, branches, disjoint directories, reviewed digests, re-approval per [host-local.md](./host-local.md) §3, ignored outputs and target-branch drift commits.
- Separate pre-merge checks per track from mandatory post-merge joint verification. Specify native commands including former `[sandbox-boundary]` suites, applicable [host-local.md](./host-local.md) §2 gates, manifest updates and review of all integration edits.
- Git commit per branch and merge, or SVN update, serialized add/remove, status, changelist diff, any clone patches and commit. Apply [vcs-and-mode-b.md](./vcs-and-mode-b.md) ownership checks. Include authorized deploy/device steps, safety redlines and applicable ledger and tracked doc updates with actual receipts.

### Block 3 — Next Leader Handoff Prompt / 下一任总控接力

**Silently omit Block 3** if any of these conditions holds, even if a handoff would otherwise qualify.

- The Active Milestone is `No active milestone — awaiting new goal`.
- A single-round task or `/go-work retro` completed cleanly.
- Only human milestone sign-off remains. Invite the user to reply right here in this session to sign off and archive.
- The repo is just waiting for an external event, such as an upstream release.

In these cases, save state to the handoff and end Block 1 with a concise plain-language completion note. For example, “Task complete. I saved the current state in the handoff.” If waiting, name the event or invite sign-off here.

Otherwise, **emit Block 3 only when** (a) an incomplete Active Milestone requires handoff to a fresh session due to `call_cap`, approaching context compaction, a hard blocker or a user stop, or (b) unmerged or active in-flight tracks remain for the next Leader to continue.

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
