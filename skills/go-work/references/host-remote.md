# Tier-R Host Operations (HR)

Load only for remote, multi-host, load, deploy or physical-device runs. Apply [host-local.md](./host-local.md) first, including its lock, authorization, verify-only restrictions, receipt and accounting rules.

**Tier-R Hosts** — Read the VCS-ignored `local/<phase>-hosts.md` (multi-topic `local/<topic>-<phase>-hosts.md`) or reuse legacy `local/<phase>.md` in place. Check node redlines and the user-approved test-host allowlist. Permissions are never self-granted. Never infer authorization from non-secret connection commands.

Saved allowances apply only to native operations, bounded Leader probes and Auto Mode reversible resets within the approved scope. Never use saved allowances for `mcp-full` `authorized_actions`. Require explicit user authorization **this turn** for each such action.

Before any probe, include remote reads in `required_actions` for `mcp-full` per [host-local.md](./host-local.md) §3. Authenticated reads require both `remote-read` and `credentialed`. Verify forbids remote writes, including setup and resets.

Auto Mode permits only separately user-approved native resets here, never credentialed or privileged operations. Only on explicitly approved test hosts may Auto Mode reset the clipboard, temp files or session test processes. Allow only reversible resets. Log prior state, restore it and record receipts. Keep all security gates and verify restrictions in force.

## 1. Single Tested Harness Source & Anti-Patterns

Keep recurring operations, health, start/stop, baseline and load scripts in one canonical source, either tracked `devtools/` or ignored `local/harness/`, with offline unit tests. Pass run parameters and record the path and version/hash in `harness_source`. Never edit throwaway copies under run artifacts. Fix the canonical source. Tracked changes require separate landing or a local commit outside verify.

Avoid four common failures.

1. Compare stable semantic fields. Never exact-match dynamic `ExecStart` strings containing a PID or `start_time`.
2. Gate on new fatal/panic events since test start. Never require zero lifetime `journalctl` errors on a public service.
3. Check business readiness after restart. PID liveness alone is insufficient.
4. Set the outer wrapper timeout strictly above the inner SSH/HTTP `ConnectTimeout`, preferably by at least 5s.

Apply the bounded one-time pre-side-effect harness fix in [host-local.md](./host-local.md) §1 (`harness_fixes`, preserving candidates and tests). After remote side effects only the narrow exception in §3 applies.

## 2. Smoke Before Scale & Real-Target Acceptance

- For cross-client protocol, wire fields or persisted schema changes, independent review MUST explain degradation for new client → older live server and older client → new server when fields are missing or stripped by the older server. Same-version integration alone cannot grant GO. Record exact version pairs, fallback behavior and any pending live checks in the handoff.
- Before any expensive or externally visible step (including grants, deployment or device install), run a `<5s` same-protocol reachability probe from every participating host, including local, to every target. Use UDP STUN for a UDP relay. TCP or SSH cannot establish UDP reachability.
- Before prep lasting **>2 min** or scaling load, and after every service restart or `pprof` toggle, check clocks, an internal process readiness signal and **1-unit real E2E business transaction** through the full path. Require the same readiness and smoke baseline before disruptive changes. Bound the smoke to authorized actions. Keep writeful smoke outside verify.
- Abort within ~30s on probe failure. Before side effects return `blocked` with `block_cause: env` after restoration. After side effects follow §3.
- Offline/mock sandbox green proves code-level scope only, never real-environment acceptance. UI and real-environment milestones MUST include real-target verification in `criteria.json` and Host acceptance. Confirm the deployed artifact matches the intended build and apply [host-local.md](./host-local.md) §2 on that target. For UI, check target/non-HTTPS origin boot, exercise new interactions and perform worst-case state/viewport visual checks. Record device, environment and evidence separately from build and deployment results.

## 3. Remote Critical Sections, Signals & Rollback

Register cleanup in `trap`/`finally` **before** opening debug ports, changing quota, creating remote temporary state or starting load. Capture the baseline and rollback plan. Verify restoration and list any unfinished cleanup in the handoff.

- Watch `AI_BRIDGE_PAUSE_FILE` and stop at a safe boundary. `*_cancel(job_id, graceful=True, drain_sec=N)` requests a cooperative drain before SIGTERM → 3s → SIGKILL. `graceful` defaults to false and `N` defaults to 30 (0..120). Check `graceful_cancel` and `graceful_drained`. A pause request cannot guarantee remote cleanup.
- Publish a JSON heartbeat to `AI_BRIDGE_PROGRESS_FILE` (regular file, <=4096 bytes, read with `O_NOFOLLOW`). Use `stage` matching `^[a-z0-9_:-]{1,40}$` and optional integer `progress` in 0..100. Status exposes `stage`, `stage_progress` and allowlisted `command_category`. Keep arguments, paths and secrets out.
- **External failure stop** — Any remote write failure (push, deploy, grant, restart), core health/restore failure or operational failure after side effects stops the run with **ZERO retries**. Clean up and execute documented rollback. Report `rolled_back` after confirmed rollback or `remote_failed` if unresolved or unconfirmed. Escalate to the human. A healthy deployment missing a performance or device target finishes cleanup and reports `landed` + `fail`.

**Bounded Post-Restore Read-Only Harness Fix** applies only if all remote side effects are already cleanly restored, all core health assertions pass (alive, zero crashes/restarts, version/config fingerprint, ports/FDs/quotas at baseline, auth/signature health), and evidence isolates the final read-only verification script as the sole defect. Save the original log, correct only that script once and rerun read-only verification with zero remote writes. Record `harness_fixes` and finish local cleanup and receipts. Preserve genuine rollback or failure outcomes. Never hide uncertain health or restoration and never edit tracked scripts in verify.

## 4. Anti-Thrash Circuit Breaker (Tier-R Additions)

Follow [host-local.md](./host-local.md) §5 when **2 consecutive landing runs** abort before business acceptance with **0 core output** due to environment, harness or scaffolding, even with different causes. Run one read-only full-chain verify/diagnose and a full static harness audit. Batch all scaffold and readiness fixes. Require a passing **1-unit real E2E smoke** per §2 before resuming full landing. Escalate missing authorization or evidence. The immediate external failure stop in §3 still applies.
