# Windows Host Notes

Load only on Windows hosts. Keep machine paths in ignored `local/go-work.json`.

## 1. PowerShell 5.1 & UTF-8 Presets

In 5.1 separate commands (`&&`/`||` need 7). Check `$LASTEXITCODE` immediately
after each native command. Make cmdlet errors terminating. 5.1 `-Encoding UTF8`
adds BOM. For BOM-free UTF-8 use 7 `-Encoding utf8NoBOM` or
`[IO.File]::WriteAllText($absolutePath, $text, [Text.UTF8Encoding]::new($false))`.
Keep encoding process-local. Never edit profiles.

Run Git Pre-Flight and `local/` checks at repo root in a dedicated process.
Linked checkouts also check shared main root. Other VCS check exits too.

```powershell
$ErrorActionPreference = 'Stop'
$OutputEncoding = [Text.UTF8Encoding]::new($false)
git rev-parse --show-toplevel
if ($LASTEXITCODE -ne 0) { throw 'unknown repo root' }
git status -sb
if ($LASTEXITCODE -ne 0) { throw 'status failed' }
git log -n 6 --oneline --decorate HEAD
if ($LASTEXITCODE -ne 0) { throw 'baseline failed' }
git worktree list
if ($LASTEXITCODE -ne 0) { throw 'worktree inventory failed' }
git check-ignore -q local/
if ($LASTEXITCODE -ne 0) { throw 'local/ ignore check failed' }
$tracked = @(git ls-files local/)
if ($LASTEXITCODE -ne 0 -or $tracked.Count -ne 0) { throw 'local/ unsafe' }
```

In `finally` verify exact acquisition token. Remove only verified owner via
`Remove-Item -LiteralPath $ownerFile -ErrorAction Stop`, then empty lock via
`[IO.Directory]::Delete($lockDir, $false)`. Never recurse. Stop if unsure.

Check integrity/elevation against `Medium Mandatory Level` at Pre-Flight.
Log in `host_profile` and handoff.
- Cold `High Mandatory Level` or `TokenOwner == BUILTIN\Administrators` requires
  immediate warning to switch to a non-elevated terminal before work. Never mix
  sessions. Admin ownership can break SID checks and Go `privatefile`.
- After elevation or owner/ACL refusal, check owners/ACLs once across repo,
  worktree and scratch roots, user tool state/caches and config. Repair together.
- For symlink `WinError 1314` without Developer Mode, keep the failing operation,
  privileges/elevation and baseline comparison. Never auto-waive. Require that
  comparison before calling it pre-existing or a regression.

## 2. Subprocess Pipe-Hang Prevention & Host Fixture Cleanup

External CLIs/GUIs/servers: `stdin=DEVNULL`, log files over inherited `PIPE`/
`capture_output=True`; descendants may retain pipes. Bound waits/close handles,
prefer graceful shutdown. `taskkill /T /F` ONLY authorized Host fixtures with proven
PID/start time/tree ownership. Never bypass Job Objects or scan user processes.

Stage 2: register teardown first; each shard has closed input and dedicated stdout/
stderr logs. Drain/stop gracefully; verify exit via recorded handles, no unrelated scans.

## 3. Worktrees, NTFS Junctions, Long Paths & Line Endings

Check effective `core.longpaths` at Pre-Flight. Prefer short external local-drive roots.
At cold start define endings in `.gitattributes` and set repo-local
`core.autocrlf=false` if user and repo policy allow. Avoid renormalization.

Follow active junction eligibility/owned cleanup rules. Never recurse into targets.
Reject traversal via `..`, symlinks, unexpected reparse points or unverified junctions.
Preserve private ownership checks and DACLs including `OWNER RIGHTS`. Never loosen permissions.

## 4. Dual-Drive Caches & Consumer-Appropriate Path Passing

Use argv arrays for native tools. For `PYTEST_ADDOPTS`, JSON or regex consumers, use forward slashes where accepted and quote or escape for that parser. Never apply blanket slash conversion or blindly strip `\\?\`.

Initialize `host_profile.cache_and_temp_root` on a writable drive with private ACL:
strip inherited drive-root `Authenticated Users:(M)`; ONLY `<current_user>` and
`SYSTEM` have Full Control: `O:<user>D:P(A;OICI;FA;;;<user>)(A;OICI;FA;;;SY)`.
Resolve `<user>` to current user SID; verify owner and effective ACL before tests.
Broad temp ACLs break Go/security tests; never relax private-state DACL checks.

No flat dumping: exactly `<cache_and_temp_root>/shared-cache/<tool>/` for bounded
concurrency-safe warm caches (Go `GOCACHE` separate from `GOMODCACHE`), and
`<cache_and_temp_root>/runs/<topic>/<track-or-job-id>/` for slice/Landing/Verify/diag
`GOTMPDIR`, `TEMP`/`TMP`, artifacts, `retired/`, `.test.exe` and logs. Forbid duplicate
500 MB–1 GB `s1-gocache`/`diag-gocache`; non-concurrent caches live/die in run dirs.
Depth-0 Leader auto-GCs (never user): immediately after merged cleanup remove track
scratch/non-shared caches; after handoff diagnosis remove `diag-*`, after Host
settlement/confirmed lock release/recorded receipts and criteria remove job dirs
including `retired/`; at human sign-off execute Milestone Scratch GC with file/MB
metrics per Handoff. Apply HL ownership checks and artifact baseline.

With `icacls ... /C` require BOTH `$LASTEXITCODE == 0` and `Failed processing 0 files`.
Parse output even on success (`Access is denied` may persist). If non-elevated
cleanup cannot reclaim ownership, delete deletable owned contents first, recreate/rotate
via parent permissions and track retained dirs for GC. Record remaining blockers.
No clean closeout or immediate user admin requests.

Set process-local `TEMP`/`TMP` to short owned run paths; Step 0 checks expanded DB/PG
paths only for active gates. Keep `readonly_dep_dirs`/`python_envs` read-only across
drives: never rebuild, install into or clean them.

Each Stage 2 shard needs distinct short `TEMP`/`TMP` and PG17 data/socket dirs.
Check expanded path/socket lengths including generated names before launch.

## 5. Windows Native Diagnostics

Evidence only. Never skip tests, suppress failures or weaken assertions.

- Loopback `WinError 10054` — capture TCP RST, timestamps, endpoints, peer logs
  and shutdown order. Reproduce with one owned client/server pair.
- `0xC0000005` (`-1073741819` / `3221225477`) — save native crash log, runtime/
  extension versions and exit code. Isolate minimal repro with Python
  `-X faulthandler` and retain the original failure.
