#!/usr/bin/env python3
"""Pure stdio JSON-RPC 2.0 MCP bridge for multi-engine local coding agents.

Supports: codex, agy, claude (Claude Code), opencode, deepseek (DeepSeek Harness).
Zero third-party dependencies (Python 3.9+ standard library only).
"""
import argparse
import json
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
                    'run_kind landing/verify, candidates_restored yes/no/n/a. Blocked requires block_cause '
                    'candidate/harness/env. Verify allows only landed or blocked. Both verify and blocked require '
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
    'outside the target repository for verify. Close fixtures and sockets before completion. Read-only observation '
    'of explicitly targeted local application, loopback or IPC state is allowed when demonstrably local. '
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
    '(AI_BRIDGE_DEPTH=1). Never print, copy, or exfiltrate secrets or credentials, and never use credentials '
    'outside explicit credentialed authorization. minimal_env sets TERM=dumb and derives POSIX USER and LOGNAME '
    'from the OS UID when available. Default optional variables before set -u. Never clear or empty global HOME '
    'to mask Host failures. Canonical repository scripts may isolate HOME for test children or read-only checks. '
    'Prefer canonical repository gate and test entry points over ad-hoc stdout or JSON parsers. Before any remote '
    'side effect, if a harness bug breaks your own disposable wrapper, preserve its first failure log, fix only '
    'that wrapper in place and rerun the gate before judging the outcome. ')
LAND_CONTRACT = ('FULL-ACCESS HOST LANDING (NO SANDBOX, operator opt-in). ' + ACTION_CONTRACT + HOST_LOCAL_CONTRACT +
                 'Use native Git to verify the worktree path, branch, base ancestry and HEAD of each candidate '
                 'against the listing before merging. Do not recreate internal bridge digests. The bridge verifies them. '
                 'Before merging or running heavy tests, run a fast Step 0 environment pre-check under lock. '
                 'Always verify checkout ownership, main tree status, clean tracked files, target branch/HEAD '
                 'integrity and isolation boundaries. Preserve local/ and artifacts/. Check Python/venv, Git hooks, '
                 'caches/build outputs or DB/PG only when active gates depend on them. Fail fast with '
                 'landing_status: blocked and block_cause: env if any check fails. '
                 'Merge exactly the reviewed candidate worktrees below into the target branch, update any deferred shared '
                 'manifests, run post-merge joint verification, then leave clean, already-merged bridge worktrees intact '
                 'for the Leader to remove via worktree_cleanup(..., merged_only=True) after this landing settles with '
                 'landing_status: landed (at AI_BRIDGE_DEPTH=0, under a reacquired landing lock), or remove clean, '
                 'already-merged non-bridge worktrees via git worktree remove '
                 'plus git branch -d. Never read or mutate private bridge state files or invoke bridge tools under '
                 'AI_BRIDGE_DEPTH=1. Do not edit candidates except to resolve merge conflicts, and report every '
                 'integration edit. Check explicit grants for pushes, remote reads and deploys, load tests, '
                 'physical-device changes and credentialed operations. '
                 'If a pre-merge or landing gate fails before any remote side effect, stop with '
                 'landing_status: blocked (remote_side_effects: none), restore the target branch and candidate state, '
                 'and report block_cause (candidate | harness | env). On an operational failure after remote side '
                 'effects, run cleanup, roll back when possible, and report landing_status: rolled_back or '
                 'remote_failed. Whether local or remote, once code has landed cleanly with healthy services, a missed '
                 'acceptance target (load, latency, device scenario) is landing_status: landed with '
                 'acceptance_verdict: fail (never blocked or rolled_back). ' + RECEIPT_CONTRACT)
