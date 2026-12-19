# Native Retro Playbook (`/go-work retro`)

Read this reference when entering Retro Mode via `/go-work retro`, an explicit retrospective request, or user acceptance of Block 1's nudge.

## 1. Principles

- **Diagnose first, write only on selection**: start read-only with ranked proposals. Outside Auto Mode edit nothing until the user explicitly selects items.
- **Scope** — Improve the engineering environment, deterministic checks and navigation across the 4 Core Ledgers + Optional Tier-R Hosts only. Never bundle unreviewed business feature edits—split business fixes into normal tracks.
- **Deterministic Checks > Prose Rules**: prefer pre-check scripts, linters/hooks, or test assertions that catch demonstrated failures. Add or prune concise rules only where checks are unsuitable; keep `AGENTS.md` lean.

## 2. Primary Evidence Only

Cite concrete receipts, paths, or bounded log excerpts available for this repo/session; report missing evidence as a gap rather than speculating:
- Handoff `round_metrics` (`calls_used`, `rework_count`, `review_p0p1_caught`, `split_conflicts`), `rounds_since_retro`, and prior `last_retro_summary`.
- Landing receipts, repo-wide Regression Matrix results from the handoff and `local/<phase>-criteria.json` regression/block history (including `ref`, `env`, `verified_at` freshness).
- Session logs & `artifacts/<batch>/result.json`: correlate `landing_status` (`blocked`) with `block_cause` (`candidate`/`harness`/`env`) and `acceptance_verdict` (`landed` + `fail` is an acceptance miss, not a pre-merge block). Separate proven `[sandbox-boundary]` limits from `[pre-existing]` flakes and `[unclassified]` failures.
- Mode A bridge summaries: 0-edit hesitations, timeouts, rework, independent-review P0/P1s, `candidate_inspect`/`content_digest` drift vs content changes, and `ignored_new_entries` clean-tree findings. Read summaries first; expand only targeted excerpts.

## 3. Six Three-Layer Audit Dimensions

| Dimension | Look for | Minimal response |
|---|---|---|
| **1. Layer-3 Harness & Fast-Fail** | Missing `<5s` same-protocol/E2E smoke probes, harness bugs eating retries, transient host-state predicates, unisolated flakes, `uncommitted → committed` digest drift | Harden Tier-R scripts per [host-remote.md](./host-remote.md) §1 and probe-before-gate checks. Isolate flakes and use reviewed `content_digest` equality per [host-local.md](./host-local.md) §3. |
| **2. Layer-2 Sandbox & Contracts** | Repeated `GOCACHE`/`TMPDIR` denials, blocked loopback, downstream contract breaks | Document proven workarounds and contract test paths in `AGENTS.md` `Worker Environment` / brief template; keep machine paths private and never weaken sandboxes. |
| **3. Slicing & Review Signal** | `split_conflicts`, shared registry contention, recurring P0/P1 classes | Tighten vertical-slice boundaries or review focus; serialize shared registry integration. |
| **4. Call & Token Economy** | Separate calls for compatible same-goal fixes, 0-edit hesitations, redundant reviews, oversized `*_read(kind="ask")`, noisy polling and duplicate ledger entries | Batch known fixes per [vcs-and-mode-b.md](./vcs-and-mode-b.md) §2. Use `candidate_inspect` for drift checks. Use `ai-bridge-wait`, reconcile and link existing receipts. Retain required independent review. |
| **5. Ledger Routing & `AGENTS.md` Diet** | Durable rules mixed with phase topology, secrets, stale prose, or next-round notes | Route durable commands/redlines/`Worker Environment` → `AGENTS.md` (prune stale prose into short pointers); phase topology/allowlist → Tier-R Hosts only; next-round notes → the handoff; never put secrets in tracked docs. |
| **6. Upstream Tool/Bridge Gaps** | Friction in `go-work` or `ai-bridge-mcp` itself | Record an upstream backlog note with evidence and minimal repro; do not hack around it in business repo rules or file upstream automatically. |

## 4. Four-Step Closeout Loop

1. **Rank proposals**: shortlist **3–7 items max** (fewer if evidence supports fewer; never pad). Format: `[Severity] concrete evidence → proposed action [script/check vs rule edit/prune] → target file & minimal diff preview`, plus deterministic verification command and privilege boundary. Diagnosis makes zero edits.
2. **Selection** — In `/go-work retro auto` diagnose from primary evidence and automatically select and apply all recommended safe in-repo deterministic checks, ledger and rule improvements without prompting. Require anti-leak checks, locks, review and eligible fast landing per step 3. Use normal landing for other tracked changes. Never bundle unreviewed business edits or perform external actions. Report applied changes and deferred items in Block 1. Reset `rounds_since_retro` only after verified apply, never on partial or blocked application.

   **Outside Auto Mode** prompt via interactive Selector UI (or plain text if unavailable) with **Apply all recommended** / **Pick by number** / **Record only (no edits)**. Selection authorizes only the shown scope; **Record only** outputs chat findings without file edits or counter reset.
3. **Apply and verify** — Immediately before writing, re-verify `local/` is VCS-ignored and untracked ([vcs-and-mode-b.md](./vcs-and-mode-b.md) §1). Lock shared files only when concurrent sessions edit the same repository. Hold the lock through read-modify-write ([vcs-and-mode-b.md](./vcs-and-mode-b.md) §3). A Mode A read-only Leader may update selected `local/` ledgers directly. Route tracked fixes and fixture sync through Step 2 slicing and Step 4 review. Only outside Auto Mode may an authorized diff suffice instead. Reuse existing handoff entries and evidence. Record only changed decisions, results and required counters.

   Verify scripts/checks on minimal owned fixtures and use [host-local.md](./host-local.md) §2 fast landing for eligible changes. Inspect diffs for leaks, keep phase-only details out of tracked files and never claim an emitted patch was applied or tested.
4. **Close lifecycle**: after selected changes are applied and verified, reset the handoff’s `rounds_since_retro` to `0`, record 1-line `last_retro_summary` (`<UTC date> — <hardened checks>`), and clear Block 1's `/go-work retro` nudge under the same lock when required (preview these metadata updates in Step 2). **Record only** or unapplied patches leave persisted state unchanged—report that boundary honestly. Normal round closeout increments the counter once per round before any retro reset; never re-increment for the retro itself.

**Light closeout** — Apply Step 5 omission rules even at budget limits. After a verified retro, if no incomplete Active Milestone, unfinished work or unmerged tracks remain, use Block 1 to give only a concise plain-language summary of what changed and how it was verified. Silently omit Block 3. Silently omit Block 2 if already landed.
