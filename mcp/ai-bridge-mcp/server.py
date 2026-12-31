#!/usr/bin/env python3
"""Pure stdio JSON-RPC 2.0 MCP bridge for multi-engine local coding agents.

Supports: codex, agy, claude (Claude Code), opencode, deepseek (DeepSeek Harness).
Zero third-party dependencies (Python 3.9+ standard library only).
"""
import argparse
import json
import math
import os
import re
import signal
import sys
import threading
import time
import jobs
import platform_compat as pc
import runner
import worktree

VERSIONS = ('2025-11-25', '2025-06-18', '2025-03-26', '2024-11-05')
MAX_FRAME = 1024 * 1024
CONTRACT = ('Local isolated bridge task. Never git push, access remote SSH/hosts, start a non-loopback network listener, '
            'modify system or proxy services, read credentials, or modify another worktree. Do not invoke other AI tools, '
            'spawn agents, or use MCP bridges. Only write tasks may bind loopback sockets for local tests; '
            'close test sockets when done. Read-only requests must not edit files or start listeners. ')
_LEGACY_REVIEW_FINDINGS_V200 = (
    'For every blocking P0/P1 include location, violated invariant, introduced_or_preexisting, '
    'production_reachability (cover real CLI, install/upgrade, test gates, CI, Windows and crash recovery), '
    'concrete_failure_mode and disposition (confirmed | needs_evidence | dismissed). '
    'Mark insufficient evidence needs_evidence, never downgrade it to P2. Confirmed blockers or unresolved '
    'needs_evidence require NO-GO. End with exactly one standalone verdict line: GATE: GO or GATE: NO-GO.')
LEGACY_REVIEW_CONTRACTS = (
    'Bridge primary review. Perform a static full-scope review of all changes from the original baseline, '
    'including new files, affected contracts, consumers and tests. ' + _LEGACY_REVIEW_FINDINGS_V200,
    'Bridge primary review. Perform a static full-scope review of all changes from the original baseline, '
    'including new files, affected contracts, consumers and tests. ' + _LEGACY_REVIEW_FINDINGS_V200
    + ' Exhaust closely related sibling paths and variants of each confirmed defect in this pass, before follow-up.',
    'Bridge delta review. Perform a focused static delta review. Verify prior blocker closures, incremental '
    'impact and new regressions. Do not reopen unchanged settled contracts without new concrete evidence '
    'of a reachable blocker. Do not make contradictory demands. ' + _LEGACY_REVIEW_FINDINGS_V200,
)
_REVIEW_FINDINGS = (
    'Assign each blocking P0/P1 a unique finding ID and establish all four elements: supported input or '
    'actual threat model, realistic reachable execution path under real platform capabilities, violated '
    'contract or invariant, and material observable consequence (location, introduced_or_preexisting, '
    'production_reachability, concrete_failure_mode, disposition: confirmed | needs_evidence | dismissed). '
    'Classify low-probability theoretical edge cases, synthetic stunts outside the component threat model, '
    'impossible platform assumptions, disproportionate defensive complexity, and runtime/browser checks '
    'outside static review as non-blocking P2, never P1 or NO-GO. Use needs_evidence to block only when '
    'naming the specific missing fact, decisive check, and a realistic core security, data-loss or contract '
    'failure path, never speculative doubts or unavailable runtime tests. On NO-GO emit one standalone '
    'summary line immediately before the verdict: BLOCKERS: P0=<n>, P1=<m>, NEEDS_EVIDENCE=<k> [p1_id1, p1_id2] '
    '(listing all m confirmed blocking P1 IDs in brackets, or [] when m is 0). End with exactly one '
    'standalone verdict line: GATE: GO or GATE: NO-GO.')
REVIEW_PRIMARY_CONTRACT = (
    'Bridge primary review. Perform a static full-scope review of all changes from the original baseline, '
    'including new files, affected contracts, consumers and tests. ' + _REVIEW_FINDINGS
    + ' Exhaust closely related sibling paths and variants of each confirmed real defect in this pass, before follow-up.')
REVIEW_DELTA_CONTRACT = (
    'Bridge delta review. Perform a focused static delta review. Verify prior blocker closures and direct, '
    'realistic regressions attributable to the cumulative delta. Do not reopen unchanged settled contracts '
    'or frozen dismissed non-goals without new concrete evidence of a realistic reachable blocker. Do not '
    'promote P2 polish or synthetic edge cases on defensive patches into blockers. ' + _REVIEW_FINDINGS)
RECEIPT_FIELDS = ('landing_status', 'acceptance_verdict', 'block_cause', 'remote_side_effects', 'run_kind',
                  'new_base_sha', 'merged_tracks', 'candidates_restored', 'shared_manifest_sync', 'checks',
                  'harness_fixes', 'key_metrics', 'artifact_paths', 'harness_source', 'docs_updated',
                  'blockers_or_anomalies')
RECEIPT_OPTIONAL_FIELDS = ('shared_manifest_sync', 'harness_fixes', 'key_metrics', 'artifact_paths',
                           'harness_source', 'docs_updated')
RECEIPT_CONTRACT = ('Finish with one structured receipt block, fenced or unfenced (one field: value per line, '
                    'up to 80 lines and 16 KiB, no conflicting duplicate keys). Core fields are required and '
                    'semantically validated. Use landing_status landed/blocked/rolled_back/remote_failed, '
                    'acceptance_verdict pass/partial/fail/n/a, block_cause candidate/harness/env/n/a, '
                    'run_kind landing/verify, candidates_restored yes/no/n/a. A landing_status of blocked forbids '
                    'acceptance_verdict: pass and requires block_cause candidate/harness/env. Verify allows only landed or '
                    'blocked and requires merged_tracks: n/a and candidates_restored: n/a. Both verify and blocked require '
                    'remote_side_effects: none. Never report pass for rolled_back or remote_failed. '
                    'Use only these 16 canonical fields: ' + ', '.join(RECEIPT_FIELDS)
                    + '. You may omit these metadata fields when inapplicable: ' + ', '.join(RECEIPT_OPTIONAL_FIELDS)
                    + '. Add missing_authorization only to report missing grants. Unknown or custom top-level keys '
                    'can split, supersede or contaminate the parsed receipt and cause receipt_valid: false. '
                    'Put extra diagnostics before the final receipt block and avoid receipt-like key: value lines there.')
