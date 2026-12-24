# Windows Host Notes

Load only on Windows hosts. Keep machine paths in ignored `local/go-work.json`.

## 1. PowerShell 5.1 & UTF-8 Presets

Windows PowerShell 5.1 forbids `&&` and `||`. PowerShell 7 supports them, but use separate commands for portability. Check `$LASTEXITCODE` immediately after every native command. Use terminating errors for cmdlets. On 5.1, `-Encoding UTF8` adds a BOM. For BOM-free UTF-8 use `[IO.File]::WriteAllText($absolutePath, $text, [Text.UTF8Encoding]::new($false))` or PowerShell 7 `-Encoding utf8NoBOM`. Keep encoding process-local. Never edit user or machine profiles.

Apply the kernel shared-main-root anti-leak check too on linked checkouts. Run the Git Pre-Flight baseline and `local/` anti-leak check from the repo root in a dedicated process. For other repositories use the active VCS protocol with the same exit checks.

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

Release the lock in `finally` only after verifying the exact owner token for this acquisition. Remove only the verified owner file with `Remove-Item -LiteralPath $ownerFile -ErrorAction Stop`, then the empty lock directory with `[IO.Directory]::Delete($lockDir, $false)`. Stop on uncertainty. Never recurse.

At Windows Pre-Flight check process integrity/elevation: `High Mandatory Level`
or `TokenOwner == BUILTIN\Administrators` indicates elevated ownership risk versus
`Medium Mandatory Level`. Routine development started elevated MUST emit a cold-start
warning: new files/dirs can be owned by `BUILTIN\Administrators`, causing owner-SID
and Go `privatefile` failures after returning to a normal terminal. Advise against
mixing elevated/non-elevated sessions; record facts in `host_profile` and handoff.

## 2. Subprocess Pipe-Hang Prevention & Host Fixture Cleanup

External CLIs/GUIs/servers: `stdin=DEVNULL`, log files over inherited `PIPE`/
`capture_output=True`; descendants may retain pipes. Bound waits/close handles,
prefer graceful shutdown. `taskkill /T /F` ONLY authorized Host fixtures with proven
PID/start time/tree ownership. Never bypass Job Objects or scan user processes.

Stage 2: register teardown first; each shard has closed input and dedicated stdout/
stderr logs. Drain/stop gracefully; verify exit via recorded handles, no unrelated scans.

## 3. Worktrees, NTFS Junctions, Long Paths & Line Endings

At Pre-Flight check effective `core.longpaths` and prefer a short external workspace root on a local drive. Other tools can have shorter limits than Git. At cold start define line endings in `.gitattributes` and use repo-local `core.autocrlf=false` where authorized and consistent with repo policy. Avoid incidental renormalization.

Use the active mode protocol for junction eligibility and owned cleanup. Never recurse into a junction target.

Reject path traversal via `..`, symlinks, unexpected reparse points or unverified junctions. Preserve private state ownership checks and Windows DACL restrictions including `OWNER RIGHTS`. Never relax permissions to work around a failed check.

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

Never trust `icacls ... /C` `$LASTEXITCODE == 0` alone: files may still report
`Access is denied`. Parse output for `Failed processing 0 files` as well. On
non-elevated cleanup of un-reownable junk, first delete deletable owned contents,
then recreate/rotate via parent permissions; track any retained old dir for GC.
If permissions still block GC, record blocker; do not claim clean closeout or
immediately burden the user with manual admin commands.

Set process-local `TEMP`/`TMP` to short owned run paths; Step 0 checks expanded DB/PG
paths only for active gates. Keep `readonly_dep_dirs`/`python_envs` read-only across
drives: never rebuild, install into or clean them.

Give each Stage 2 shard distinct short `TEMP`/`TMP` and PG17 data and socket directories. Validate expanded path and socket lengths before launch, including generated file names.

## 5. Windows Native Diagnostics

Treat both signatures as diagnostic evidence only. Never skip tests, suppress failures or weaken assertions.

- For `WinError 10054` on loopback, capture TCP reset (RST) evidence with timestamps, endpoint pair, peer logs and shutdown order. Reproduce with one owned client and server.
- For `0xC0000005` (`-1073741819` / `3221225477`), preserve the native crash log, runtime and extension versions, and exit code. Rerun the smallest failing case in isolation with Python `-X faulthandler` and retain the original failure.
