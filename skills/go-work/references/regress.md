# Full-Coverage Regression (`/go-work regress`)

Plugin C is optional for long-lived, multi-client or frequent-release projects. Reuse the tracked `docs/REGRESSION-MATRIX.md` when present. If absent, offer a scenario inventory for approval. Keep any initial tracked setup separate from verification.

## 1. Scenario-level matrix

Never copy ordinary unit tests into a checklist. Capture risks that cross boundaries and failures worth preventing across releases.

- **Layer 1 — Automated integration and E2E suites**. List each suite once with its entry command (`auto:<cmd>`), prerequisites and coverage. For example, `auto:make integration` can cover the entire import path.
- **Layer 2 — High-value scenarios**. Cover cross-module flows, real-device behavior, visual states, mixed-version clients and servers, upgrade compatibility and historical production P0–P1 regressions. Use a stable ID per risk. Never recycle IDs. Include the expected result and enough detail to reproduce it. Link to a Layer 1 run if it already proves the scenario.

| Stable ID | Scenario and risk | Verification method | Origin feature or defect | Last verified ref |
|---|---|---|---|---|
| R-01 | An older server strips a new field. Reopening the draft must retain the original text. | `compat:save and reopen with new client against previous server` | Draft sync | pending |
| R-02 | A large font must leave Confirm reachable on a small screen. | `visual:inspect the smallest supported viewport at maximum text size` | Checkout redesign | pending |

Use `auto:` for commands, `live:` for authorized live or device checks, `visual:` for observed UI and `compat:` for version pairs or upgrades. Keep the last verified ref tied to actual evidence.

## 2. Maintain, don't always run

At normal landing closeout with Plugin C active, add, update or delete **1–2 rows** only when a round adds a user-visible primary flow, changes a cross-client protocol, fixes a real-device or production P0–P1 defect, or deletes or replaces an old feature. Review the tracked diff under the shared-file lock. Skip pure internal refactors, small fixes and repos without Plugin C. Routine maintenance never triggers a full run.

When preparing a release or tag, closing a major milestone, making a major cross-client protocol or architecture change, or reaching `rounds_since_regress >= 5`, suggest `/go-work regress` before release in one brief line in Block 1. Combine triggers, avoid repeated reminders and never block daily development. Count normal rounds per [handoff-and-tables.md](./handoff-and-tables.md) §2.

## 3. Manual execution

1. Default to **test-only, zero business code edits**. Pin the tested ref and environment. Prefer `run_kind="verify"` or isolated Host verification under [host-local.md](./host-local.md) §§1–4. Respect trust, budget, privilege and real-target boundaries. Check commands before running. No tracked edits, installs, deployments or remote writes during verify.
2. Run all `auto:` suites first, then remaining automated scenarios within authorized scope. Run `live:`, `visual:` and `compat:` checks only with user authorization. For Tier-R follow [host-remote.md](./host-remote.md). Leave operations outside verify for separately authorized sessions. Mark unavailable or unauthorized checks as skipped with reasons. Never infer a live pass from mocks.
3. Record pass, fail or skip per suite and scenario with ref, environment, command or method, result and UTC time. Preserve first failures and flag zombie cases whose underlying feature was removed for cleanup. Keep the matrix unchanged during verify. Queue evidence-backed last verified ref changes for separate authorized maintenance.
4. Save the verification record in the ignored handoff under the usual anti-leak and lock rules. Demote regressed criteria. After a full run, even with failures, set `last_regress_ref` to the tested ref and reset `rounds_since_regress = 0`. Label incomplete coverage partial and preserve the previous full-run ref and counter. Never start repairs implicitly.
5. In the user's language, give a concise Block 1 with the pass/fail overview, skips, newly discovered regressions and whether to open a fix cycle. Silently omit Block 2 if no privileged handoff remains. Silently omit Block 3 if no incomplete Active Milestone remains.
