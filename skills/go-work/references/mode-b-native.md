# Mode B — Native Execution

## 1. Generic native execution and CLI capability matrix


Use installed capabilities only. Without subagents use sequential owned Worker
sessions; none available means pause/handoff. Record actual review model, effort,
coverage and elapsed time. Self-check never independent review; unavailable fresh
qualified reviewer follows cold outage tree.

| CLI | Native subagents | Native review | Flag notes |
|---|---|---|---|
| `codex` | Native agent tools when enabled | `codex review` or fresh read-only review agent | Bind to fixed base and include untracked files explicitly. Wrappers/temp MCP configs must pass `-c mcp_servers={}` before overrides to avoid merging `~/.codex/config.toml`. |
| `claude` | Agent/subagent tool when available | Fresh read-only review subagent (do not assume `claude review`) | Disable inherited MCP with `--strict-mcp-config` and no configured servers. Put `--` before prompt when using `--allowedTools`: `claude --allowedTools ... -- <prompt>`. |
| `agy` | Native `invoke_subagent` when exposed | Fresh read-only subagent (no CLI review) | Trusted repos only (unsealed hooks). Effort-suffixed model IDs (e.g. `gemini-4-neon-high`) must match `--effort`; never mismatch them. `--settings` rejects `"mcpServers": {}`; use `permissions.deny: ["mcp(*)"]`. |
| `opencode` | Task/subagent support when available | Fresh agent configured read-only (no dedicated CLI review) | Enforce read-only agent permissions with `external_directory: 'deny'` (fail closed; never relax by default). OpenCode 2.5.1 cross-worktree access to shared `<main-repo-root>/local/` needs explicit directory allow rules or prompts may time out. Configured MCP entries must be explicitly disabled for native-only execution, verified against installed CLI support; never assume an empty overlay clears inherited servers. |

For OpenCode cross-repo read-only reviews, embed non-sensitive excerpts/hashes inside `cwd` or delegate to an authorized reviewer/Leader; log unverified external refs. Any Mode B shared-directory allow rules require explicit authorization and must not silently relax the read-only external-directory boundary.

## 2. Git-only native isolation

Choose unique session ID (UTC timestamp + random suffix). Resolve shared main root
from git worktree list --porcelain; verify its local/ ignored/untracked before writes.
Native A-01: prove every in-repo candidate/artifact excluded by ALL Host operations
or serialize; external copies still isolate caches/resources and lock shared files.


- **Path & ownership sidecar** — Use `local/worktrees.native/<session-id>/<track>`
  on `go-work/<session-id>/<track>` or `go-work/<topic>/<session-id>/<track>`.
  Never reuse another session's path/branch. Before dispatch write sibling
  `local/worktrees.native/<session-id>/<track>.owner.json` outside source.
  ```json
  { "session_id": "<id>", "track": "<track>", "branch": "go-work/<id>/<track>", "base_sha": "<sha>", "created_at": "<ISO-8601 UTC>" }
  ```
  Log path, sidecar, branch and base in handoff. Before mutation verify sidecar
  against `git worktree list --porcelain`, branch and base ancestry. Missing owner
  or mismatch → stop, preserve, ask owner/human.
- **Separate local state** — Except repo Regression Matrix, key `local/` files by
  topic ([handoff-and-tables.md](./handoff-and-tables.md) §1). Concurrent sessions
  sharing topics include `<session-id>` in `<topic>`.
- **Native discard cleanup** — Require terminal track, edits/logs/receipts carried
  over and verified `.owner.json` and worktree identity. Keep unmerged GO candidates
  for Host. No parallel cleanup during landing.
  - Before Windows removal, verify each ignored NTFS junction's path/type/target against
    owned inventory. Unlink via `cmd /c rmdir "<junction>"` (quote spaces).
    Prove link gone and shared target intact. On doubt/failure preserve candidate
    and sidecar, never recurse.
  - Resolve/preserve dirty work first, no `--force`. Run
    `git worktree remove <path> && git branch -D <branch>`, then remove matching
    sidecar. For merged work use `git branch -d <branch>` after identical checks.

### Standalone Direct Edit (native_idle)

Leader never edits native candidates. Only the kernel's standalone Direct Edit
may touch the idle main target. Apply ALL guards including N2.

Public Git misses zero-footprint synchronous reviews. `native_idle=idle` requires
positive proof of exclusive use AND N1–N8 passing. Activity/residue means busy, missing/conflicting/incomplete
evidence or unsupported commands mean unknown. Both require pipeline.

Never read bridge-private state or manifests, scan OS processes or infer liveness
from `mtime`. Never auto-remove sidecars or manual locks. Sole stale-lock exception:
the optional `native.py` helper (`go-work-native`) may recover only its own
`native-v2` lock after verifying the process tree is dead. A clean checkout allows
auto-reap via persistent `recover-<hash>.lock`. A dirty checkout after a crash
requires explicit user approval and `unlock-stale --token <hex64> --user-authorized`.

Helper commands `doctor`, `preflight` and `with-lock` grant no authority or idleness. Keep
manual N1–N8, trust/exclusivity, handoff and post-verification even with helper.
If absent proceed manually. Conflicts stop.

Run N1–N7 before and under lock. N8 spans both passes and edit. Pre-lock `idle`
permits only locking, under-lock `idle` permits editing.

#### N1–N2 · Confirm trust and exclusive use