VERIFY_CONTRACT = ('FULL-ACCESS HOST VERIFY-ONLY (NO SANDBOX, operator opt-in). Run verification against the '
                   'existing repository HEAD and tracked working tree. Zero candidates and zero approvals are '
                   'required. Do not merge, commit, change branches, or modify tracked files or index flags; '
                   'only ownership-checked cleanup of idle, already-merged worktrees under the landing lock is '
                   'permitted only for non-bridge worktrees inside verify (AI_BRIDGE_DEPTH=1); merged bridge-owned '
                   'worktrees are removed by the Leader via worktree_cleanup(..., merged_only=True) at AI_BRIDGE_DEPTH=0, '
                   'under a reacquired landing lock after settlement (for landings with landing_status: landed). '
                   'Never read or mutate private bridge state files or invoke bridge tools under AI_BRIDGE_DEPTH=1 '
                   '(never remove unmerged or active worktrees). Keep local verification artifacts '
                   'untracked or ignored. HEAD and tracked-tree mutations will be flagged as violations, '
                   'including assume-unchanged and skip-worktree flags. Remote writes (git push, remote deploy, '
                   'quota/grant mutation, or service restart) are strictly forbidden. Only read-only or diagnostic '
                   'external actions are eligible. ' + ACTION_CONTRACT + HOST_LOCAL_CONTRACT +
                   'Honor AI_BRIDGE_PAUSE_FILE by stopping at a safe boundary; publish structured stages to '
                   'AI_BRIDGE_PROGRESS_FILE. Report run_kind: verify and docs_updated: local/ only; '
                   'keep all documentation updates untracked or ignored, with zero tracked writes. ' + RECEIPT_CONTRACT)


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
            base=prop('string', minLength=1), commit=prop('string', pattern=r'^[a-fA-F0-9]{7,40}$'),
            uncommitted=prop('boolean'), since_snapshot=prop('string', minLength=1, maxLength=256),
            instructions=prop('string', maxLength=131072),
            expected_digest=dict(TASK['expected_digest'], description='Optional candidate_digest for review'),
            title=TASK['title'],
            timeout_sec=prop('number', exclusiveMinimum=0, maximum=1800,
                             description='ask defaults to 300 seconds (max 900), review to 1200 (max 1800).'))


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
    tool('candidate_inspect', 'Inspect an owned, idle candidate without launching an engine.',
         {'repo_path': PATH_PROP, 'worktree_path': PATH_PROP,
          'since_snapshot': prop('string', minLength=1, maxLength=256,
                                 description='Optional manifest-owned snapshot ref to paginate historical delta_files from'),
          'list_offset': prop('integer', minimum=0, default=0,
                              description='Optional 0-based page offset for changed/out-of-scope/delta/ignored inventories'),
          'list_limit': prop('integer', minimum=1, maximum=1000,
                             description='Optional page size (1..1000) for changed/out-of-scope/delta/ignored inventories')},
         ['repo_path', 'worktree_path'], readonly=True),
    tool('worktree_cleanup', 'Remove only a worktree and branch verified by a bridge ownership manifest.',
         {'repo_path': PATH_PROP, 'worktree_path': PATH_PROP, 'branch_name': prop('string'),
          'merged_only': prop('boolean', default=False)},
         ['repo_path', 'worktree_path', 'branch_name']),
    tool('candidate_approve',
         'Record the Leader\'s explicit Step 4 GO for one exact candidate snapshot. Required before any '
         '<engine>_land_full_access landing call (run_kind="landing"; verify requires zero approvals); bound to repo, '
         'worktree, branch, base, HEAD, and candidate_digest; expires after 24h and is consumed by one landing. '
         'Exposed only when AI_BRIDGE_ALLOW_FULL_ACCESS=1.',
         {'repo_path': PATH_PROP, 'worktree_path': PATH_PROP,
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
                       'run_kind': prop('string', enum=['landing', 'verify'], default='landing'),
                       'candidate_worktrees': prop('array', minItems=0, maxItems=jobs.LAND_MAX_CANDIDATES,
                                                   items=prop('string', minLength=1, maxLength=4096),
                                                   description='Absolute paths of owned candidate worktrees that passed Step 4 review'),
                       'expected_digests': prop('array', minItems=0, maxItems=jobs.LAND_MAX_CANDIDATES,
                                                items=prop('string', minLength=71, maxLength=71,
                                                           pattern=r'^sha256:[a-f0-9]{64}$'),
                                                description='candidate_digest per candidate, same order; any byte change refuses landing'),
                       'authorized_actions': dict(ACTION_LIST, description='External actions explicitly authorized '
                                                  'by the user this turn (prompt contract without OS enforcement).'),
                       'required_actions': dict(ACTION_LIST, uniqueItems=True, description='Optional preflight list. Missing grants '
                                                'block launch. Authenticated reads require remote-read and credentialed.'),
                       'title': prop('string', minLength=1, maxLength=200),
                       'timeout_sec': prop('number', exclusiveMinimum=0, maximum=jobs.LAND_MAX_TIMEOUT, default=3600)}
        TOOLS.append(tool(
            _engine + '_land_full_access',
            f'DANGEROUS, NO SANDBOX: start a detached {_engine} host landing job in the repository root with your '
            'full user privileges (can run any command, push, or reach the network). Exposed only when the machine '
            'owner set AI_BRIDGE_ALLOW_FULL_ACCESS=1. Lands only digest-verified reviewed candidates. '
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
        if name in ('worktree_cleanup', 'candidate_inspect', 'workspace_status'):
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


def validate(spec, values):
    if not isinstance(values, dict):
        raise runner.BridgeError('arguments must be an object')
    schema = json.loads(json.dumps(spec['inputSchema']))
    _runtime_limits(schema['properties'])
    if set(values) - set(schema['properties']):
        raise runner.BridgeError('unknown argument')
    if any(k not in values for k in schema['required']):
        raise runner.BridgeError('missing required argument')
    for key, value in values.items():
        rule = schema['properties'][key]
        kind = rule['type']
        if ((kind == 'string' and (not isinstance(value, str) or '\x00' in value)) or
            (kind == 'boolean' and not isinstance(value, bool)) or
            (kind == 'integer' and (isinstance(value, bool) or not isinstance(value, int))) or
            (kind == 'number' and (isinstance(value, bool) or not isinstance(value, (int, float)))) or
            (kind == 'array' and not isinstance(value, list))):
            raise runner.BridgeError('invalid type for ' + key)
        if kind == 'integer':
            if ('minimum' in rule and value < rule['minimum']) or ('maximum' in rule and value > rule['maximum']):
                raise runner.BridgeError(key + ' outside allowed range')
        if kind == 'string':
            if len(value) < rule.get('minLength', 0) or len(value) > rule.get('maxLength', 131072):
                raise runner.BridgeError('invalid length for ' + key)
            if 'pattern' in rule and not re.fullmatch(rule['pattern'], value):
                raise runner.BridgeError('invalid format for ' + key)
            if key in ('model', 'base', 'base_ref', 'commit') and (not value or value.startswith('-') or '\n' in value):
                raise runner.BridgeError('invalid option value for ' + key)
        if kind == 'array':
            if len(value) < rule.get('minItems', 0) or len(value) > rule.get('maxItems', 64):
                raise runner.BridgeError('invalid length for ' + key)
            item_rule = rule.get('items', {})
            for item in value:
                if item_rule.get('type') == 'string':
                    if not isinstance(item, str) or '\x00' in item:
                        raise runner.BridgeError('invalid element type for ' + key)
                    if len(item) < item_rule.get('minLength', 0) or len(item) > item_rule.get('maxLength', 256):
                        raise runner.BridgeError('invalid element length for ' + key)
                    if 'pattern' in item_rule and not re.fullmatch(item_rule['pattern'], item):
                        raise runner.BridgeError('invalid element format for ' + key)
                    if 'enum' in item_rule and item not in item_rule['enum']:
                        raise runner.BridgeError('invalid element value for ' + key)
            if rule.get('uniqueItems') and len(set(value)) != len(value):
                raise runner.BridgeError('duplicate element for ' + key)
        if 'enum' in rule and value not in rule['enum']:
            raise runner.BridgeError('invalid value for ' + key)
        if kind == 'number':
            if key in ('wait_sec', 'drain_sec'):
                if not 0 <= value <= 120:
                    raise runner.BridgeError(key + ' outside allowed range')
            else:
                jobs.timeout_for(values, 3600, rule['maximum'])
    # Flat schemas cannot express kind-specific presence rules or a conditional timeout.
    if spec['name'].endswith('_read'):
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
        raise runner.BridgeError('unknown tool for bridge v1.17.2')
    validate(spec, a)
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

    def send(self, message):
        data = json.dumps(message, ensure_ascii=False, separators=(',', ':'), allow_nan=False).encode('utf-8')
        with self.lock:
            if self.framing == 'content-length':
                self.sink.write(('Content-Length: %d\r\n\r\n' % len(data)).encode())
                self.sink.write(data)
            else:
                self.sink.write(data + b'\n')
            self.sink.flush()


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

    def reply(self, rid, result=None, error=None):
        message = {'jsonrpc': '2.0', 'id': rid}
        message['error' if error else 'result'] = error if error else result
        try:
            self.transport.send(message)
        except (OSError, ValueError):
            self.cancel_all()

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
            self.reply(rid, {'content': [{'type': 'text', 'text': json.dumps(result, ensure_ascii=False)}],
                             'isError': not result.get('ok', False)})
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
                             'serverInfo': {'name': 'ai-bridge-mcp', 'version': '1.17.2'},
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
                self.error(rid, -32602, 'tool unavailable in this mode or bridge version (v1.17.2)')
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
        os.umask(0o077)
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
