# Legacy Bridge Compatibility

Load only in Mode A for confirmed older than v1.17.0, hidden/unprovable version, or upgrade/downgrade. Normal verified v1.17.0 runs never load this file.

## Capability history

| Minimum version | Capabilities |
|---|---|
| `>= 1.11.0` | Historical four-tool schema floor. The state suffix stays `v1.11`. |
| `1.11.1` | Maintenance release; unchanged four-tool interface and state base |
| `1.12.0` | Session-only Auto activation, cumulative budget/switch continuity and cold-start outage preservation; no runtime interface/state change |
| `>= 1.13.0` | Windows interactive watch and ignored-junction cleanup |
| `>= 1.14.0` | Concurrent nested-worktree landing, exact active-landing `base_ref` enforcement and cleanup serialization against an active Host |
| `>= 1.15.0` | Structured receipts independent of the 8,000-character summary, persistent single-use reservations released only on bridge-proven pre-launch failure, separate control and dispatch RPC pools (default 16 each, independent of detached job slots), per-repo job isolation, `doctor.py --repo` and configurable scale, timeout and quota limits with `AI_BRIDGE_REWORK_CAP` advisory by default |
| `>= 1.16.0` | Bounded YAML/Markdown Host receipts keep `missing_authorization` in the same block. Mid-review digest drift fails the review and may preserve diagnostic-only `invalidated_review`. Verify and landing share local-only Host rules. The bridge checks output limits before worktree creation or resume and refreshes the cancel view after recovery. |
| `>= 1.17.0` | Bridge-managed `mcp-full` landing locks with optional `require_managed_lock`, unified Host exclusion across linked checkouts, zero-write `workspace_status` lock diagnostics, POSIX `USER`/`LOGNAME` from the OS UID, echo-safe Host contracts and bounded rework convergence telemetry |


## Ownership and schema floor

Unknown version plus validated schemas proves only the v1.11 four-tool interface floor. It never proves newer capabilities. Hidden/unprovable version stops `mcp-full`; never assume manual ownership. A live version/schema mismatch, malformed schema, missing consent or missing required capability stops without field stripping, retry or mode substitution.

Only a confirmed `serverInfo.version < 1.17.0` together with a complete schema omitting `require_managed_lock` permits named-branch manual-lock Host fallback. The executing Host follows shared manual locking; never manually release managed locks. Detached Verify still has no active target lock.

Without v1.16 proof use plain single-line receipts, discard drifted review output and check older local-test restrictions. Without v1.15 proof treat approvals as consumed before launch and require strict 16-field unfenced receipts. Without v1.14 proof serialize landing against all nested Workers; pin verified bases and defer cleanup during Host activity. Windows interactive watch and ignored-junction cleanup require v1.13 proof.

## Upgrade and downgrade drain

1. Stop dispatch. Use matching running components to drain every job and child, including terminal Host jobs awaiting managed lock release. Reconcile locks, leases and approvals; uncertain ownership stops migration.
2. Preserve worktrees, edits, receipts, snapshots and state separately. Never reuse old approvals or share state across incompatible formats. From v1.11–v1.16 to v1.17 retain the `v1.11` base after draining; older formats need a fresh private state base.
3. User executes pinned-release setup from the repository README. Upgrade Skill, bridges, callers and optional wait/watch helpers together; verify immutable release commit, then restart every component and AI session. No automatic downloads, registration or host configuration changes.
4. Repeat live checks in [the active protocol](./mode-a-bridge.md#conditional-full-access). On repeated missing tools after confirmed restart report load/configuration failure; do not loop. Unavailable service follows the cold outage tree, never the contract-gap path.
