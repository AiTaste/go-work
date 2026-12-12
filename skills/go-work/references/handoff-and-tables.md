# Five-Table Handoff, Criteria & Step 5 Closeout

Read this reference on cold start, milestone kickoff/rotation, multi-topic setup, or before writing Step 5 closeout blocks.

## 1. Five-Table Handoff Architecture

| # | Visibility | Lifecycle | Path | Purpose |
|---|---|---|---|---|
| 1 | VCS-tracked | Fixed | `AGENTS.md` | Rules, safety redlines (secrets, live hosts), canonical build/test commands, `Worker Environment` section |
| 2 | VCS-tracked | Fixed | `docs/CURRENT-STATUS.md` (top table) | **Single source of truth**: baseline commit/revision, live versions/PIDs, acceptance boundaries |
| 3 | VCS-tracked | Fixed | `docs/TODO.md` | Backlog, known defects, release queue, closed items |
| 4 | VCS-ignored | Fixed (checkpoint on dispatch + refresh at closeout) | `local/master-handoff-YYYYMMDD.md` *(multi-topic: `local/handoff-<topic>-YYYYMMDD.md`)* | Strategic progress, wave checkpoints (`job_id`/`branch`/`base_sha`/`allowed_paths`/deps), `round_metrics`, ready tracks + `candidate_digest`/`content_digest`, review verdicts, active Table 5 pointer, `rounds_since_retro`, `last_retro_summary`, next priorities |
| 5 | VCS-ignored | Phase-specific (rotate on milestone close) | `local/<phase-table>.md` *(e.g. `local/load-nodes.md`)* | Active milestone topology, non-secret connection commands, node redlines, and user-approved **test-host allowlist** (eligible for Bounded Leader probes & AFK reversible resets; never self-granted) |

### `Worker Environment` Section (Table 1)

Record once in `AGENTS.md` so Workers and Host-Integrators inherit it: repo-local toolchain paths, required flags, host-only suites (e.g., Playwright/Chromium under macOS Seatbelt), read-only dependency dirs Workers may use but never rebuild (e.g., `node_modules`), and ignored build-output dirs the Host cleans (`obj/`, `bin/`, generated `artifacts/`). Machine-specific absolute paths live in VCS-ignored `local/go-work.json`.

### Multi-Topic / Multi-AI Repositories

Key local files by topic: `local/handoff-<topic>-YYYYMMDD.md`, `local/<topic>-<phase>.md`, `local/<topic>-criteria.json`, and Mode A branches `ai-bridge/<topic>/<track>` (use a session-qualified `<topic>` when concurrent sessions share a topic). In shared Tables 2–3, edit only your topic's rows and preserve other topics' rows byte-for-byte. Mode B workspace ownership and shared-file/landing locks: [vcs-and-mode-b.md](./vcs-and-mode-b.md) and [host-local.md](./host-local.md) §1. Single-topic repos keep plain names.

### Cold-Start Initializer

1. **Anti-leak gate before any `local/` write**: verify `local/` is VCS-ignored and has zero tracked files (Git: `git check-ignore -q local/ && tracked=$(git ls-files local/) && [ -z "$tracked" ]`; SVN: `svn propget svn:ignore <repo-root>` contains `local` and no versioned entries). Stop and fix if it fails.
2. **One-off audit / evaluation**: keep notes strictly under `local/`; never scaffold Tables 1–3 into repository history.
3. **Ongoing multi-round repo**:
   - Unborn Git repo without `HEAD` → create an initial baseline commit via an authorized writer before worktrees.
   - Reuse existing equivalent docs (record mapping in Table 4), or confirm with the user before scaffolding minimal Tables 1–3.
   - Record canonical build/test/race/smoke commands in Table 1 or 4, separating **sandbox-safe subsets** from **full Host commands**, plus `Worker Environment`.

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
- **Evidence-bound `passing`**: bind exact `ref`, `env` (sandbox/host/device), `command`, `result`, and ISO-8601 UTC `verified_at`. Older `ref` or superseded deploy = stale (`passing → pending`).
- **Waivers**: record human-approved waivers as `waived` with reason—never `passing`. Never delete or weaken `criterion` text without user approval.
- **Rotation & termination**: when all items are fresh `passing` or `waived`, submit a **Milestone Sign-Off Proposal**. Only after **human sign-off**: mark the old Table 5 & criteria archived in Table 4, then either open the next authorized Table 5 or record `No active milestone — awaiting new goal` and stop without inventing a next phase.

## 2. Step 5 Structured Closeout

Output applicable blocks in strict order. Always give Block 1. Silently omit inapplicable Blocks 2 and 3. Never print omission notices or internal block labels. Distinguish round handoff from final delivery. Delivery needs Host merge and verification receipts or, for verified Direct-Edit Fast Lane micro-edits, Leader full-surface diff + targeted verification receipts.

Before writing chat, put the machine audit trail in **Table 4** (`local/master-handoff-YYYYMMDD.md` or the active topic file).

