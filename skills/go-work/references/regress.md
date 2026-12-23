# Full-Coverage Regression (`/go-work regress`)

The Regression Matrix is core ledger #4 when cross-release scenarios need durable coverage. Use the single repo-wide path recorded in the handoff, either `docs/REGRESSION-MATRIX.md` or ignored `local/regression-matrix.md`, never both. Follow [handoff-and-tables.md](./handoff-and-tables.md) §1 for reuse, confirmation and anti-leak checks. Keep setup separate from verification.

## 1. Scenario-level matrix

Never copy ordinary unit tests into a checklist. Capture risks that cross boundaries and failures worth preventing across releases.

- **Layer 1 — Automated integration and E2E suites**. List each suite once with its entry command (`auto:<cmd>`), prerequisites and coverage. For example, `auto:make integration` can cover the entire import path.
- **Layer 2 — High-value scenarios**. Cover cross-module flows, real-device behavior, visual states, mixed-version clients and servers, upgrade compatibility and historical production P0–P1 regressions. Use a stable ID per risk. Never recycle IDs. Include the expected result and enough detail to reproduce it. Link to a Layer 1 run if it already proves the scenario.

For pure algorithm libraries or small CLIs without cross-client, device, visual or historical P0–P1 risks, keep Layer 1 only. Never fabricate Layer 2.

| Stable ID | Scenario and risk | Verification method | Origin feature or defect | Last verified ref |
|---|---|---|---|---|
| R-01 | An older server strips a new field. Reopening the draft must retain the original text. | `compat:save and reopen with new client against previous server` | Draft sync | pending |
| R-02 | A large font must leave Confirm reachable on a small screen. | `visual:inspect the smallest supported viewport at maximum text size` | Checkout redesign | pending |
| R-03 | Search latency must stay within budget. | `perf:p95 90 ms -> ≤100 ms, warm cache, 8 cores, 20 concurrent users, 1M records` | Search index | pending |

Use `auto:` for commands, `live:` for authorized live or device checks, `visual:` for observed UI and `compat:` for version pairs or upgrades. Use `perf:` for quantitative latency, throughput, memory or concurrency checks. Specify `baseline -> target` with units and environment conditions so results are comparable across releases. Keep the last verified ref tied to actual evidence.

## 2. Maintain, don't always run

At normal Landing, add, update or delete affected rows when a round adds a user-visible primary flow, changes a cross-client protocol, fixes a real-device or production P0–P1 defect, or deletes or replaces an old feature. Skip pure internal refactors and small fixes. Routine maintenance never triggers a full run. For `perf:` rows preserve the comparison conditions and flag baseline changes for review.

For concurrent initialization, follow [handoff-and-tables.md](./handoff-and-tables.md) §1 and [host-local.md](./host-local.md#lock-protocol-for-both-modes). Lock both paths (docs first, then local), recheck both under lock before creation, reuse any existing matrix and release in reverse order.

For routine edits by concurrent sessions, lock the active path with `<canonical-file-slug>.lock`. Re-read under lock, update only relevant rows and preserve other rows byte-for-byte.

When preparing a release or tag, closing a major milestone, making a major cross-client protocol or architecture change, or reaching `rounds_since_regress >= 5`, suggest `/go-work regress` before release in one brief line in Block 1. Combine triggers, avoid repeated reminders and never block daily development. Count normal rounds per [handoff-and-tables.md](./handoff-and-tables.md) §2.

## 3. Manual execution

**`/go-work regress auto`** opts into L3. Default to local-only. Run safe local `auto:` suites after checking the commands. Respect `host_integrator: "manual"` and the untrusted-repo Host gate. Never self-grant, persist or carry authorization forward.

Only for a specific read-only verification or contract probe on a trusted target explicitly authorized this turn may Auto Mode use `remote-read` in `run_kind: verify` or a bounded read probe. Add `credentialed` only with separate explicit user authorization this turn for that read. Apply the active mode protocol to needs and current-turn grants. No remote writes or resets. Never pass `push`, `remote-deploy`, `physical-device` or `load-test`. Skip unauthorized or barred scenarios even if listed in the matrix. Report reasons and incomplete coverage in Block 1 per the rules below.

1. L3 is opt-in. Default to **test-only, zero business code edits**. Pin the tested ref and environment. Prefer `run_kind="verify"` or isolated Host verification under [host-local.md](./host-local.md) §§1–4. Respect trust, budget and privilege limits. Check commands and required actions before running. No tracked edits, installs, deployments or remote writes during verify.
2. Run all `auto:` suites within permitted scope first, then remaining automated scenarios within authorized scope. Apply [host-local.md](./host-local.md#17-dispatch-and-merged-cleanup) §1.7 to real flows and shipped artifacts. Reuse fresh equivalent suite evidence unless independent checks are required. Never infer a live pass from mocks. Keep mandatory canary and real-target gates even when L3 is skipped. Report missing authorization or evidence and leave affected checks open.
   - Run `live:`, `visual:` and `compat:` checks only with user authorization. Compare `perf:` results with the recorded target under matching conditions. Live or load `perf:` runs require explicit user authorization. For Tier-R follow [host-remote.md](./host-remote.md). Reserve operations outside verify for separately authorized sessions. Record skips and reasons.
3. Record pass, fail or skip per suite and scenario with ref, environment, command or method, result and UTC time. Preserve first failures and flag zombie cases whose underlying feature was removed for cleanup. Keep the matrix unchanged during verify, even when local. Log results and queue evidence-backed `Last verified ref` updates in the handoff for a separate authorized Landing or maintenance step. Apply the usual anti-leak and lock rules.
4. Demote regressed or stale criteria per [handoff-and-tables.md](./handoff-and-tables.md) §1. Label incomplete coverage `partial` for missing or stale evidence. Any required failure overrides `partial` in the acceptance verdict. After a full run, even with failures, set `last_regress_ref` to the tested ref and reset `rounds_since_regress = 0`. Never reset `rounds_since_regress` or `last_regress_ref` on a partial run. Never start repairs implicitly.
5. In the user's language, give a concise Block 1 with the pass/fail overview, skips, newly discovered regressions and whether to open a fix cycle. Silently omit Block 2 if no privileged handoff remains. Apply Step 5 omission rules even at budget limits. Give Block 1 only for clean completion or a ledger-free one-off read-only audit.
