# Windows Host Notes

Load only on Windows hosts. Keep machine paths in ignored `local/go-work.json`.

## 1. PowerShell 5.1 & UTF-8 Presets

Windows PowerShell 5.1 forbids `&&` and `||`. PowerShell 7 supports them, but use separate commands for portability. Check `$LASTEXITCODE` immediately after every native command. Use terminating errors for cmdlets. On 5.1, `-Encoding UTF8` adds a BOM. For BOM-free UTF-8 use `[IO.File]::WriteAllText($absolutePath, $text, [Text.UTF8Encoding]::new($false))` or PowerShell 7 `-Encoding utf8NoBOM`. Keep encoding process-local. Never edit user or machine profiles.

Run the Git Pre-Flight baseline and `local/` anti-leak check from the repo root in a dedicated process. For SVN run each command in [vcs-and-mode-b.md](./vcs-and-mode-b.md) §1 separately with the same exit checks.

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

For Mode B merged cleanup, first verify ownership, idle state, clean tree, merged ancestry and sidecar per [vcs-and-mode-b.md](./vcs-and-mode-b.md) §3. Unbind junctions per §3 below. Use the verified integration checkout as `$mainRoot`. Under the landing lock per [host-local.md](./host-local.md) §1, run these commands from outside the candidate and remove the matching sidecar only on success.

```powershell
git -C $mainRoot worktree remove -- $worktree
if ($LASTEXITCODE -ne 0) { throw 'keep branch and sidecar' }
git -C $mainRoot branch -d -- $branch
if ($LASTEXITCODE -ne 0) { throw 'keep sidecar' }
```

Release the lock in `finally` only after verifying the exact owner token for this acquisition. Remove only the verified owner file with `Remove-Item -LiteralPath $ownerFile -ErrorAction Stop`, then the empty lock directory with `[IO.Directory]::Delete($lockDir, $false)`. Stop on uncertainty. Never recurse.

## 2. Subprocess Pipe-Hang Prevention & Host Fixture Cleanup

For external CLIs, GUIs and servers, pass `stdin=DEVNULL` and prefer log-file redirection over `capture_output=True` or `PIPE`. Descendants can keep inherited pipes open after the parent exits. Bound waits and close handles. Prefer graceful shutdown. Restrict `taskkill /T /F` to positively identified, authorized Host-owned test fixtures only. Verify the recorded PID, start time and tree ownership before use. Never bypass bridge Job Objects or scan arbitrary user processes.

For Stage 2 launch each shard with closed input (`stdin=DEVNULL`) and redirect stdout and stderr to dedicated logs. Register teardown first, drain and stop owned services gracefully, then verify exit via recorded handles without scanning unrelated processes.

## 3. Worktrees, NTFS Junctions, Long Paths & Line Endings

At Pre-Flight check effective `core.longpaths` and prefer a short external `AI_BRIDGE_WORKTREE_ROOT` on a local drive. Other tools can have shorter limits than Git. At cold start define line endings in `.gitattributes` and use repo-local `core.autocrlf=false` where authorized and consistent with repo policy. Avoid incidental renormalization.

Mode A (>= v1.13.0) supports verified, ignored NTFS directory junctions to local-drive directories. Fail closed on volume mount points, UNC targets, directory symlinks, nested complex `pnpm` layouts, read-only junctions or uncertain identity. Leave bridge cleanup to the bridge. In Mode B verify each junction's path, type and target against the owned inventory before `cmd /c rmdir <junction>`. Quote the path, check `$LASTEXITCODE` and confirm the link is gone and the target intact before worktree removal. Never recurse into the target.

Reject path traversal via `..`, symlinks, unexpected reparse points or unverified junctions. Preserve private state ownership checks and Windows DACL restrictions including `OWNER RIGHTS`. Never relax permissions to work around a failed check.

## 4. Dual-Drive Caches & Consumer-Appropriate Path Passing

Use argv arrays for native tools. For `PYTEST_ADDOPTS`, JSON or regex consumers, use forward slashes where accepted and quote or escape for that parser. Never apply blanket slash conversion or blindly strip `\\?\`.

Use the advisory `host_profile.cache_and_temp_root` on a writable drive for per-run scratch space and redirected caches. Set process-local `TEMP` and `TMP` to a short owned directory and check expanded DB/PG paths at Step 0 only for gates that use them. Keep `readonly_dep_dirs` and `python_envs` read-only, even across drives. Never rebuild, install into or clean them.

Give each Stage 2 shard distinct short `TEMP`/`TMP` and PG17 data and socket directories. Validate expanded path and socket lengths before launch, including generated file names.

## 5. Windows Native Diagnostics

Treat both signatures as diagnostic evidence only. Never skip tests, suppress failures or weaken assertions.

- For `WinError 10054` on loopback, capture TCP reset (RST) evidence with timestamps, endpoint pair, peer logs and shutdown order. Reproduce with one owned client and server.
- For `0xC0000005` (`-1073741819` / `3221225477`), preserve the native crash log, runtime and extension versions, and exit code. Rerun the smallest failing case in isolation with Python `-X faulthandler` and retain the original failure.