ACTION_CONTRACT = ('Perform only external actions explicitly granted by the user this turn in authorized_actions '
                   'below. This prompt contract has no OS enforcement. Before expensive work, preflight all needed '
                   'actions, including any omitted from required_actions. If a grant is missing, stop and report '
                   'landing_status: blocked, remote_side_effects: none and missing_authorization with the missing '
                   'actions. Requirements never grant permission. The remote-read and credentialed grants are '
                   'independent. Clients using required_actions must declare and obtain both for authenticated '
                   'remote reads. ')
HOST_LOCAL_CONTRACT = (
    'For local-only runs (authorized_actions: []), honor explicit user prohibitions. No remote hosts, real '
    'repository remotes or credential access. You may use owned disposable temp-directory fixtures (including bare Git '
    'repos targeting only temp paths) and ephemeral loopback endpoints (127.0.0.1 or ::1) in a clean child environment. Keep these '
    'outside the target repository for verify. For loopback tests, clear or isolate inherited proxy variables '
    'only in the test subprocess to preserve outer CLI API connectivity. Close fixtures and sockets before completion. '
    'Read-only observation of explicitly targeted local application, loopback or IPC state is allowed '
    'when demonstrably local. '
    'Do not probe, discover or connect to external LAN hosts or devices, including through multicast, mDNS or '
    'link-local discovery. Do not use remote-read to authorize external LAN device discovery. '
    'Permit canonical repository local unit/integration tests whose libraries open ephemeral loopback or default '
    'in-process local test sockets, such as WebRTC/ICE QueryOnly mDNS, without targeting external LAN peers or remote hosts. '
    'Mark only tests requiring real external LAN peers/devices skipped_env in local-only mcp-full. '
    'Within the authorized boundary, never wrap canonical local tests in ad-hoc network sandboxes such as '
    'sandbox-exec profiles that break permitted local tests. '
    'Explicitly requested local PTY/UI test subjects are allowed only without external access, credentials '
    'or delegated AI work. Verify must leave HEAD, the index and tracked files unchanged. '
    'In all runs, never delegate coding, review or task work to other AI agents or invoke MCP bridges recursively '
    '(AI_BRIDGE_DEPTH=1). Never read or mutate private bridge state files under AI_BRIDGE_DEPTH=1, except writing '
    'lowercase stage and integer progress 0..100 to the assigned AI_BRIDGE_PROGRESS_FILE and reading whether '
    'AI_BRIDGE_PAUSE_FILE exists without modifying it. Report structured progress at major gate transitions, '
    'long-suite progress units and recovery, and honor AI_BRIDGE_PAUSE_FILE at safe boundaries. Never print, copy, '
    'or exfiltrate secrets or credentials, and never use credentials outside explicit credentialed authorization. '
    'minimal_env sets TERM=dumb and derives POSIX USER and LOGNAME from the OS UID when available. Default optional '
    'variables before set -u. Never clear or empty global HOME to mask Host failures. Canonical repository scripts '
    'may isolate HOME for test children or read-only checks. Prefer canonical repository gate and test entry points '
    'over ad-hoc disposable wrappers or stdout/JSON parsers. Before any remote side effect, if a harness bug breaks '
    'your own disposable wrapper, preserve its first failure log and note the defect; if an independent product '
    'failure already blocks the run, stop without rerunning passed full suites and report blocked with '
    'block_cause: candidate after minimal confirmation and restoration; otherwise fix only that wrapper once in '
    'place and rerun the affected scope including any potentially polluted passes. ')
_FIRST_FAILURE = (
    'On any failure, block or partial gap, start the summary with a concise sanitized first-failure excerpt '
    'so it survives compaction. Include gate or suite ID, failing test or operation, expected vs observed, '
    'classification and restoration status. Exclude secrets and raw credential streams. ')
LAND_CONTRACT = ('FULL-ACCESS HOST LANDING (NO SANDBOX, operator opt-in). ' + ACTION_CONTRACT + HOST_LOCAL_CONTRACT +
                 'Use native Git to verify the worktree path, branch, base ancestry and HEAD of each candidate '
                 'against the listing before merging. Do not recreate internal bridge digests. The bridge verifies them. '
                 'Before merging or running heavy tests, run a fast Step 0 environment pre-check under lock. '
                 'Always verify checkout ownership, main tree status, clean tracked files, target branch/HEAD '
                 'integrity and isolation boundaries. Preserve local/ and artifacts/. Check Python/venv, Git hooks, '
                 'caches/build outputs or DB/PG only when active gates depend on them. Fail fast with '
                 'landing_status: blocked and block_cause: env if any check fails. '
                 'Land only the listed candidates into the target branch. To support auto_cleanup_merged, '
                 'merge the exact approved tip of each clean committed candidate. '
                 'For reviewed uncommitted edits at base_sha with an initially clean index and proven rollback, '
                 'commit only reviewed paths and content on the candidate branch at merge time under the managed lock. '
                 'Verify the tree, parent and content, then merge --no-ff. For all other uncommitted edits, including '
                 'mixed committed and uncommitted changes or uncertain rollback, land from an integration copy and '
                 'preserve the original candidate. Make no other candidate changes. Resolve conflicts in the target '
                 'and report every integration edit. '
                 'Update deferred shared manifests and run post-merge joint verification: execute eligible safe fast '
                 'checks (prior known failures, changed packages, direct consumers and contract checks; keep '
                 'exclusive-resource suites in Stage 3) before full heavy suites, and stop dispatching '
                 'remaining heavy suites once an independent non-baseline, non-flake product blocker is confirmed, '
                 'draining in-flight work before restoring state. Keep required platform build-compatibility checks and '
                 'gated rendering regressions in landing, and build release packages, archives and signatures separately '
                 'after landing_status: landed from the verified commit. Leave bridge worktrees '
                 'for managed cleanup or Leader worktree_cleanup(..., merged_only=True) after landing_status: landed '
                 'at AI_BRIDGE_DEPTH=0 under a reacquired landing lock. Remove only clean, already-merged non-bridge worktrees '
                 'via git worktree remove plus git branch -d. Check explicit grants for pushes, remote reads and deploys, load tests, '
                 'physical-device changes and credentialed operations. '
                 'If a pre-merge or landing gate fails before any remote side effect, stop with '
                 'landing_status: blocked (remote_side_effects: none), restore the target branch and candidate state, '
                 'and report block_cause (candidate | harness | env). On an operational failure after remote side '
                 'effects, run cleanup, roll back when possible, and report landing_status: rolled_back or '
                 'remote_failed. Whether local or remote, once code has landed cleanly with healthy services, a missed '
                 'acceptance target (load, latency, device scenario) is landing_status: landed with '
                 'acceptance_verdict: fail (never blocked or rolled_back). ' + _FIRST_FAILURE + RECEIPT_CONTRACT)
