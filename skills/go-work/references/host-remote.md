# Tier-R Host Operations (HR)

Load only for remote, multi-host, load, deploy or physical-device runs. Apply [host-local.md](./host-local.md) first, including its lock, authorization, verify-only restrictions, receipt and accounting rules.

**Tier-R Hosts** — Read the VCS-ignored `local/<phase>-hosts.md` (multi-topic `local/<topic>-<phase>-hosts.md`) or reuse legacy `local/<phase>.md` in place. Check node redlines and the user-approved test-host allowlist. Permissions are never self-granted. Never infer authorization from non-secret connection commands.

Outside Auto Mode only, saved allowances apply to authorized native operations and bounded Leader probes within the approved scope. Never use saved allowances for `mcp-full` `authorized_actions`. Require explicit user authorization **this turn** for each such action.

Before any probe, include remote reads in `required_actions` for `mcp-full` per [host-local.md](./host-local.md) §3. Authenticated reads require both `remote-read` and `credentialed`. Verify forbids remote writes, including setup and resets.

**Auto Mode** defaults to local-only (`required_actions: []`, `authorized_actions: []`). Never self-grant, save or carry consent forward. Only for a specific read-only verification or contract probe on a trusted target explicitly authorized by the user this turn may `run_kind: verify` or a bounded read probe use `remote-read`. Add `credentialed` only with separate explicit authorization this turn for the read. Declare both needs and grants per [host-local.md](./host-local.md) §3. Keep `host_integrator: "manual"` and untrusted-repo gates intact. No remote writes or resets. Never pass `push`, `remote-deploy`, `physical-device` or `load-test`. Hand off all other external work. The operational procedures below grant no additional permissions.

## 1. Single Tested Harness Source & Anti-Patterns

Keep recurring operations, health, start/stop, baseline and load scripts in one canonical source, either tracked `devtools/` or ignored `local/harness/`, with offline unit tests. Pass run parameters and record the path and version/hash in `harness_source`. Never edit throwaway copies under run artifacts. Fix the canonical source. Tracked changes require separate landing or a local commit outside verify.

Avoid four common failures.

1. Compare stable semantic fields. Never exact-match dynamic `ExecStart` strings containing a PID or `start_time`.
2. Gate on new fatal/panic events since test start. Never require zero lifetime `journalctl` errors on a public service.
3. Check business readiness after restart. PID liveness alone is insufficient.
4. Set the outer wrapper timeout strictly above the inner SSH/HTTP `ConnectTimeout`, preferably by at least 5s.

Apply the bounded pre-side-effect harness fix in [host-local.md](./host-local.md) §1 (`harness_fixes`, preserving candidates and tests). After remote side effects only the narrow exception in §3 applies.

## 2. Smoke Before Scale & Real-Target Acceptance

- For cross-client protocol, wire fields or persisted schema changes, independent review MUST explain degradation for new client → older live server and older client → new server when fields are missing or stripped by the older server. Same-version integration alone cannot grant GO. Record exact version pairs, fallback behavior and any pending live checks in the handoff.
- Before expensive or externally visible operations (including grants, deployment or device install), run a fast same-protocol reachability probe from every participating host, including local, to every target. Use UDP STUN for a UDP relay. TCP or SSH cannot establish UDP reachability.
- Before expensive prep or scaling load, and after every service restart or `pprof` toggle, check clocks, an internal process readiness signal and **1-unit real E2E business transaction** through the full path. Require the same readiness and smoke baseline before disruptive changes. Bound the smoke to authorized actions. Keep writeful smoke outside verify and Auto Mode. For a standalone read-only probe, stay within the named target and operation. It grants no additional reachability checks or business transactions.
- Abort within ~30s on probe failure. Before side effects return `blocked` with `block_cause: env` after restoration. After side effects follow §3.
- Offline/mock sandbox green proves code-level scope only, never real-environment acceptance. UI and real-environment milestones MUST include real-target verification in `criteria.json` and Host acceptance. Confirm the deployed artifact matches the intended build and apply [host-local.md](./host-local.md) §2 on that target. For UI, check target/non-HTTPS origin boot, exercise new interactions and perform worst-case state/viewport visual checks. Record device, environment and evidence separately from build and deployment results.

## 3. Remote Critical Sections, Signals & Rollback

Register cleanup in `trap`/`finally` **before** opening debug ports, changing quota, creating remote temporary state or starting load. Capture the baseline and rollback plan. Verify restoration and list any unfinished cleanup in the handoff.

- Watch `AI_BRIDGE_PAUSE_FILE` and stop at a safe boundary. `*_cancel(job_id, graceful=True, drain_sec=N)` requests a cooperative drain before SIGTERM → 3s → SIGKILL. `graceful` defaults to false and `N` defaults to 30 (0..120). Check `graceful_cancel` and `graceful_drained`. A pause request cannot guarantee remote cleanup.
- Publish a JSON heartbeat to `AI_BRIDGE_PROGRESS_FILE` (regular file, <=4096 bytes, read with `O_NOFOLLOW`). Use `stage` matching `^[a-z0-9_:-]{1,40}$` and optional integer `progress` in 0..100. Status exposes `stage`, `stage_progress` and allowlisted `command_category`. Keep arguments, paths and secrets out.
- **External failure stop** — Any remote write failure (push, deploy, grant, restart), core health/restore failure or operational failure after side effects stops the run with **ZERO retries**. Clean up and execute documented rollback. Report `rolled_back` after confirmed rollback or `remote_failed` if unresolved or unconfirmed. Escalate to the human. A healthy deployment missing a performance or device target finishes cleanup and reports `landed` + `fail`.

**Bounded Post-Restore Read-Only Harness Fix** applies only if all remote side effects are already cleanly restored, all core health assertions pass (alive, zero crashes/restarts, version/config fingerprint, ports/FDs/quotas at baseline, auth/signature health), and evidence isolates the final read-only verification script as the sole defect. Save the original log, correct only that script once and rerun read-only verification with zero remote writes. Record `harness_fixes` and finish local cleanup and receipts. Preserve genuine rollback or failure outcomes. Never hide uncertain health or restoration and never edit tracked scripts in verify.

## 4. Resuming after local blockers

Apply the [Step 2 convergence rule](../SKILL.md#convergence-rule) and [Host accounting](./host-local.md#5-accounting). Diagnose before repeating costly setup. Require the authorized real smoke in §2 before scaling and escalate missing authorization or evidence. The immediate external failure stop in §3 always applies.
