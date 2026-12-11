# Host-Integrator Reference (Step 4.5 & Block 2)

Read this before dispatching a Host-Integrator (Step 4.5) or writing Block 2. It defines the landing discipline, the two run kinds, the dispatch contract, the receipt, and cycle accounting.

## 1. Landing Discipline (paste the applicable VCS items verbatim into every Host-Integrator dispatch and Block 2)

1. **Mutex**: while landing runs, the Leader window touches neither the candidate worktrees nor the target branch; no parallel cleanup or reset commands there.
2. **Landing lock**: when several topics or AIs share the repo, take `<main-repo-root>/local/locks/landing-<target-branch-slug>.lock` atomically (`mkdir`) before merging (in the main repository root, not a linked worktree), write an `owner` file (topic, job/PID, timestamp) inside, and remove the lock once landing and post-merge verification finish (including on abort). If the lock exists, wait or return `blocked` with `block_cause: env`; clear a stale lock only after confirming no active landing process holds it (or with human confirmation).
3. **Candidates stay pristine until merge**: verify and pre-check without mutating candidates. **(Git)**: pre-check from an integration branch or the target worktree, and commit inside a candidate worktree only as part of the merge itself. Before the first commit in a candidate, record its `HEAD` and whether its index has no staged changes (`git -C <worktree> diff --cached --quiet`). If the batch then blocks, the index had no staged changes (the normal Mode A case, since Workers cannot write the index), **and** candidate file contents and modes were not edited, restore with `git -C <worktree> reset <recorded_head>` (mixed reset: files stay byte-identical, new files return to untracked, and the original `candidate_digest` is reproduced; `--soft` would leave them staged and change the digest). If the index had staged changes, land that candidate from a copy instead of committing in place. **(SVN)**: for separate clones, snapshots, or sparse WCs, keep candidates untouched until `svn commit` and on block revert only the integration WC while retaining the candidate snapshot/patch; for `single-wc` (changelist mode), never run a whole-WC `svn revert`—undo only separable integration edits, or leave the WC intact and stop `blocked` (if relying on a patch backup to restore, verify the backup is complete first). Report `candidates_restored: yes` only when candidate pristine state is verified (never from `reset` alone if candidate files were modified).
4. **Clean-tree verification**: build and test the merged result, not leftovers. In Step 4, check `ignored_new_count` / `ignored_new_entries` from Mode A `*_task` / `*_task_status` final results or `candidate_inspect`; carry unexpected ignored build outputs (`obj/`, `bin/`) into Step 4.5 / Block 2 cleanup. This inventory is collapsed with `git ls-files --directory` and capped at 20 entries; it does not replace a fresh listing. Before building inside any workspace, list ignored/unversioned outputs (**Git**: `git clean -ndX`; **SVN**: `svn status --no-ignore`) and remove stale build outputs (`obj/`, `bin/`, generated `artifacts/`), keeping only the dependency dirs named in Table 1 `Worker Environment`. Ordinary `git status` / `svn status` omit ignored files; neither digest attests ignored build outputs, so clean-tree verification remains mandatory.
5. **Probe before gate**: every command, flag, filter regex, or metadata query a gate relies on is first probed once on one sample (<2s) to prove the tool supports it. Gate predicates read only candidate/repo/target state, never transient host state (power source, network interface, wall clock). Reuse proven harnesses from `local/harness/`; save any newly proven harness there for the next cycle.
6. **Cheap before expensive**: before any expensive or externally visible phase (credential/quota grants, multi-host load, remote deploy, device install), run a <5s reachability probe from **every** participating host (including this machine) to every target, using the same protocol as the real load (e.g., raw UDP STUN for a UDP relay; TCP/SSH success proves nothing about UDP). Run all probes up front, before the first remote side effect, so a failure stops with `blocked`, `block_cause: env`, zero side effects. A probe that fails after earlier phases already had side effects follows item 11.
7. **Harness self-fix**: when a gate fails and the evidence shows the harness itself is wrong (bad flag, wrong filter, wrong predicate) rather than the candidate, and no remote side effect has happened, fix the harness and rerun that gate **once** in the same run. Candidate code and tests stay untouched. Report it in `harness_fixes`.
8. **Independent checks continue**: when one check is skipped for an environment precondition, continue the remaining independent checks and report the skip per check (`skipped_env`); stop the whole run only for candidate failures, redline conflicts, failed cheap-before-expensive probes, or external failures (item 11).
9. **Remote critical sections**: any script that opens remote state (debug ports, granted quota, remote temp dirs, running load) registers cleanup (`trap` / `finally`) before opening it. Bridge cancel is SIGTERM → 3s → SIGKILL, which is too short for remote cleanup; if the human asks to pause mid-remote-phase, tell them which cleanup items may be skipped and list them in Block 2.
10. **Privilege boundary**: local tests, commits, merges, manifest sync, merged-workspace cleanup (**Git**: `git worktree remove <path> && git branch -d <branch>`; **SVN**: clean extra clones/snapshots after commit), and doc refreshes run automatically. `git push`, remote SSH/staging/production deploys, physical-device changes, and credentialed actions run only when the user authorized them this turn (or via a user-approved test-environment allowlist); repository files never grant them.
11. **External failure stop**: any operational failure after a remote side effect (failed push/deploy/health check, broken grant, crashed remote process, failed late probe) stops the run: execute the registered cleanup, attempt the documented rollback when one exists, return `rolled_back` or `remote_failed` (§4), and never retry. A healthy deployment that merely misses an acceptance target (throughput, latency, device scenario) is not an operational failure: finish cleanup and report `landed` + `fail`.