VERIFY_CONTRACT = ('FULL-ACCESS HOST VERIFY-ONLY (NO SANDBOX, operator opt-in). Run verification against the '
                   'existing repository HEAD and tracked working tree. Zero candidates and zero approvals are '
                   'required. Do not merge, commit, change branches, or modify tracked files or index flags; '
                   'only ownership-checked cleanup of idle, already-merged worktrees under the landing lock is '
                   'permitted only for non-bridge worktrees inside verify (AI_BRIDGE_DEPTH=1); merged bridge-owned '
                   'worktrees are removed by the Leader via worktree_cleanup(..., merged_only=True) at AI_BRIDGE_DEPTH=0, '
                   'under a reacquired landing lock after settlement (for landings with landing_status: landed). '
                   'Never remove unmerged or active worktrees. Keep local verification artifacts '
                   'untracked or ignored. HEAD and tracked-tree mutations will be flagged as violations, '
                   'including assume-unchanged and skip-worktree flags. Remote writes (git push, remote deploy, '
                   'quota/grant mutation, or service restart) are strictly forbidden. Only read-only or diagnostic '
                   'external actions are eligible. ' + ACTION_CONTRACT + HOST_LOCAL_CONTRACT +
                   'Report run_kind: verify, merged_tracks: n/a, candidates_restored: n/a '
                   'and docs_updated: local/ only. Keep documentation updates untracked or ignored. ' +
                   _FIRST_FAILURE + RECEIPT_CONTRACT)


def prop(kind, **extra):
    return dict(type=kind, **extra)


COMMON = {'prompt': prop('string', minLength=1, maxLength=131072),
          'model': prop('string', minLength=1, maxLength=128, pattern=r'^[A-Za-z0-9][A-Za-z0-9._/:#-]{0,127}$'),
          'effort': prop('string', enum=list(runner.EFFORTS)),
          'reasoning_effort': prop('string', enum=list(runner.EFFORTS))}
PATH_PROP = prop('string', minLength=1, description='Existing absolute directory path')
ACTION_LIST = prop('array', minItems=0, maxItems=len(jobs.LAND_ACTIONS),
                   items=prop('string', enum=list(jobs.LAND_ACTIONS)))
TASK = dict(COMMON, repo_path=PATH_PROP, base_ref=prop('string', default='HEAD'),
            resume_worktree=PATH_PROP,
            expected_digest=prop('string', pattern=r'^sha256:[a-f0-9]{64}$', minLength=71, maxLength=71),
            branch_name=prop('string', description='Owned ai-bridge/ or ai-bridge- branch'),
            worktree_root=PATH_PROP, keep_worktree=prop('boolean', default=True),
            allowed_paths=prop('array', minItems=1, maxItems=64,
                               items=prop('string', minLength=1, maxLength=256),
                               description='Optional repo-relative file/directory prefixes allowed for edits'),
            allow_extra_rework=prop('boolean', default=False,
                                    description='Override the configured rework cap with extra_rework_reason'),
            extra_rework_reason=prop('string', minLength=1, maxLength=worktree.EXTRA_REWORK_REASON_LIMIT,
                                     description='Short rationale required when allow_extra_rework=true (validated only, never written to metadata logs)'),
            title=prop('string', minLength=1, maxLength=200,
                       description='Optional short dashboard title. Omit for a neutral title.'),
            timeout_sec=prop('number', exclusiveMinimum=0, maximum=7200, default=3600))
REVIEW_TARGETS = {'base', 'commit', 'uncommitted', 'since_snapshot'}
READ = dict(COMMON, kind=prop('string', enum=['ask', 'review']), cwd=PATH_PROP,
            review_mode=prop('string', enum=['primary', 'delta']),
            base=prop('string', minLength=1), commit=prop('string', pattern=r'^[a-fA-F0-9]{7,40}$'),
            uncommitted=prop('boolean'), since_snapshot=prop('string', minLength=1, maxLength=256),
            instructions=prop('string', maxLength=131072),
            expected_digest=dict(TASK['expected_digest'], description='Optional candidate_digest for review'),
            title=TASK['title'],
            timeout_sec=prop('number', exclusiveMinimum=0, maximum=1800,
                             description='ask defaults to 300 seconds (max 900), review to 1200 (max 1800).'))


REVIEW_JOB_ID = prop('string', pattern=r'^[a-f0-9]{32}$')
_TRIAGE_FIELDS = dict(review_job_id=REVIEW_JOB_ID, finding_ref=prop('string', minLength=1, maxLength=120),
                      severity=prop('string', enum=['p2', 'dismissed']),
                      disposition=prop('string', enum=['p2_style_nitpick', 'dismissed_by_review',
                                                       'deferred_nonblocking', 'dismissed_contrived']),
                      rationale=prop('string', minLength=1, maxLength=500))
