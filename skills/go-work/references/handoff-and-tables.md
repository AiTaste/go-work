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

Key local files by topic: `local/handoff-<topic>-YYYYMMDD.md`, `local/<topic>-<phase>.md`, `local/<topic>-criteria.json`, and Mode A branches `ai-bridge/<topic>/<track>` (use a session-qualified `<topic>` when concurrent sessions share a topic). In shared Tables 2–3, edit only your topic's rows and preserve other topics' rows byte-for-byte. Mode B workspace ownership and shared-file/landing locks: [vcs-and-mode-b.md](./vcs-and-mode-b.md) and [host-integrator.md](./host-integrator.md) §1.2. Single-topic repos keep plain names.

### Cold-Start Initializer

1. **Anti-leak gate before any `local/` write**: verify `local/` is VCS-ignored and has zero tracked files (Git: `git check-ignore -q local/ && [ -z "$(git ls-files local/)" ]`; SVN: `svn propget svn:ignore <repo-root>` contains `local` and no versioned entries). Stop and fix if it fails.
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

## 2. Step 5 Structured Closeout (Conditional 3-Block Skeleton)

Output applicable blocks in strict order. Distinguish **round handoff complete** from **final delivery complete** (requires Host merge & verification receipts—or, for verified Direct-Edit Fast Lane micro-edits, Leader full-surface diff + targeted verification receipts):

- **Block 1** — always required.
- **Block 2** — emit **only** when unmerged code/worktrees remain outside this session's write/release privileges (e.g., `host_integrator: "manual"` or aborted Host-Integrator) or human-only steps (credentials, physical devices, deploy) remain. Omit when already landed & verified (user-approved direct execution or Step 4.5) or on pure read-only audits.
- **Block 3** — emit **only** when multi-round milestone or follow-up work remains. Omit when the goal is complete and end with: *"Task complete — no next Leader handoff required."*

Keep Blocks 2–3 compact in chat: point to named sections in Table 4 (`local/master-handoff-YYYYMMDD.md`, or the active per-topic file) for full checklists, hashes, and exact command lists; retain required first lines, immediate human actions, and Block 3's verbatim perpetual closeout rule.

### Block 1 — 【Plain-Language Summary / 简明汇报】

Open with exactly **3 lines — Human Action Header**:
```text
Finished & verified: <outcome and evidence>
Human action now: <decision/action or None>
Next step: <next action>
```

- Baseline & `round_metrics` (`calls_used / cap`, `elapsed`, `rework_count`, `review_p0p1_caught`, `split_conflicts`).
- Per-track summary: root cause/change, before → after numbers, scope check (`scope_ok` / `out_of_scope_files`), review verdict (Leader primary + `Full` vs `Scoped/Partial` independent review if run, bound `candidate_digest`, acceptance completeness, P0/P1 status, logged P2), and explicit unverified boundaries (verified `[sandbox-boundary]` limits tagged clearly, never as broken baselines).
- Delivery state note (round handoff vs single-round complete vs landed with receipts).
- Host-Integrator or direct landing receipts if landed this session.
- Optional 1-line `/go-work retro` nudge when triggered (milestone sign-off, timeout/blocker/avoidable friction, `rounds_since_retro >= 5`, or major model upgrade; increment `rounds_since_retro` by +1 once per normal round closeout, and reset to `0` + record `last_retro_summary` only after completed [retro.md](./retro.md)).

### Block 2 — 【Privileged Host Landing Prompt / 宿主收尾 Prompt】
*(Omit steps already executed directly with user approval.)*

1. **First line (mutex warning)**: *"While running Host Landing (Block 2), do not execute parallel cleanup or reset commands in the original Leader window."*
2. **Landing discipline**: store applicable VCS items of [host-integrator.md](./host-integrator.md) §1 verbatim in Table 4; point there in chat and require the HI §4 receipt.
3. **Track checklist**: workspace paths, branches, disjoint dirs, verified `candidate_digest` + Step 4 `content_digest` when present (re-approval: HI §3), unexpected `ignored_new_count`/`ignored_new_entries` (HI §1.4), and target-branch **base-drift commits** (`git -C <repo_root> log --oneline <base_sha>..<target_ref>` / `svn log`).
4. **Verification**: exact per-track native commands (covering former `[sandbox-boundary]` suites) + **mandatory post-merge joint verification** (shared manifest updates, cross-module build/tests, and explicit review/verification of any integration edits beyond reviewed candidates).
5. **Landing & cleanup**: Git (commit per branch, merge, non-force `push`, merged cleanup per the rules below) or SVN (`svn update`, serialize `svn add/rm`, verify `svn status`/`svn diff --cl <track>`, apply patches from clones if used, `svn commit`, clean extra clones/snapshots). Unmerged/discarded worktrees use Mode A `worktree_cleanup` or Mode B ownership-checked discard ([vcs-and-mode-b.md](./vcs-and-mode-b.md)).
   For merged Mode A bridge worktrees, especially after `resume_worktree` creates `refs/ai-bridge-snap/*`, Hosts use `worktree_cleanup(repo_path, worktree_path, branch_name, merged_only=True)`: it enforces a clean tree, merged ancestry, and ownership, removes only manifest-owned `snapshot_refs`, then runs non-force `git worktree remove` + `git branch -d`. Never blindly delete the whole `refs/ai-bridge-snap/` namespace. Fall back to `git worktree remove <path> && git branch -d <branch>` only for non-bridge/Mode B worktrees or worktrees with no snapshot refs.
6. **Deploy/device checklist**, project safety redlines, and refresh of tracked Tables 2–3 (`docs/CURRENT-STATUS.md`, `docs/TODO.md`) with actual receipts.

### Block 3 — 【Next Leader Handoff Prompt / 下一任总控接力 Prompt】

1. First line: `/go-work`, followed by instruction to follow `go-work` (load config, auto-select Mode A/B, discover VCS root & target branch dynamically).
2. Next-round priorities and a Table 4 section pointer for updated baseline, VCS root/target branch, exact 5-table read list (incl. Table 5 & `criteria.json`), and VCS baseline command.
3. Pending Host-landing tracks in Table 4 (so next Leader verifies receipts before dispatching overlapping/dependent work).
4. Requirements: confirm unclear mission, vertical-slice decompose, ask once for cumulative session `call_cap` before dispatching (no per-wave reset; stop early → Step 4; escalate unresolved blockers), carry `rounds_since_retro` & `last_retro_summary`, and apply full-surface + risk-triggered second review (P0/P1 gate, log P2, default max 1 rework).
5. **Handoff subtraction (no workaround inheritance)**: before emitting Block 3, actively prune obsolete, superseded, or friction-prone temporary workarounds and ad-hoc test mechanics; carry forward only still-valid goals, architectural facts, and safety boundaries so last round's patches never harden into permanent requirements.
6. **Carry this conditional closeout rule forward verbatim**:
   > Before ending this session, refresh Table 4 (if active) and output the applicable closeout blocks in strict order: always output **(1) Plain-Language Summary**; emit **(2) Privileged Host Landing Prompt** only when unmerged code/worktrees await landing outside this session's privileges (or a Host-Integrator aborted) or human-only steps remain (omit if already landed & verified directly with user approval or via Step 4.5 Host-Integrator, or on pure read-only audits); emit **(3) Next Leader Handoff Prompt** whenever multi-round or follow-up work remains—carrying this exact conditional closeout rule forward verbatim into Block 3 for perpetual handoff—or omit Block 3 and state *"Task complete — no next Leader handoff required."* when the goal is complete.