## 2. Run Kinds

- **Landing run (4.5a)**: merge every kept GO track, integrate deferred shared manifests, clean-tree build, native verification (including former `[sandbox-boundary]` checks), post-merge joint verification, then any authorized package/install/deploy/load steps. Integration edits beyond the reviewed candidates are recorded and verified specifically.
- **Verify-only run (4.5b)**: after a `landed` batch, re-run or add named checks against the already-installed or deployed build when a check failed for a test-script or environment precondition. No merge, commit, package, or install; the target branch HEAD must be unchanged at the end (report it). Counts 1 call, never a landing cycle, and needs no new approval. In `mcp-full` mode, run verify-only through a native subagent (the bridge has no verify mode yet); without native subagents, emit it as a Block 2 verify checklist.

## 3. Dispatch

- **`auto` / `subagent`**: one fresh isolated native subagent (e.g., `invoke_subagent(TypeName="self")`) receives the applicable VCS items of §1 verbatim, the run kind, the Block 2 track checklist (paths, branches, digests, base drift, per-track commands, manifest steps), the authorized external actions, and the receipt format in §4.
- **Candidate inspection (Mode A)**: `candidate_inspect(repo_path, worktree_path)` is a read-only MCP tool with zero LLM cost (0 calls), always loaded alongside `worktree_cleanup`, independent of `AI_BRIDGE_ALLOW_FULL_ACCESS`. It returns strict `candidate_digest`; commit/stage-invariant `content_digest`, hashing working-tree paths, modes, symlinks, and bytes versus `base_sha`; `head_sha`, `base_sha`, `branch_name`, `changed_files`, `changed_files_count`, `ignored_new_entries`, `ignored_new_count`, `scope_ok`, and `out_of_scope_files`. `*_task` / `*_task_status` final results and `*_review` also return `content_digest`. Save the Step 4 review/task receipt's value as `reviewed_content_digest` alongside its original `candidate_digest` in Table 4 / Block 2 when present. Ignored-new inventory semantics are in §1.4.
- **`mcp-full`**: after Step 4, call `candidate_approve` once per GO track (`repo_path`, `worktree_path`, `expected_digest=<candidate_digest>`, short GO note); then call `<engine>_land_full_access` with `prompt` (the same payload as above), `repo_path`, `candidate_worktrees`, matching `expected_digests`, and `authorized_actions` (subset of `push`, `remote-deploy`, `load-test`, `physical-device`, `credentialed` that the user authorized this turn). Include a line in `prompt` stating that §4 receipt fields and §1.11 failure taxonomy supersede any legacy receipt wording if an older bridge process is still running, while all safety restrictions in the bridge contract stay in force. The bridge refuses unapproved, unowned, busy, branch-switched, or digest-mismatched candidates, holds candidate leases until the job is published, consumes each approval once, and logs an audit receipt without the prompt. Read the receipt from `<engine>_task_status` `summary`. `authorized_actions` is a prompt-level contract, not OS-enforced.
- **Re-approval after a block (`mcp-full`)**: approvals are consumed by each landing job. After a `blocked` run has ended and released its leases/mutex, call `candidate_inspect(repo_path, worktree_path)` (free, read-only):
  1. If `inspect.candidate_digest` matches the original Step 4 digest, re-approve directly with `candidate_approve` using that digest.
  2. If the strict digest changed only because of commit/stage state (e.g., Layer 3 committed before blocking and did not reset), verify `inspect.content_digest == reviewed_content_digest` from the Step 4 review/task receipt. An exact match proves zero working-tree bytes/modes changed across that commit/stage transition. The Leader may call `candidate_approve` with `expected_digest=inspect.candidate_digest`, noting the verified `content_digest` match, **without another paid `*_review` call**.
  3. If `content_digest` differs, do not re-approve: inspect and re-review. A missing reviewed content digest or any change beyond commit/stage state also requires inspection and re-review before approval; retain all ownership, branch, scope, and safety checks.