APPROVAL_OPTIONS = dict(
    review_job_id=REVIEW_JOB_ID, docs_only_exempt=prop('boolean', default=False),
    triage_overrides=prop('array', minItems=0, maxItems=32, items=prop(
        'object', properties=_TRIAGE_FIELDS, required=list(_TRIAGE_FIELDS), additionalProperties=False)))


def tool(name, description, properties, required, readonly=False, open_world=False):
    return {'name': name, 'description': description,
            'inputSchema': {'type': 'object', 'properties': properties, 'required': required,
                            'additionalProperties': False},
            'annotations': {'readOnlyHint': readonly, 'destructiveHint': not readonly,
                            'openWorldHint': open_world}}


def effort_key(engine):
    return 'reasoning_effort' if engine == 'codex' else 'effort'


TOOLS = [
    tool('workspace_status', 'Check repository jobs, owned worktrees and the landing lock without changing state.',
         {'repo_path': PATH_PROP,
          'lock_owner_token': prop('string', minLength=1, maxLength=256,
                                   pattern=r'^[A-Za-z0-9._:@/+-]{1,256}$',
                                   description='Optional owner token for verifying an already-held landing lock during under-lock recheck')},
         ['repo_path'], readonly=True),
    tool('candidate_inspect', 'Inspect an owned idle or patching candidate without launching an engine.',
         {'repo_path': PATH_PROP, 'worktree_path': PATH_PROP,
          'since_snapshot': prop('string', minLength=1, maxLength=256,
                                 description='Optional manifest-owned snapshot ref to paginate historical delta_files from'),
          'list_offset': prop('integer', minimum=0, default=0,
                              description='Optional 0-based page offset for changed/out-of-scope/delta/ignored inventories'),
          'list_limit': prop('integer', minimum=1, maximum=1000,
                             description='Optional page size (1..1000) for changed/out-of-scope/delta/ignored inventories')},
         ['repo_path', 'worktree_path'], readonly=True),
    tool('worktree_prepare_patch',
         'Acquire a Leader patch lease. Omit worktree_path to create. For an existing candidate supply '
         'expected_digest, expected_resume_count and, for later generations, expected_latest_snapshot_oid. '
         'Keep the returned patch_token private until sealing or abandoning.',
         dict({k: TASK[k] for k in ('repo_path', 'branch_name', 'worktree_root', 'allowed_paths',
                                    'expected_digest', 'extra_rework_reason')},
              base_ref=prop('string'), allow_extra_rework=prop('boolean'), worktree_path=PATH_PROP,
              expected_resume_count=prop('integer', minimum=0),
              expected_latest_snapshot_oid=prop('string', pattern=r'^[a-f0-9]{40}$')),
         ['repo_path']),
    tool('worktree_seal_patch', 'Seal or abandon with patch_token. To recover an orphaned lease, supply '
         'expected_patch_id and expected_digest from candidate_inspect plus recovery_reason, without a token.',
         dict(repo_path=PATH_PROP, worktree_path=PATH_PROP,
              patch_token=prop('string', pattern=r'^[a-f0-9]{64}$'),
              action=prop('string', enum=['seal', 'abandon', 'recover'], default='seal'),
              expected_patch_id=prop('string', pattern=r'^[a-f0-9]{32}$'),
              expected_digest=TASK['expected_digest'],
              recovery_reason=prop('string', minLength=1, maxLength=worktree.EXTRA_REWORK_REASON_LIMIT,
                                   description='Nonblank printable rationale for orphan recovery. Never logged.')),
         ['repo_path', 'worktree_path']),
    tool('worktree_cleanup', 'Remove only a worktree and branch verified by a bridge ownership manifest.',
         {'repo_path': PATH_PROP, 'worktree_path': PATH_PROP, 'branch_name': prop('string'),
          'merged_only': prop('boolean', default=False)},
         ['repo_path', 'worktree_path', 'branch_name']),
    tool('candidate_approve',
         'Record the Leader\'s explicit Step 4 GO for one exact candidate snapshot. Required before any '
         '<engine>_land_full_access landing call (run_kind="landing"; verify requires zero approvals); bound to repo, '
         'worktree, branch, base, HEAD, and candidate_digest; expires after 24h and is consumed by one landing. '
         'Leader patches require a bound GO review_job_id unless strictly docs-only. Only low-risk Worker '
         'candidates with complete review by a distinct Leader and green tests may omit review_job_id. '
         'Mandatory independent review requires a bound review_job_id with high or xhigh effort. Worker candidates may '
         'dismiss a P0=0/NEEDS_EVIDENCE=0 NO-GO review only with exact 1-to-1 dismissed_contrived triage_overrides. '
         'Exposed only when AI_BRIDGE_ALLOW_FULL_ACCESS=1.',
         {**APPROVAL_OPTIONS, 'repo_path': PATH_PROP, 'worktree_path': PATH_PROP,
          'expected_digest': prop('string', minLength=71, maxLength=71, pattern=r'^sha256:[a-f0-9]{64}$'),
          'note': prop('string', minLength=1, maxLength=1000,
                       description='Short GO verdict, e.g. "GO: full review + codex_read(kind=review), no P0/P1"')},
         ['repo_path', 'worktree_path', 'expected_digest', 'note']),
]