- **N1 Trust and scope** — Require a trusted native Git main checkout with local write permission. Non-main checkouts stay on the full pipeline.
- **N2 Exclusive use** — Outside Auto Mode require host-provided exclusive workspace allocation or explicit user confirmation this session that no other AI/bridge session concurrently uses this checkout or repo. Explain this condition in `"ask"` Option 1 so selecting it confirms exclusivity in-band. Before the pre-lock check, `"auto"` without an established premise falls back to `"ask"`. Plain write permission, `mode: "native"` or `mcp_bridge: "none"` alone NEVER proves exclusivity.
  - Auto Mode requires host-provided exclusive workspace allocation before the pre-lock check. `/go-work auto` never implies exclusive use. Even explicit user confirmation alone is insufficient. Without allocation fail closed to Step 1 and the full isolated pipeline.

#### N3–N7 · Check the checkout, local files and outstanding work

- **N3 Identity and cleanliness** — Verify `git rev-parse --show-toplevel`, `git symbolic-ref --quiet HEAD`, `git rev-parse --verify HEAD` and `git worktree list --porcelain -z` agree on the registered main checkout on the exact target branch and commit. Reject candidate checkouts and detached or unborn HEAD. Check for unsafe Git filter, diff or merge driver configuration by key presence. Fail closed on unsafe or incomplete results.

  Run ALL N3–N7 checks from verified main root via git -C, never nested invocation scope. Both passes parse `git -C <main-repo-root> ls-files -v -z`. Reject `assume-unchanged` or `skip-worktree` flags (any lowercase tag or `S`/`s`). Return `unknown` if either flag is present, the command fails or its output is unreadable.

  Parse `git -C <main-repo-root> status --porcelain=v2 -z --untracked-files=all --ignore-submodules=none`. Reject unmerged index entries. Resolve worktree state paths via `git -C <main-repo-root> rev-parse --git-path` (never assume `.git` is a directory). Reject in-progress merge, rebase, cherry-pick, revert, bisect or am (`MERGE_HEAD`, `rebase-merge`, `rebase-apply`, `CHERRY_PICK_HEAD`, `REVERT_HEAD`, `sequencer`, `BISECT_START`).

  Tracked/index clean; never stash/reset/clean/auto-commit user work. Record branch/HEAD/index tree pre-lock. Baseline untracked paths allowed ONLY proven unrelated to edits/generators/formatters/discovery/config; record paths, never read/stage. Uncertainty→pipeline.
- **N4 Anti-leak** — From `<main-repo-root>`, verify `local/` is ignored and untracked per the kernel Git baseline (`git -C <main-repo-root> check-ignore -q local/` and empty `git -C <main-repo-root> ls-files local/`) before any lock or handoff write.
- **N5 Native residue** — Cross-check `git worktree list --porcelain -z`, `local/worktrees.native/`, sibling `.owner.json` sidecars and `refs/heads/go-work`. Active, unmerged or uncleaned candidates mean `busy`. A missing, mismatched or orphan sidecar or directory means `unknown`.
- **N6 Handoff veto** — Inspect all active handoffs. Unsettled tracks, unmerged candidates or pending Host receipts block direct editing. Absence never proves idle.
- **N7 Mixed mode and bridge residue** — If config requires MCP (`mode == "mcp"` or `mcp_bridge != "none"`) and tools are unavailable or an outage forced fallback, return `unknown`. Never bypass the cold outage tree. `direct_edit_inhibited=true` or frozen prior-origin candidates always return `unknown`.

  Run the literal ref check with quoted patterns to prevent shell expansion. Any match means `busy`. Any command error or warning affecting completeness means `unknown`.

  ```text
  git for-each-ref --format='%(refname)' 'refs/heads/ai-bridge' 'refs/heads/ai-bridge-*' 'refs/heads/ai-bridge-*/**' 'refs/ai-bridge-snap' 'refs/heads/go-work'
  ```

  Inspect `git worktree list --porcelain -z` for candidate basename `ai-bridge-*` or branch `refs/heads/ai-bridge/*` or `refs/heads/ai-bridge-*`. Match only the basename or branch, never arbitrary ancestor directory names. A match or non-empty `local/worktrees.noindex/` means `busy`. Incomplete inspection means `unknown`.

#### N8 · Lock, repeat the checks and verify the edit

- **N8 Landing lock and recheck** — Require no Host mutex pre-lock. After N1–N7
  pass, atomically acquire `<main-repo-root>/local/locks/landing-<target-branch-slug>.lock`
  with unique `owner_token=<token>` per shared Host protocol. Match token to
  `owner`, repeat N1–N7 excluding only this lock. Recheck ALL Direct Edit guards
  against same baseline before edits.

  Hold through edit, full diff, targeted checks and any user-authorized local commit.
  Verify HEAD/branch/index and initial untracked baseline. Review full diff including
  new files for scope, behavior, reversibility, contract/security impact and test
  coverage. Recheck after tests before staging.

  Stage only reviewed paths, never `git add -A`. Verify token before release.
  Unexpected post-edit drift/write → stop, preserve and report. Never silently
  retry elsewhere.

### Rolling landing and Windows cleanup

Native worktrees support rolling dispatch on verified bases. Apply shared A-01, baseline advancement, review and target locking. `go-work-native with-lock` is forbidden for rolling landing because it rejects candidate residue.

Merged cleanup: under target lock prove owner/idle/clean/merged ancestry; use
`git worktree remove <path> && git branch -d <branch>`, sidecar only after success.
Windows junction unlink proof follows discard rule above. From outside candidate:

```powershell
git -C "$mainRoot" worktree remove -- "$worktree"
if ($LASTEXITCODE -ne 0) { throw 'keep branch and sidecar' }
git -C "$mainRoot" branch -d -- "$branch"
if ($LASTEXITCODE -ne 0) { throw 'keep sidecar' }
```