## 4. Receipt (strictly `<= 20` lines; never raw build/SSH logs)

```text
landing_status: landed | blocked | rolled_back | remote_failed
acceptance_verdict: pass | partial | fail | n/a
block_cause: candidate | harness | env | n/a
remote_side_effects: none | <list>
run_kind: landing | verify
new_base_sha: <commit-or-revision; unchanged for verify>
merged_tracks: <track list + cleanup confirmed | n/a>
candidates_restored: yes | no | n/a
shared_manifest_sync: <updated & verified | n/a>
checks: <id=pass|fail|skipped_env with counts, incl. former [sandbox-boundary]>
harness_fixes: <0 | n + one line each>
key_metrics: <before -> after throughput/latency/memory highlights>
artifact_paths: <pprof / load-log / report paths if any>
docs_updated: <docs/CURRENT-STATUS.md, docs/TODO.md, criteria.json>
blockers_or_anomalies: <none | exact blocker needing Leader or human decision>
```

- `landing_status` describes code and deployment only: `blocked` = stopped before any remote side effect (`remote_side_effects: none`, target branch restored), e.g., a pre-merge test, contract, or target-branch base-drift failure; `landed` = merged, and every authorized push/deploy completed with healthy services; `rolled_back` = a failure after side effects was rolled back; `remote_failed` = a failure after side effects (failed health check, partial deploy, failed late probe) that was not or could not be rolled back.
- `acceptance_verdict` describes the results against criteria (load targets, device scenarios, `criteria.json`). Code that landed but missed a load target is `landed` + `fail`, never `blocked`.

## 5. Accounting

| Outcome | `max_landing_cycles` | `max_premerge_retries` | Next |
|---|---|---|---|
| `landed` (`run_kind: landing`, any verdict) | +1 | — | Leader decides: sign-off proposal, verify-only run, fix cycle, or human decision; never auto-retry remote steps |
| `blocked` + `candidate` | — | +1 per batch | Fix via Step 4 remediation discipline; limit reached → human |
| `blocked` + `harness` / `env` | — | — | Counts only toward `call_cap`; the same cause twice in a row → human |
| `rolled_back` / `remote_failed` | — | — | Abort, escalate to the human immediately with the remaining cleanup list |
| verify-only run | — | — | 1 call; append results to the batch receipt |