for _engine in runner.ENGINES:
    _ek = effort_key(_engine)
    _drop = 'effort' if _engine == 'codex' else 'reasoning_effort'
    _read_props = {k: v for k, v in READ.items() if k != _drop}
    _task_props = {k: v for k, v in TASK.items() if k != _drop}
    TOOLS.extend([
        tool(_engine + '_read', f'Start a detached read-only {_engine} job. kind=ask requires prompt only '
             '(non-Git directories allowed, never GO evidence). kind=review forbids prompt and accepts '
             'instructions, expected_digest and at most one of base/commit/uncommitted/since_snapshot. '
             f'Cancel with {_engine}_cancel. ' + jobs.wait_hint(_engine),
             _read_props, ['kind', 'cwd'], True),
        tool(_engine + '_write', f'Start a detached {_engine} task in an owned isolated Git worktree. '
             f'Cancel with {_engine}_cancel. ' + jobs.wait_hint(_engine),
             _task_props, ['prompt', 'repo_path']),
        tool(_engine + '_status', 'Compact progress and terminal result for an owned job. No intermediate logs.',
             {'job_id': prop('string', minLength=1, maxLength=64),
              'wait_sec': prop('number', minimum=0, maximum=120, default=0)}, ['job_id'], True),
        tool(_engine + '_cancel', f'Cancel owned detached {_engine} job and settle its process group.',
             {'job_id': prop('string', minLength=1, maxLength=64),
              'graceful': prop('boolean', default=False),
              'drain_sec': prop('number', minimum=0, maximum=120, default=30)}, ['job_id']),
    ])
    if _engine in runner.FULL_ACCESS_ENGINES:
        _land_props = {'prompt': COMMON['prompt'], 'model': COMMON['model'], _ek: COMMON[_ek],
                       'repo_path': PATH_PROP,
                       'require_managed_lock': prop('boolean', default=False),
                       'auto_cleanup_merged': prop('boolean', default=False,
                                                    description='Clean proven merged candidates under the managed landing lock. Landing only.'),
                       'run_kind': prop('string', enum=['landing', 'verify'], default='landing'),
                       'candidate_worktrees': prop('array', minItems=0, maxItems=jobs.LAND_MAX_CANDIDATES,
                                                   items=prop('string', minLength=1, maxLength=4096),
                                                   description='Absolute paths of owned candidate worktrees that passed Step 4 review'),
                       'expected_digests': prop('array', minItems=0, maxItems=jobs.LAND_MAX_CANDIDATES,
                                                items=prop('string', minLength=71, maxLength=71,
                                                           pattern=r'^sha256:[a-f0-9]{64}$'),
                                                description='candidate_digest per candidate, same order; any byte change refuses landing'),
                       'authorized_actions': dict(ACTION_LIST, description='Actions explicitly authorized '
                                                  'by the user this turn (prompt contract without OS enforcement).'),
                       'required_actions': dict(ACTION_LIST, uniqueItems=True, description='Optional preflight list. Missing grants '
                                                'block launch. Remote reads require remote-read and any credential access, '
                                                'including local token reads, requires credentialed.'),
                       'title': prop('string', minLength=1, maxLength=200),
                       'timeout_sec': prop('number', exclusiveMinimum=0, maximum=jobs.LAND_MAX_TIMEOUT, default=3600)}
        _caveat = (' Workspace/user hooks and inherited MCP configs are not sealed.'
                   if _engine == 'agy' else
                   ' Inherited OpenCode agent/MCP configs are not sealed.'
                   if _engine == 'opencode' else '')
        TOOLS.append(tool(
            _engine + '_land_full_access',
            f'DANGEROUS, NO SANDBOX: start a detached {_engine} host landing job in the repository root with your '
            'full user privileges (can run any command, push, or reach the network). Exposed only when the machine '
            f'owner set AI_BRIDGE_ALLOW_FULL_ACCESS=1.{_caveat} Lands only digest-verified reviewed candidates. '
            'run_kind=verify requires zero candidates and approvals; detects HEAD or tracked-tree mutations. '
            f'Verify forbids remote writes. Stop with {_engine}_cancel. ' + jobs.wait_hint(_engine),
            _land_props, ['prompt', 'repo_path'], open_world=True))


def parse_mode(mode):
    if mode == 'all':
        return list(runner.ENGINES)
    if mode == 'both':
        return ['codex', 'agy']
    engines = [part.strip() for part in mode.split(',') if part.strip()]
    if not engines or any(e not in runner.ENGINES for e in engines):
        raise runner.BridgeError('invalid mode; choose all, both, or comma-separated engines from: ' + ','.join(runner.ENGINES))
    return list(dict.fromkeys(engines))


def _selected_tools(mode):
    enabled = parse_mode(mode)
    selected = []
    for spec in TOOLS:
        name = spec['name']
        if name.endswith('_land_full_access') and not runner.full_access_enabled():
            continue
        if name == 'candidate_approve':
            if runner.full_access_enabled() and any(e in enabled for e in runner.FULL_ACCESS_ENGINES):
                selected.append(spec)
            continue
        if name in ('worktree_cleanup', 'worktree_prepare_patch', 'worktree_seal_patch',
                    'candidate_inspect', 'workspace_status'):
            selected.append(spec)
        elif name.split('_', 1)[0] in enabled:
            selected.append(spec)
    return selected


def max_rpc_inflight():
    return runner._operator_count('AI_BRIDGE_MAX_RPC_INFLIGHT', 4, 64) or 16


def _runtime_limits(properties):
    if 'allowed_paths' in properties:
        properties['allowed_paths']['maxItems'] = worktree.max_allowed_paths()
    if 'candidate_worktrees' in properties:
        for field in ('candidate_worktrees', 'expected_digests'):
            properties[field]['maxItems'] = jobs.max_land_candidates()
    if 'timeout_sec' not in properties:
        return
    rule = properties['timeout_sec']
    minimum = jobs.min_timeout_sec()
    if minimum is not None:
        rule.pop('exclusiveMinimum', None)
        rule['minimum'] = minimum
    if 'kind' in properties:
        ask, review = jobs.max_ask_timeout(), jobs.max_review_timeout()
        rule.update(maximum=max(ask, review), description=(
            f'ask defaults to {jobs.timeout_for({}, 300, ask)} seconds (max {ask}), '
            f'review to {jobs.timeout_for({}, 1200, review)} (max {review}).'))
    else:
        maximum = jobs.max_task_timeout()
        rule.update(maximum=maximum, default=jobs.timeout_for({}, 3600, maximum))