- Save the baseline, commit SHAs, job IDs, `candidate_digest`, reviewed `content_digest`, per-track receipts, verification commands/results, scope and drift, outstanding checks and any Host or direct-edit receipts.
- Record `round_metrics` (`calls_used / cap`, `elapsed`, `rework_count`, `review_p0p1_caught`, `split_conflicts`), before/after measurements, review verdicts and coverage, open P0/P1, logged P2 and proven sandbox limits. Keep unverified checks distinct from broken baselines.
- Increment `rounds_since_retro` once per normal round. Reset to zero and record `last_retro_summary` only after completed [retro.md](./retro.md). A milestone sign-off, timeout, blocker, avoidable friction, major model upgrade or `rounds_since_retro >= 5` permits one short retro suggestion in Block 1.
- **Handoff subtraction** — Before emitting handoff state, actively prune obsolete workarounds, superseded test patches and recurring friction notes from Table 4 so only valid goals, architectural facts and redlines carry forward into future rounds.

### Block 1 — Plain-Language Summary / 面向人类

Write in the user's language with no forced English labels. Make it scannable in **10 seconds**.

1. Explain what finished and the core outcome in **3–5 plain-language bullets**. Say what was actually verified, landed or released.
2. State risks or open issues needing attention, or “None” in the user's language.
3. Tell the user what to do right now in **one clear sentence**. If nothing is needed, say so.

Link to Table 4 exactly once when active. Never create a table or invent a link for a chat-only audit. **Never dump machine audit trails into Block 1**. No 40-character commit SHAs, `job_id` values, `candidate_digest` strings, raw metrics, per-track receipts or wide four-column per-track tables.

When all waves, verification and landing are complete and only human milestone sign-off remains, offer sign-off here in the user's language. Say “You can reply right here in this session to sign off and archive” or “直接在本会话回复确认，即可签收并归档。” Never require a new session for sign-off. Omit both prompts in this case. Archive only after explicit human confirmation.

### Block 2 — Privileged Host Landing Prompt / 宿主收尾

Only when unmerged code or worktrees await landing outside this session's privileges, a Host aborted with work outstanding, or human-only operational steps remain. Skip completed steps. Omit for landed and verified work with no remaining operations, and for pure read-only audits.

Above the copyable prompt, give a **one-line note in the user's language** explaining why and where to paste it. For example, “The changes passed review, but this session cannot merge them. Paste the prompt below into a privileged terminal session.”

Inside the prompt, start with a mutex warning to avoid parallel cleanup or reset in the Leader window. Point to named Table 4 sections for the checklist and require the [host-local.md](./host-local.md) §4 receipt. Keep chat short. Include the following in Table 4.

- Applicable [host-local.md](./host-local.md) §1 rules verbatim, including merged bridge cleanup. For Tier-R only add [host-remote.md](./host-remote.md) safeguards.
- Workspace paths, branches, disjoint directories, reviewed digests, re-approval per [host-local.md](./host-local.md) §3, ignored outputs and target-branch drift commits.
- Exact native checks per track including former `[sandbox-boundary]` suites, mandatory post-merge joint verification, manifest updates and review of all integration edits.
- Git commit per branch and merge, or SVN update, serialized add/remove, status, changelist diff, any clone patches and commit. Apply [vcs-and-mode-b.md](./vcs-and-mode-b.md) ownership checks. Include authorized deploy/device steps, safety redlines and tracked Tables 2–3 updates with actual receipts.

### Block 3 — Next Leader Handoff Prompt / 下一任总控接力

**Silently omit Block 3** if any of these conditions holds, even if a handoff would otherwise qualify.

- The Active Milestone is `No active milestone — awaiting new goal`.
- A single-round task or `/go-work retro` completed cleanly.
- Only human milestone sign-off remains. Invite the user to reply right here in this session to sign off and archive.
- The repo is just waiting for an external event, such as an upstream release.

In these cases, save state to Table 4 and end Block 1 with a concise plain-language completion note. For example, “Task complete. I saved the current state in Table 4.” If waiting, name the event or invite sign-off here.

Otherwise, **emit Block 3 only when** (a) an incomplete Active Milestone requires handoff to a fresh session due to `call_cap`, approaching context compaction, a hard blocker or a user stop, or (b) unmerged or active in-flight tracks remain for the next Leader to continue.

Use only a **5–10 line delta-context pointer**. Line 1 (`/go-work`) loads `SKILL.md` automatically, so leave standard workflow instructions out. Fill in the values, use the actual Table 4 path (`local/handoff-<topic>-YYYYMMDD.md` for an active topic) and omit the tracks line if none remain. Give just one top priority for the next round.

Place a one-line note in the user's language immediately above the copyable box. Use plain language a new user can follow, as in this example.

The task isn't finished yet. Open a fresh session and paste the prompt below to continue.

```text
/go-work
Repo <path> | Target branch <branch> | Current baseline SHA <sha>
Table 4 → local/master-handoff-YYYYMMDD.md
Unmerged or active tracks → <tracks>
Next round's top priority → <one action>
rounds_since_retro=<count> | last_retro_summary=<summary>
Follow SKILL.md Step 5 closeout rules.
```
