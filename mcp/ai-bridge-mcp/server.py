#!/usr/bin/env python3
"""Pure stdio JSON-RPC 2.0 MCP bridge for multi-engine local coding agents.

Supports: codex, agy, claude (Claude Code), opencode, deepseek (DeepSeek Harness).
Zero third-party dependencies (Python 3.9+ standard library only).
"""
import argparse
import contextlib
import json
import math
import os
import re
import signal
import sys
import threading
import time
import uuid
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
RECEIPT_CONTRACT = ('Finish with one final non-fenced receipt block of at most 20 lines (each `field: value`, '
                    'no conflicting duplicate keys): ' + ', '.join(RECEIPT_FIELDS) + '.')
ACTION_CONTRACT = ('Perform only external actions explicitly granted by the user this turn in authorized_actions '
                   'below. This prompt contract has no OS enforcement. Before expensive work, preflight all needed '
                   'actions, including any omitted from required_actions. If a grant is missing, stop and report '
                   'landing_status: blocked, remote_side_effects: none and missing_authorization with the missing '
                   'actions. Requirements never grant permission. The remote-read and credentialed grants are '
                   'independent. Clients using required_actions must declare and obtain both for authenticated '
                   'remote reads. ')
LAND_CONTRACT = ('FULL-ACCESS HOST LANDING (NO SANDBOX, operator opt-in). ' + ACTION_CONTRACT +
                 'Use native Git to verify the worktree path, branch, base ancestry and HEAD of each candidate '
                 'against the listing before merging. Do not recreate internal bridge digests. The bridge verifies them. '
                 'Merge exactly the reviewed candidate worktrees below into the target branch, update any deferred shared '
                 'manifests, run post-merge joint verification, then leave clean, already-merged bridge worktrees intact '
                 'for the Leader to remove via worktree_cleanup(..., merged_only=True) after this landing settles with '
                 'landing_status: landed (at AI_BRIDGE_DEPTH=0, under a reacquired landing lock), or remove clean, '
                 'already-merged non-bridge worktrees via git worktree remove '
                 'plus git branch -d. Never read or mutate private bridge state files or invoke bridge tools under '
                 'AI_BRIDGE_DEPTH=1. Do not edit candidates except to resolve merge conflicts, and report every '
                 'integration edit. Check explicit grants for pushes, remote reads and deploys, load tests, '
                 'physical-device changes and credentialed operations. '
                 'Never print, copy, or exfiltrate secrets or credentials. Do not invoke other AI tools, spawn agents, or '
                 'use MCP bridges. If a pre-merge or landing gate fails before any remote side effect, stop with '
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
                   'external actions are eligible. ' + ACTION_CONTRACT +
                   'Never print or read credentials. Do not invoke other AI tools, spawn agents, or use MCP bridges. '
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
                                    description='Explicit override required on 3rd+ resume_worktree (resume_count >= 2); requires extra_rework_reason'),
            extra_rework_reason=prop('string', minLength=1, maxLength=worktree.EXTRA_REWORK_REASON_LIMIT,
                                     description='Short rationale required when allow_extra_rework=true (validated only, never written to metadata logs)'),
            timeout_sec=prop('number', exclusiveMinimum=0, maximum=1800, default=600))
ASK = dict(COMMON, cwd=PATH_PROP,
           timeout_sec=prop('number', exclusiveMinimum=0, maximum=900, default=150))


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
    tool('codex_worktree_cleanup', 'Alias of worktree_cleanup (retained for backwards compatibility).',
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
                       description='Short GO verdict, e.g. "GO: full review + codex_review, no P0/P1"')},
         ['repo_path', 'worktree_path', 'expected_digest', 'note']),
]