def tools_for(mode):
    specs = json.loads(json.dumps(_selected_tools(mode)))
    for spec in specs:
        _runtime_limits(spec['inputSchema']['properties'])
        if 'model' not in spec['inputSchema']['properties']:
            continue
        engine = spec['name'].split('_')[0]
        model, effort = runner.selection(engine)
        properties = spec['inputSchema']['properties']
        properties['model']['default'] = model
        if effort in runner.EFFORTS:
            properties[effort_key(engine)]['default'] = effort
        else:
            properties[effort_key(engine)].pop('default', None)
    return specs


def _validate_schema(rule, value, key):
    kind = rule['type']
    if kind == 'object':
        if not isinstance(value, dict):
            raise runner.BridgeError(key + ' must be an object')
        properties = rule.get('properties', {})
        if rule.get('additionalProperties') is False and set(value) - set(properties):
            raise runner.BridgeError('unknown argument in ' + key)
        if any(k not in value for k in rule.get('required', ())):
            raise runner.BridgeError('missing required argument in ' + key)
        for name, item in value.items():
            child = properties.get(name, rule.get('additionalProperties'))
            if isinstance(child, dict):
                _validate_schema(child, item, name)
    elif kind == 'array':
        if not isinstance(value, list):
            raise runner.BridgeError('invalid type for ' + key)
        if not rule.get('minItems', 0) <= len(value) <= rule.get('maxItems', 64):
            raise runner.BridgeError('invalid length for ' + key)
        for item in value:
            if 'items' in rule:
                _validate_schema(rule['items'], item, key + '[]')
        if rule.get('uniqueItems') and len({json.dumps(v, sort_keys=True) for v in value}) != len(value):
            raise runner.BridgeError('duplicate element for ' + key)
    elif kind == 'string':
        if not isinstance(value, str) or '\x00' in value:
            raise runner.BridgeError('invalid type for ' + key)
        if not rule.get('minLength', 0) <= len(value) <= rule.get('maxLength', 131072):
            raise runner.BridgeError('invalid length for ' + key)
        if 'pattern' in rule and not re.fullmatch(rule['pattern'], value):
            raise runner.BridgeError('invalid format for ' + key)
        if key in ('model', 'base', 'base_ref', 'commit') and (not value or value.startswith('-') or '\n' in value):
            raise runner.BridgeError('invalid option value for ' + key)
    elif kind in ('integer', 'number'):
        if type(value) is not int and not (kind == 'number' and type(value) is float and math.isfinite(value)):
            raise runner.BridgeError('invalid type for ' + key)
        if (('minimum' in rule and value < rule['minimum']) or ('maximum' in rule and value > rule['maximum'])
                or ('exclusiveMinimum' in rule and value <= rule['exclusiveMinimum'])):
            raise runner.BridgeError(key + ' outside allowed range')
    elif kind != 'boolean' or type(value) is not bool:
        raise runner.BridgeError('invalid type for ' + key)
    if 'enum' in rule and value not in rule['enum']:
        raise runner.BridgeError('invalid value for ' + key)


def validate_approval_options(values):
    # Also used on private receipts during reservation and consumption.
    options = {k: values[k] for k in APPROVAL_OPTIONS if k in values}
    _validate_schema(prop('object', properties=APPROVAL_OPTIONS), options, 'approval options')
    overrides = options.get('triage_overrides', [])
    if options.get('docs_only_exempt') and ('review_job_id' in options or 'triage_overrides' in options):
        raise runner.BridgeError('docs_only_exempt forbids review_job_id and triage_overrides')
    seen = set()
    for item in overrides:
        if item['review_job_id'] != options.get('review_job_id'):
            raise runner.BridgeError('triage_overrides must match review_job_id')
        if item['disposition'] == 'dismissed_contrived' and item['severity'] != 'dismissed':
            raise runner.BridgeError('dismissed_contrived requires severity dismissed')
        for key in ('finding_ref', 'rationale'):
            if not item[key].isprintable() or not item[key].strip():
                raise runner.BridgeError(key + ' must be printable and nonblank')
        ref = item['finding_ref'].strip()
        if ref in seen:
            raise runner.BridgeError('duplicate finding_ref')
        seen.add(ref)
    return options


def validate(spec, values):
    schema = json.loads(json.dumps(spec['inputSchema']))
    _runtime_limits(schema['properties'])
    _validate_schema(schema, values, 'arguments')
    if (spec['name'].endswith('_land_full_access') and values.get('run_kind') == 'verify'
            and values.get('auto_cleanup_merged')):
        raise runner.BridgeError('verify forbids auto_cleanup_merged')
    if spec['name'] == 'candidate_approve':
        validate_approval_options(values)
    if spec['name'] == 'worktree_prepare_patch':
        jobs.validate_patch_args(values)
    if spec['name'] == 'worktree_seal_patch':
        jobs.validate_seal_args(values)
    if spec['name'].endswith('_read'):
        jobs.validate_review_mode(values)
        targets = REVIEW_TARGETS.intersection(values)
        if values.get('uncommitted') is False:
            targets.discard('uncommitted')
        if values['kind'] == 'ask':
            if not values.get('prompt', '').strip():
                raise runner.BridgeError('ask requires a nonblank prompt')
            if targets or 'instructions' in values or 'expected_digest' in values:
                raise runner.BridgeError('ask forbids review arguments')
            jobs.timeout_for(values, 300, jobs.max_ask_timeout())
        else:
            if 'prompt' in values:
                raise runner.BridgeError('review forbids prompt')
            jobs.timeout_for(values, 1200, jobs.max_review_timeout())
            if len(targets) > 1:
                raise runner.BridgeError('base, commit, uncommitted and since_snapshot are mutually exclusive')


