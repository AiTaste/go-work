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
| `agy` | Native `invoke_subagent` when exposed | Fresh read-only subagent review (no dedicated CLI review) | Effort-suffixed model IDs (e.g. `gemini-4-neon-high`) must match `--effort`; never combine a mismatched suffix with `--effort`. `--settings` rejects `"mcpServers": {}`; use `permissions.deny: ["mcp(*)"]`. |
| `opencode` | Task/subagent support when available | Fresh agent configured read-only (no dedicated CLI review) | Enforce read-only agent permissions with `external_directory: 'deny'` (fail closed; never relax by default). OpenCode 2.5.1 cross-worktree access to shared `<main-repo-root>/local/` needs explicit directory allow rules or prompts may time out. Configured MCP entries must be explicitly disabled for native-only execution, verified against installed CLI support; never assume an empty overlay clears inherited servers. |

For OpenCode cross-repo read-only reviews, embed non-sensitive excerpts/hashes inside `cwd` or delegate to an authorized reviewer/Leader; log unverified external refs. Any Mode B shared-directory allow rules require explicit authorization and must not silently relax the read-only external-directory boundary.

## 2. Git-only native isolation

Choose unique session ID (UTC timestamp + random suffix). Resolve shared main root
from git worktree list --porcelain; verify its local/ ignored/untracked before writes.
Native A-01: prove every in-repo candidate/artifact excluded by ALL Host operations
or serialize; external copies still isolate caches/resources and lock shared files.


- **Path & ownership sidecar**: create worktrees at `local/worktrees.native/<session-id>/<track>` on branch `go-work/<session-id>/<track>` (or `go-work/<topic>/<session-id>/<track>`). Never reuse another session's path or branch. Write a sibling sidecar `local/worktrees.native/<session-id>/<track>.owner.json` outside its source tree before dispatch:
  ```json
  { "session_id": "<id>", "track": "<track>", "branch": "go-work/<id>/<track>", "base_sha": "<sha>", "created_at": "<ISO-8601 UTC>" }
  ```
  Record path, sidecar, branch, and base in the handoff. Cross-check sidecar against `git worktree list --porcelain`, checked-out branch, and base ancestry before mutating; mismatch/missing owner → stop, preserve workspace, ask owner/human.
- **Separate local state**: except for the repo-wide Regression Matrix, use topic-keyed `local/` files ([handoff-and-tables.md](./handoff-and-tables.md) §1); include `<session-id>` in `<topic>` if concurrent sessions share a topic.
- **Native discard cleanup** — Require a terminal track, carry over edits/logs/receipts and verify `.owner.json` and worktree identity first. Keep unmerged GO candidates for Host. Never run parallel cleanup during landing.
  - On Windows, before removing a native worktree, unbind each ignored NTFS junction (such as shared `node_modules`) with `cmd /c rmdir "<junction>"` first (quote paths with spaces). Compare each junction’s path, type and target against the owned inventory BEFORE unlinking; afterward verify the link is gone AND the shared target remains intact. Any uncertainty/failure preserves the candidate and `.owner.json` sidecar; never proceed to recursive cleanup.
  - Run `git worktree remove <path> && git branch -D <branch>` for discard (no `--force` on dirty work, preserve/resolve first), then remove the matching sidecar. For merged candidates use `git branch -d <branch>` after the same checks.

### Mode B Native Auto-Gear (native_idle)

Apply kernel Auto-Gear risk/coverage; ALL guards including N2, counts only impact hints.

Public Git cannot detect zero-footprint synchronous reviews. native_idle=idle needs positive exclusive-use premise AND N1–N8 passing; known activity/residue=busy, missing/conflicting/incomplete evidence or unsupported command=unknown. Both fail closed to pipeline.

Never read bridge-private state directories or manifests. Never scan OS processes, never infer liveness from file `mtime` and never automatically remove stale sidecars or locks.

Optional external go-work-native doctor/preflight/with-lock handles mechanics only. Retain manual N1–N8, trust/exclusivity/handoff/both passes/post-verification. No helper grants authority/idleness. Missing helper uses manual checks; conflicting evidence stops.

Run N1–N7 pre-lock and under lock. N8 governs both passes and the entire edit. Pre-lock `idle` permits only the lock attempt. Only under-lock `idle` permits editing.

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

- **N8 Landing lock and recheck** — Require no Host mutex pre-lock. After passing N1–N7, atomically acquire `<main-repo-root>/local/locks/landing-<target-branch-slug>.lock` with unique `owner_token=<token>` per the shared lock protocol and the shared Host lock protocol. Confirm own token matches `owner` and re-run N1–N7 under lock excluding only this lock. Recheck all Auto-Gear guards against the same baseline before editing.

  Hold through edit, full-surface diff, targeted checks and any user-authorized local commit. Verify the same HEAD, branch, index and initial untracked baseline. Review the entire diff including new files for scope, behavior, reversibility, contract and security impact and adequate test coverage and recheck after tests before staging.

  Stage only reviewed paths, never `git add -A`. Verify owner token before releasing. On any unexpected post-edit drift or write, stop, preserve state and report. Never silently retry in another worktree.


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