for _engine in runner.ENGINES:
    _ek = effort_key(_engine)
    _drop = 'effort' if _engine == 'codex' else 'reasoning_effort'
    _ask_props = {k: v for k, v in ASK.items() if k != _drop}
    _task_props = {k: v for k, v in TASK.items() if k != _drop}
    _start_props = dict(_task_props,
                        title=prop('string', minLength=1, maxLength=200,
                                   description='Optional short dashboard task title; defaults to neutral <engine>-task-<id> when omitted'),
                        timeout_sec=prop('number', exclusiveMinimum=0, maximum=7200, default=3600))
    _review_props = {'cwd': PATH_PROP, 'base': prop('string'), 'commit': prop('string'),
                     'uncommitted': prop('boolean'), 'since_snapshot': prop('string', minLength=1, maxLength=256),
                     'model': COMMON['model'], _ek: COMMON[_ek],
                     'instructions': prop('string', maxLength=131072),
                     'expected_digest': prop('string', minLength=71, maxLength=71,
                                             pattern=r'^sha256:[a-f0-9]{64}$',
                                             description='Optional candidate_digest from task output; fails fast on mismatch'),
                     'timeout_sec': prop('number', exclusiveMinimum=0, maximum=900, default=150)}
    TOOLS.extend([
        tool(_engine + '_ask', f'Ask {_engine} in a read-only sandbox. Recursive bridge calls are refused.',
             _ask_props, ['prompt', 'cwd'], True),
        tool(_engine + '_review', f'Independent read-only review via {_engine}. Choose at most one of base/commit/uncommitted/since_snapshot.',
             _review_props, ['cwd'], True),
        tool(_engine + '_review_start', f'Start detached read-only {_engine} review. ' + jobs.wait_hint(_engine),
             dict(_review_props, title=prop('string', minLength=1, maxLength=200),
                  timeout_sec=prop('number', exclusiveMinimum=0, maximum=1800, default=1200)), ['cwd'], True),
        tool(_engine + '_task', f'Run {_engine} synchronously in an owned isolated Git worktree. Never push or edit main workspace.',
             _task_props, ['prompt', 'repo_path']),
        tool(_engine + '_task_start', f'Start detached {_engine} task. Use {_engine}_task_cancel to stop. '
             + jobs.wait_hint(_engine),
             _start_props, ['prompt', 'repo_path']),
        tool(_engine + '_task_status', 'Compact progress and final summary only; no intermediate logs.',
             {'job_id': prop('string', minLength=1, maxLength=64),
              'wait_sec': prop('number', minimum=0, maximum=120, default=0)}, ['job_id'], True),
        tool(_engine + '_task_cancel', f'Cancel owned detached {_engine} task and settle its process group.',
             {'job_id': prop('string', minLength=1, maxLength=64),
              'graceful': prop('boolean', default=False),
              'drain_sec': prop('number', minimum=0, maximum=120, default=30)}, ['job_id']),
    ])
    if _engine in runner.FULL_ACCESS_ENGINES:
        _land_props = {'prompt': COMMON['prompt'], 'model': COMMON['model'], _ek: COMMON[_ek],
                       'repo_path': PATH_PROP,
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
            f'Verify forbids remote writes. Stop with {_engine}_task_cancel. ' + jobs.wait_hint(_engine),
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
        elif name == 'codex_worktree_cleanup':
            if 'codex' in enabled:
                selected.append(spec)
        elif name.split('_', 1)[0] in enabled:
            selected.append(spec)
    return selected


def tools_for(mode):
    specs = json.loads(json.dumps(_selected_tools(mode)))
    for spec in specs:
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
    schema = spec['inputSchema']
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
                if not math.isfinite(value) or not 0 <= value <= 120:
                    raise runner.BridgeError(key + ' outside allowed range')
            else:
                runner.timeout_value(value, rule['maximum'])


def review(engine, a, cancel):
    with jobs.active_sync_review(a['cwd'], engine) as tracker:
        owned = worktree.owned_worktree_paths(a['cwd'])
        if owned:
            with contextlib.ExitStack() as leases:
                for wt in owned:
                    leases.enter_context(worktree.hold_lease(wt, exclusive=False, nonblocking=True))
                if worktree.owned_worktree_paths(a['cwd']) != owned:
                    raise runner.BridgeError('worktree ownership changed before review')
                worktree._assert_owned_manifests_idle(owned)
                jobs._assert_no_conflicting_writer(owned)
                ctx = jobs.prepare_review(engine, a)
                res = jobs.run_review(ctx, CONTRACT, cancel=cancel)
                tracker.finish(res)
                return res
        jobs._assert_no_conflicting_writer(jobs._unowned_conflict_targets(a['cwd']))
        ctx = jobs.prepare_review(engine, a)
        res = jobs.run_review(ctx, CONTRACT, cancel=cancel)
        tracker.finish(res)
        return res


def execute(name, a, cancel=None):
    runner.depth()
    spec = next(t for t in TOOLS if t['name'] == name)
    validate(spec, a)
    if name in ('worktree_cleanup', 'codex_worktree_cleanup'):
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
    if action == 'review_start':
        return jobs.start_review(engine, a, CONTRACT)
    if action == 'review':
        return review(engine, a, cancel)
    if action == 'task_start':
        return jobs.start(engine, a, CONTRACT)
    if action == 'task_status':
        return jobs.status(a['job_id'], a.get('wait_sec', 0), engine, cancel)
    if action == 'task_cancel':
        return jobs.cancel(a['job_id'], engine, graceful=a.get('graceful', False), drain_sec=a.get('drain_sec', 30))
    if action == 'task':
        runner.resource_controls()
    ek = effort_key(engine)
    model, effort = runner.selection(engine, a.get('model'), a.get(ek))
    prompt = CONTRACT + '\n' + a['prompt']
    if action == 'ask':
        return runner.run_engine(engine, prompt, runner.cwd_path(a['cwd']), a.get('timeout_sec', 150),
                                 model=model, effort=effort, write=False, cancel=cancel)
    # Pre-check write opt-ins before creating a worktree on synchronous tasks.
    if engine == 'opencode' and os.environ.get('AI_BRIDGE_ALLOW_UNSANDBOXED_WRITE') != '1':
        raise runner.BridgeError('opencode write tasks require AI_BRIDGE_ALLOW_UNSANDBOXED_WRITE=1')
    if engine == 'deepseek':
        runner.require_deepseek_profile(write=True)
    worktree.validate_resume_args(a)
    with contextlib.ExitStack() as leases:
        if 'resume_worktree' in a:
            path = a['resume_worktree']
            leases.enter_context(worktree.hold_ancestor_leases(path))
            if jobs.active_job_for_worktree(path):
                raise runner.BridgeError('worktree has active or unsettled job')
            jobs.drain_worktree_resume_rollbacks(path)
            record = worktree.prepare_resume(a['repo_path'], path, a['expected_digest'],
                                             allowed_paths=a.get('allowed_paths'),
                                             allow_extra_rework=a.get('allow_extra_rework', False),
                                             extra_rework_reason=a.get('extra_rework_reason'))
        else:
            record = worktree.create(a['repo_path'], a.get('base_ref', 'HEAD'), a.get('branch_name'),
                                     a.get('worktree_root'), allowed_paths=a.get('allowed_paths'))
            leases.enter_context(worktree.hold_lease(record['worktree_path']))
        result = dict(ok=False, exit_code=None, timed_out=False, duration_ms=0,
                      worktree_path=record['worktree_path'], branch_name=record['branch_name'], base_sha=record['base_sha'])
        result.update({key: record[key] for key in jobs.RESUME_FIELDS + jobs.RESUME_OPTIONAL_FIELDS if key in record})
        if record.get('allowed_paths'):
            result['allowed_paths'] = record['allowed_paths']
        allowed = record.get('resume_allowed_paths', record.get('allowed_paths'))
        scope_note = ('\nAllowed write paths: ' + ', '.join(allowed) if allowed else '')
        sync_job_name = pc.job_object_name(uuid.uuid4().hex) if pc.IS_WINDOWS else None
        spawned = {'pid': None, 'identity': None}
        run_unsettled = False
        began = False
        try:
            worktree.begin_run(record['worktree_path'], job_name=sync_job_name)
            began = True
            run_unsettled = pc.IS_WINDOWS  # Keep the Job name on interruption during launch.

            def _on_spawn(pid, identity=None):
                spawned.update(pid=pid, identity=identity)
                worktree.record_run_pgid(record['worktree_path'], pid, job_name=sync_job_name, identity=identity)

            try:
                result.update(runner.run_engine(
                    engine, prompt + '\nOnly edit this isolated worktree: ' + record['worktree_path'] + scope_note,
                    record['worktree_path'], a.get('timeout_sec', 600),
                    model=model, effort=effort, write=True, cancel=cancel, on_spawn=_on_spawn, job_name=sync_job_name))
                result['summary'] = result.pop('answer', '')
                run_unsettled = bool(result.get('unsettled'))
            except Exception:
                run_unsettled = spawned['pid'] is not None
                result.update(ok=False, error='task runner failed; worktree identity retained for recovery')
                if run_unsettled:
                    result.update(unsettled=True, unsettled_pgid=spawned['pid'])
        except Exception:
            result.update(ok=False, error='failed to persist conservative worktree state before launch')
        finally:
            try:
                if began:
                    worktree.end_run(record['worktree_path'], unsettled=run_unsettled,
                                     pgid=result.get('unsettled_pgid') or spawned['pid'],
                                     job_name=sync_job_name, identity=spawned['identity'])
                if record.get('resumed') and spawned['pid'] is None and not run_unsettled:
                    jobs._rollback_unused_resume(record)
            except Exception:
                result.update(ok=False, unsettled=True, error='failed to persist worktree state; owned worktree retained')
                if spawned['pid'] is not None:
                    result['unsettled_pgid'] = result.get('unsettled_pgid') or spawned['pid']
            try:
                result.update(worktree.stats(record))
                if record.get('resumed') and spawned['pid'] is not None:
                    jobs.add_resume_delta(result, record)
            except Exception:
                result['ok'] = False
                if not result.get('unsettled'):
                    result['error'] = 'worktree statistics failed; worktree identity retained for recovery'
        if result.get('unsettled'):
            result.update(ok=False, cleaned=False, cleanup_error='subprocess group unsettled; owned worktree retained')
    if not result.get('unsettled') and not record.get('resumed') and not a.get('keep_worktree', True):
        try:
            worktree.cleanup(record['repo_path'], record['worktree_path'], record['branch_name'])
            result['cleaned'] = True
        except Exception:
            result.update(ok=False, cleaned=False, cleanup_error='cleanup failed; owned worktree retained for recovery')
    return result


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
        try:
            result = execute(name, arguments, event)
        except runner.BridgeError as exc:
            result = {'ok': False, 'error': str(exc)}
        except Exception:
            result = {'ok': False, 'error': 'internal bridge error (details suppressed for credential safety)'}
        try:
            if name not in ('workspace_status', 'candidate_inspect'):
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
                with jobs._workspace_state():
                    pass
            except (runner.BridgeError, OSError, ValueError) as exc:
                self.error(rid, -32000, 'bridge state directory error: ' + str(exc))
                return
            self._pending_handshake = {'mode': self.mode, 'framing': self.transport.framing,
                                       'offered': params['protocolVersion'], 'negotiated': version}
            self.initialized = True
            self.reply(rid, {'protocolVersion': version, 'capabilities': {'tools': {'listChanged': False}},
                             'serverInfo': {'name': 'ai-bridge-mcp', 'version': '1.10.0'},
                             'instructions': 'Local isolated multi-agent bridge. Never invoke recursively.'})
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
                available = [t['name'] for t in _selected_tools(self.mode)]
            except runner.BridgeError as exc:
                self.error(rid, -32000, 'invalid bridge configuration: ' + str(exc))
                return
            if name not in available:
                self.error(rid, -32602, 'tool unavailable in this mode')
                return
            with self.lock:
                if len(self.active) >= 2 or rid in self.active:
                    self.error(rid, -32000, 'bridge busy or duplicate request id')
                    return
                event = threading.Event()
                self.active[rid] = event
            self.threads = [t for t in self.threads if t.is_alive()]
            thread = threading.Thread(target=self.call, args=(rid, name, args, event))
            self.threads.append(thread)
            thread.start()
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