def _preflight(engine, args, *, write):
    runner.resource_controls()
    runner.selection(engine, args.get('model'), args.get(effort_key(engine)))
    prompt = args.get('prompt', args.get('instructions', ''))
    runner.preflight_engine(engine, CONTRACT + '\n' + prompt, write=write)


def execute(name, a, cancel=None):
    runner.depth()
    spec = next((t for t in TOOLS if t['name'] == name), None)
    if spec is None:
        raise runner.BridgeError('unknown tool for bridge v2.1.4')
    validate(spec, a)
    if name == 'worktree_prepare_patch':
        return jobs.prepare_patch(a, cancel=cancel)
    if name == 'worktree_seal_patch':
        return jobs.seal_patch(a)
    if name == 'worktree_cleanup':
        return worktree.cleanup(**a)
    if name == 'candidate_approve':
        return jobs.approve_candidate(a)
    if name == 'candidate_inspect':
        return jobs.inspect_candidate(a)
    if name == 'workspace_status':
        return jobs.workspace_status(a)
    engine, action = name.split('_', 1)
    if action == 'land_full_access':
        # Defense in depth: refuse even if a caller bypasses tools/list filtering.
        runner.require_full_access(engine)
        return jobs.start_land(engine, a, VERIFY_CONTRACT if a.get('run_kind') == 'verify' else LAND_CONTRACT)
    if action == 'status':
        return jobs.status(a['job_id'], a.get('wait_sec', 0), engine, cancel)
    if action == 'cancel':
        return jobs.cancel(a['job_id'], engine, graceful=a.get('graceful', False), drain_sec=a.get('drain_sec', 30))
    if action == 'read':
        args = a.copy()
        kind = args.pop('kind')
        _preflight(engine, args, write=False)
        runner.cwd_path(args['cwd'])
        if kind == 'ask':
            return jobs.start_ask(engine, args, CONTRACT)
        return jobs.start_review(engine, args, CONTRACT)
    if action == 'write':
        _preflight(engine, a, write=True)
        worktree.validate_resume_args(a)
        return jobs.start(engine, a, CONTRACT)
    raise runner.BridgeError('unsupported tool')


class FrameError(ValueError):
    pass


EOF = object()


class Transport:
    def __init__(self, source, sink):
        self.source, self.sink, self.framing = source, sink, 'ndjson'
        self.lock = threading.Lock()

    def read(self):
        line = self.source.readline(MAX_FRAME + 1)
        if not line:
            return EOF
        if len(line) > MAX_FRAME:
            raise FrameError('frame too large')
        if line.lower().startswith(b'content-length:'):
            self.framing = 'content-length'
            try:
                length = int(line.split(b':', 1)[1])
            except ValueError:
                raise FrameError('invalid Content-Length')
            if not 0 < length <= MAX_FRAME:
                raise FrameError('invalid frame size')
            total = len(line)
            while True:
                header = self.source.readline(8193)
                total += len(header)
                if not header or len(header) > 8192 or total > 16384:
                    raise FrameError('invalid headers')
                if header in (b'\r\n', b'\n'):
                    break
                if header.lower().startswith(b'content-length:'):
                    raise FrameError('duplicate Content-Length')
            data = self.source.read(length)
            if len(data) != length:
                raise FrameError('truncated frame')
        else:
            self.framing = 'ndjson'
            data = line
        try:
            return json.loads(data)
        except (ValueError, UnicodeDecodeError):
            raise FrameError('invalid JSON')

    def send(self, message, *, cancel=None):
        data = json.dumps(message, ensure_ascii=False, separators=(',', ':'), allow_nan=False).encode('utf-8')
        with self.lock:
            if cancel is not None and cancel.is_set():
                return False
            if self.framing == 'content-length':
                self.sink.write(('Content-Length: %d\r\n\r\n' % len(data)).encode())
                self.sink.write(data)
            else:
                self.sink.write(data + b'\n')
            self.sink.flush()
            return True


