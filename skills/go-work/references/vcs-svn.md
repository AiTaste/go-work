# SVN Integration Protocol

Load only for SVN repositories alongside generic native execution §1. Git loads
zero bytes here. Restore `AGENTS.md`, current read-only/trust and external-action
authority BEFORE `svn log`, `update`, checkout or commit: these may access network.
SVN ALWAYS uses the full isolated pipeline: Direct Edit, including Auto-Gear Direct
Edit, is prohibited. Auto Mode never publishes, even with remote write consent this turn.

## 1. Discovery, identity and anti-leak

Use local `svn info` and `svn status` to discover working-copy root, repository UUID,
canonical repository URL/target and current revision. Resolve a shared integration
root across associated copies; never assume the invocation directory is the root.
Before any `local/` write require `svn propget svn:ignore <root>` to contain `local`
and zero versioned entries under it. Check shared integration root as well. Stop
on failure, conflict or unprovable VCS. Read-only requests create no local state.
`svn log -l 6` is remote-read, requires authorization before execution.

## 2. Stable integration lock

Use one stable repo-wide identity: canonical repository UUID plus canonical target
URL, mapped to a common integration lock location across every associated copy.
Never hash fluctuating revision or per-WC path. Record identity/location in the
handoff before dispatch; uncertain association stops. Apply the shared eight-step
[manual lock protocol](./host-local.md#lock-protocol-for-both-modes), hashing exact
UTF-8 identity with SHA-256, no normalization or truncation. All copies serialize
landing/verification and `.svn/wc.db` metadata writes under the same lock.

## 3. Review and drift

Review `svn status`, `svn diff`, ALL unversioned/added files/properties/relevant
outputs; changelist never hides changes. Compare reviewed revision/current target;
`svn log -r <base_rev>:HEAD` needs remote-read consent. Inspect semantic drift even
disjoint paths; retain risk-tier independent review.
Local `info`, status/diff and property inspection normally need no network;
`log`, `update`, checkout and publication do. Classify actual target/command first;
network failure never justifies widening permission. `svn commit` is publication,
not a local commit. Auto Mode forbids it unconditionally.

## 4. Isolation and serialized metadata

| `svn_isolation` | Execution |
|---|---|
| `auto` | Choose supported cheap isolation by OS/filesystem; never full-copy large repos |
| `zfs-clone` | ZFS snapshot + clone |
| `btrfs-snapshot` | Btrfs subvolume snapshot |
| `reflink-clone` | APFS `cp -c -R`; XFS `cp --reflink=always -a`; never reflink auto on ext4 |
| `single-wc` | Disjoint file edits/output only; audited changelists and full pause during integration/Verify |
| `sparse` | Authorized `svn checkout --depth empty`, then only required subtrees |

CoW/sparse isolation permits rolling dispatch on verified revisions with disjoint
writers and shared Host A-01 proof. In `single-wc` serialize add/rm/mv/propset and all
metadata mutations; use `svn changelist <track>`, never parallel `.svn/wc.db` writes.
Before Landing pause ALL WC edits and audit changelist cleanliness against the full
status/diff. Only authorized reviewed changes may remain. On block back up first,
undo only separable integration edits surgically and verify restored state. If
inseparable preserve the site, evidence and blocker. NEVER full-checkout revert.

## 5. Landing, Verify and publication

Under target lock record revision/status/diff, authorized update/drift, serialized
metadata and reviewed patches/changelists, then joint gates. Preserve copies until
evidence/publication settle. Clean checks: `svn status --no-ignore`; preserve local
state/dependencies/siblings, clean owned copies only after saving evidence.

Verify does no update, commit, package, tracked edit or remote write. Record
pre/post revision, full `svn status` and `svn diff`; require unchanged revision and
tracked/property state. Fixtures stay outside target, Matrix stays read-only.
No active target lock means no merged cleanup, including detached human Verify.

Advance rolling `verified_base` only after terminal settlement, valid landed
receipt, confirmed batch membership, actual target matching `new_base_sha` and
passing integration gates. Map `base_sha`/`new_base_sha` to exact revisions plus
stable target identity; never pretend they are Git object IDs. Recheck acceptance
freshness independently. If publication is required to establish a new repository
revision, do not fabricate one from uncommitted WC edits.

**Auto Mode unconditionally forbids `svn commit`, even with remote write
authorization this turn.** Preserve the candidate, log the publishing gap and hand
off. Only the narrow specifically authorized trusted read-only probe exception
permits remote reads; no automatic update/reset/write. Interactive publication also
requires explicit external authorization. External failures stop, zero retries;
restore only verified separable edits, preserve uncertain state.

## 6. Onboarding, Windows and recovery mapping

SVN only: ask isolation choice (CoW/snapshot, sparse, single WC), no bridge option.
Auto skips, picks `svn_isolation:"auto"`, saves native defaults only if no config and
writable. Read-only never saves; Git never sees prompt. Cold start verifies root,
revision and shared-root anti-leak before state; record canonical safe/full commands.
Block 2 lists identity/lock/reviewed revision/changelists, authorized update→serialized
metadata/patches→full diff/gates→human-authorized commit order. Block 3/recovery uses
vcs=svn, stable target_ref/workspace_identity, verified revision/native origin and
unsettled items, NEVER turn grants. Frozen foreign-origin work stays separate.

On Windows use one command at a time in a dedicated process, terminating cmdlet
errors, BOM-free UTF-8 and immediate `$LASTEXITCODE` checks:

```powershell
svn info
if ($LASTEXITCODE -ne 0) { throw 'unknown working copy' }
svn status
if ($LASTEXITCODE -ne 0) { throw 'status failed' }
svn propget svn:ignore $integrationRoot
if ($LASTEXITCODE -ne 0) { throw 'ignore check failed' }
svn diff
if ($LASTEXITCODE -ne 0) { throw 'diff failed' }
```

Inspect the ignore value and versioned entries before writing. Only after explicit
network permission run `svn log -l 6` or `svn update`, checking `$LASTEXITCODE` after
each. Only outside Auto with publication consent run `svn commit`; check exit code
and re-read revision/status/diff. Never chain commands or continue after failure.