class Server:
    def __init__(self, mode, transport):
        parse_mode(mode)
        self.mode, self.transport = mode, transport
        self.initialized = False
        self.ready = False
        self.active = {}
        self.control_active = set()
        self.dispatch_active = set()
        self.lock = threading.RLock()
        self.threads = []
        self._pending_handshake = None

    def reply(self, rid, result=None, error=None, *, cancel=None):
        message = {'jsonrpc': '2.0', 'id': rid}
        message['error' if error else 'result'] = error if error else result
        try:
            return self.transport.send(message, cancel=cancel)
        except (OSError, ValueError):
            self.cancel_all()
            return False

    def error(self, rid, code, message):
        self.reply(rid, error={'code': code, 'message': message})

    def cancel_all(self):
        with self.lock:
            for event in self.active.values():
                event.set()

    def call(self, rid, name, arguments, event):
        started = time.monotonic()
        log_call = name not in ('workspace_status', 'candidate_inspect')
        try:
            result = execute(name, arguments, event)
        except runner.StatePreflightError as exc:
            log_call = False
            result = dict(ok=False, job_started=False, error_code='state_preflight_failed',
                          invalid_dirs=exc.invalid_dirs, error=str(exc))
        except runner.BridgeError as exc:
            if isinstance(exc, runner.WorktreePlacementError):
                log_call = False
            result = {'ok': False, 'error': str(exc)}
        except Exception:
            result = {'ok': False, 'error': 'internal bridge error (details suppressed for credential safety)'}
        try:
            if log_call:
                with self.lock:
                    handshake = self._pending_handshake
                    self._pending_handshake = None
                if handshake is not None:
                    try:
                        runner.metadata('handshake', handshake)
                    except Exception:
                        pass
                try:
                    runner.metadata('mcp-call', {'tool': name, 'ok': result.get('ok'),
                        'duration_ms': round((time.monotonic() - started) * 1000), 'exit_code': result.get('exit_code'),
                        'log_path': result.get('log_path'), 'timed_out': result.get('timed_out'),
                        'model': result.get('model'), 'reasoning_effort': result.get('reasoning_effort'),
                        'effort': result.get('effort')})
                except Exception:
                    pass
            sent = self.reply(rid, {'content': [{'type': 'text', 'text': json.dumps(result, ensure_ascii=False)}],
                                    'isError': not result.get('ok', False)}, cancel=event)
            if not sent and name == 'worktree_prepare_patch' and result.get('ok') is True:
                try:
                    jobs.seal_patch(dict(repo_path=result['repo_path'], worktree_path=result['worktree_path'],
                                         patch_token=result['patch_token'], action='abandon'))
                except Exception:
                    pass  # A failed release remains available for explicit, digest-bound recovery.
        finally:
            with self.lock:
                self.active.pop(rid, None)
                self.control_active.discard(rid)
                self.dispatch_active.discard(rid)

    def dispatch(self, m):
        if not isinstance(m, dict) or m.get('jsonrpc') != '2.0' or not isinstance(m.get('method'), str):
            self.error(None, -32600, 'invalid request')
            return
        rid = m.get('id')
        if 'id' in m and (isinstance(rid, bool) or not isinstance(rid, (str, int))):
            self.error(None, -32600, 'invalid request id')
            return
        method, params = m['method'], m.get('params', {})
        if not isinstance(params, dict):
            if 'id' in m:
                self.error(rid, -32602, 'params must be an object')
            return
        if 'id' not in m:
            if method == 'notifications/initialized' and self.initialized:
                self.ready = True
            elif method == 'notifications/cancelled':
                req_id = params.get('requestId')
                if isinstance(req_id, (str, int)) and not isinstance(req_id, bool):
                    with self.lock:
                        event = self.active.get(req_id)
                        if event:
                            event.set()
            return
        if method == 'ping':
            self.reply(rid, {})
        elif method == 'initialize':
            if self.initialized or not isinstance(params.get('protocolVersion'), str):
                self.error(rid, -32602, 'invalid initialize')
                return
            version = params['protocolVersion'] if params['protocolVersion'] in VERSIONS else VERSIONS[0]
            try:
                runner.preflight_state_tree(include_by_repo=True)
                with jobs._workspace_state():
                    pass
            except (runner.BridgeError, OSError, ValueError) as exc:
                detail = str(exc) if isinstance(exc, runner.StatePreflightError) else (
                    f'{runner.STATE}: {exc}. Run doctor.py --check-env before retrying.')
                self.error(rid, -32000, 'bridge state directory error: ' + detail)
                return
            self._pending_handshake = {'mode': self.mode, 'framing': self.transport.framing,
                                       'offered': params['protocolVersion'], 'negotiated': version}
            self.initialized = True
            self.reply(rid, {'protocolVersion': version, 'capabilities': {'tools': {'listChanged': False}},
                             'serverInfo': {'name': 'ai-bridge-mcp', 'version': '2.1.4'},
                             'instructions': 'Local isolated multi-agent bridge. Never invoke recursively. '
                                             'Drain jobs before upgrading. Do not share state across versions.'})
        elif method == 'server/discover':
            self.error(rid, -32601, 'method not found')
        elif not self.ready:
            self.error(rid, -32002, 'initialize and notifications/initialized required')
        elif method == 'tools/list':
            try:
                tools = tools_for(self.mode)
            except runner.BridgeError as exc:
                self.error(rid, -32000, 'invalid bridge configuration: ' + str(exc))
                return
            self.reply(rid, {'tools': tools})
        elif method == 'tools/call':
            name, args = params.get('name'), params.get('arguments', {})
            try:
                limit = max_rpc_inflight()
                available = [t['name'] for t in _selected_tools(self.mode)]
            except runner.BridgeError as exc:
                self.error(rid, -32000, 'invalid bridge configuration: ' + str(exc))
                return
            if name not in available:
                self.error(rid, -32602, 'tool unavailable in this mode or bridge version (v2.1.4)')
                return
            with self.lock:
                control = name.endswith(('_status', '_cancel')) or name == 'candidate_inspect'
                pool = self.control_active if control else self.dispatch_active
                if len(pool) >= limit or rid in self.active:
                    self.error(rid, -32000, 'bridge busy or duplicate request id')
                    return
                event = threading.Event()
                self.active[rid] = event
                pool.add(rid)
            self.threads = [t for t in self.threads if t.is_alive()]
            thread = threading.Thread(target=self.call, args=(rid, name, args, event))
            self.threads.append(thread)
            try:
                thread.start()
            except RuntimeError:
                with self.lock:
                    self.active.pop(rid, None)
                    pool.discard(rid)
                self.threads.remove(thread)
                self.error(rid, -32000, 'unable to start bridge request')
        else:
            self.error(rid, -32601, 'method not found')

    def serve(self):
        try:
            while True:
                try:
                    message = self.transport.read()
                except FrameError:
                    self.error(None, -32700, 'invalid JSON or frame')
                    break
                if message is EOF:
                    break
                self.dispatch(message)
        finally:
            self.cancel_all()
            for thread in self.threads:
                thread.join(12)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--mode', required=True,
                        help='Engine mode: all, both (codex+agy), or comma-separated list of ' + ','.join(runner.ENGINES))
    options = parser.parse_args()
    parse_mode(options.mode)
    if not pc.IS_WINDOWS:
        jobs.set_host_child_umask(os.umask(0o077))
    if runner.full_access_enabled():
        sys.stderr.write('ai-bridge-mcp WARNING: ' + runner.FULL_ACCESS_ENV + '=1 exposes NO-SANDBOX '
                         '<engine>_land_full_access tools that can run arbitrary commands with your user privileges.\n')
        sys.stderr.flush()
    server = Server(options.mode, Transport(sys.stdin.buffer, sys.stdout.buffer))

    def terminate(signum, frame):
        server.cancel_all()
        raise SystemExit(128 + signum)

    if hasattr(signal, 'SIGTERM'):
        signal.signal(signal.SIGTERM, terminate)
    signal.signal(signal.SIGINT, terminate)
    server.serve()
