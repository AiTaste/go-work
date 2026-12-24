"""Offline, opt-in quarantine of narrowly identified legacy bridge records."""
import sys

sys.dont_write_bytecode = True

import argparse
import contextlib
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import time
import uuid

import platform_compat as pc
import state_inspect as si


RECENT = 'jobs/recent.json'
JOURNAL = 'doctor/journal.json'
HEX64 = re.compile('[0-9a-f]{64}')
FIELDS = ('repo_path', 'worktree_path', 'branch_name', 'base_sha')
# v1.4.2 jobs.compact_result omitted ok and terminal_status. Never synthesize either.
OLD_RESULT = frozenset("""
    head_sha log_path cleaned exit_code timed_out unsettled candidate_digest content_digest
    changed_files_count ignored_new_count out_of_scope_count scope_ok summary diff_stat
    status_short commits changed_files allowed_paths out_of_scope_files ignored_new_entries
""".split())
OLD_JOB = frozenset("""
    job_id engine status phase model reasoning_effort started_at started_epoch updated_at
    recent_events changed_files_count timeout_sec title repo_path worktree_path branch_name
    base_sha allowed_paths worker_pid worker_identity worker_ready cli_pid cli_identity finished_epoch
""".split())


class Refused(Exception):
    """Only fixed, non-sensitive messages may be shown to the operator."""


def require(condition, reason='unsafe_or_ambiguous'):
    if not condition:
        raise Refused(reason)


def encode(value):
    return json.dumps(value, sort_keys=True, separators=(',', ':'), allow_nan=False).encode()


def digest(raw):
    return hashlib.sha256(raw).hexdigest()


def decode(raw):
    def unique(items):
        result = dict(items)
        require(len(items) == len(result), 'duplicate_json_key')
        return result

    value = json.loads(raw.decode('utf-8'), object_pairs_hook=unique)
    encode(value)  # Reject nonfinite numbers, including overflow.
    return value


def _load_legacy():
    global jobs, runner, worktree
    import jobs
    import runner
    import worktree


def root():
    _load_legacy()
    require(runner.STATE == worktree.STATE)
    require(pc.is_local_absolute_path(runner.STATE), 'local_state_required')
    return runner._resolve_top_os_alias(runner.STATE)


def private(pin):
    pc.verify_owner(pin.fd if pin.fd is not None else pin.final_path, is_dir=True)


def read_file(pin, name):
    before = pin.lstat(name)
    require(stat.S_ISREG(before.st_mode) and before.st_nlink == 1, 'unsafe_file')
    if pc.IS_WINDOWS:
        pc.verify_owner(Path(pin.final_path) / name, is_dir=False)
    else:
        require(before.st_uid == os.getuid() and not before.st_mode & 0o077, 'unsafe_file')
    raw = pin.read_regular_file(name, max_bytes=worktree.MAX_STATE_BYTES)
    after = pin.lstat(name)
    require(os.path.samestat(before, after) and before.st_mtime_ns == after.st_mtime_ns
            and len(raw) == before.st_size == after.st_size, 'receipt_changed')
    return raw


def read_path(path):
    with pc.open_pinned_dir(path.parent) as pin:
        private(pin)
        return read_file(pin, path.name)


def inventory():
    """Read without creating state, changing permissions, reconciling, or taking write locks."""
    _load_legacy()
    hashes, records, recent = {}, {}, None
    with jobs._workspace_state() as state:
        if state is None:
            return hashes, records, recent
        private(state)
        for area in ('jobs', 'worktrees', 'sync-reviews'):
            try:
                child = state.open_subdir(area)
            except FileNotFoundError:
                continue
            with child:
                private(child)
                for name in sorted(child.listdir()):
                    if not name.endswith('.json'):
                        continue
                    key = area + '/' + name
                    require(area != 'sync-reviews', 'drain_sync_reviews')
                    pattern = (r'[a-f0-9]{64}\.json' if area == 'worktrees'
                               else r'[a-f0-9]{32}(?:\.result)?\.json')
                    require(key == RECENT or re.fullmatch(pattern, name), 'unrecognized_record')
                    raw = read_file(child, name)
                    hashes[key] = digest(raw)
                    row = decode(raw)
                    if key == RECENT:
                        require(isinstance(row, list) and len(row) <= jobs.RECENT_INDEX_LIMIT
                                and all(isinstance(j, str) and jobs.JOB_ID.fullmatch(j) for j in row)
                                and len(set(row)) == len(row), 'invalid_recent')
                        recent = raw
                    else:
                        require(isinstance(row, dict), 'invalid_record')
                    records[key] = row
    return hashes, records, recent


def manifest_key(path):
    return 'worktrees/' + digest(pc.normalize_path_key(path).encode()) + '.json'


def owned(key, row):
    path = row['worktree_path']
    for value in (path, row['repo_path']):
        require(isinstance(value, str) and pc.is_local_absolute_path(value) and str(Path(value)) == value)
        worktree._reject_symlink_components(value)
    run_id = row.get('run_id')
    require(isinstance(run_id, str) and re.fullmatch('[a-f0-9]{16}', run_id)
            and Path(path).name == 'ai-bridge-' + run_id and manifest_key(path) == key
            and re.fullmatch('[0-9a-f]{40}', row['base_sha']), 'unowned_manifest')
    worktree.branch(row['branch_name'])
    require(row['state'] in ('active', 'removed', 'cleaned')
            and row.get('status', 'idle') in ('idle', 'removed', 'cleaned')
            and not any(k.startswith('unsettled') for k in row), 'manifest_busy')
    require(worktree._snapshot_key(row) == run_id)
    return run_id


def git_inventory(repo):
    root_path = worktree.repository(repo)
    common = worktree.git(root_path, 'rev-parse', '--git-common-dir')
    common = Path(root_path) / common
    worktree._reject_symlink_components(common)
    require(common.is_dir(), 'uncertain_git_inventory')
    # for-each-ref can exit zero while warning that broken refs were skipped.
    probe = subprocess.run(
        [worktree._git_binary(), *worktree.git_config_args(repo), '-C', repo,
         'for-each-ref', '--format=%(refname)', 'refs/heads', 'refs/ai-bridge-snap'],
        stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        env=worktree.safe_git_env(), timeout=30)
    require(not probe.returncode and not probe.stderr, 'uncertain_git_refs')
    return common, set(probe.stdout.decode('utf-8').splitlines()), jobs._registered_worktrees(repo)


def absent(key, row, cache):
    run_id = owned(key, row)
    path, repo = row['worktree_path'], row['repo_path']
    require(worktree._worktree_missing(path), 'worktree_present')
    if repo not in cache:
        cache[repo] = git_inventory(repo)
    common, refs, registered = cache[repo]
    require(not any(jobs._paths_same_entry(path, other) for other in registered), 'registered_worktree')
    branch = 'refs/heads/' + row['branch_name']
    prefix = worktree.SNAPSHOT_REF_PREFIX + run_id
    # Include dangling loose symrefs, which for-each-ref can silently omit.
    for name in (branch, prefix):
        worktree._reject_symlink_components(common / name)
        require(name not in refs and not any(r.startswith(name + '/') for r in refs)
                and worktree._worktree_missing(common / name), 'surviving_branch_or_snapshot')


def old_pair(jid, job, result):
    require(set(job) <= OLD_JOB and set(result) <= OLD_RESULT and job['job_id'] == jid
            and job.get('engine') in runner.ENGINES and job['status'] == job.get('phase') == 'done'
            and job.get('worker_ready') is True and jobs._has_active_ownership(job)
            and type(result.get('exit_code')) is int and result['exit_code'] == 0
            and result.get('timed_out') is False and result.get('unsettled', False) is False
            and result.get('cleaned', True) is True and isinstance(result.get('summary'), str)
            and result['summary'].strip(), 'ambiguous_pair')
    inactive(job)


def inactive(job):
    for role in ('worker', 'cli'):
        pid = job.get(role + '_pid')
        birth = job.get(role + '_identity')
        require(type(pid) is int and 1 < pid < 2**31 and isinstance(birth, str) and birth.strip(),
                'unknown_process')
        # Avoid probing process environments when a group still has members.
        require(not jobs.pid_alive(pid) and not jobs.pgroup_alive(pid), 'live_or_unknown_process')
    require(jobs.worker_state(job) == jobs.worker_group_state(job) == jobs.cli_group_state(job) == 'dead',
            'live_or_unknown_process')


def legacy_manifest(key, row, cache):
    require(row['state'] == 'active' and row.get('status') == 'idle'
            and set(row) <= set(FIELDS) | {'state', 'status', 'run_id', 'allowed_paths', 'snapshot_key',
                                           'snapshot_refs', 'latest_snapshot_ref', 'resume_count'}
            and 'snapshot_oids' not in row, 'ambiguous_manifest')
    refs = row['snapshot_refs']
    require(isinstance(refs, list) and refs and type(row['resume_count']) is int
            and row['resume_count'] == len(refs) and row['latest_snapshot_ref'] == refs[-1]
            and all(ref == f"refs/ai-bridge-snap/{row['run_id']}/{i}"
                    for i, ref in enumerate(refs, 1)), 'ambiguous_snapshot_history')
    absent(key, row, cache)
    require(worktree._branch_and_snapshots_absent(row['repo_path'], row['branch_name'], row),
            'surviving_branch_or_snapshot')


def related_locks(rows, paths, pairs, ids):
    """Include enclosing worktree leases and jobs pointing at any selected path."""
    leases = set()
    targets = set()
    for path in paths:
        target = Path(path)
        targets.add(pc.normalize_path_key(target))
        leases.add(Path(manifest_key(target)).stem)
        for parent in target.parents:
            key = manifest_key(parent)
            if key in rows:
                require(rows[key].get('state') == 'active' and rows[key].get('status', 'idle') == 'idle',
                        'ambiguous_ancestor')
                leases.add(Path(key).stem)
    locks = set(pairs)
    for jid in ids:
        if not targets or jid in locks:
            continue
        job = rows['jobs/' + jid + '.json']
        if job.get('mode') == 'ask':
            references = [jobs._workspace_path(job.get('cwd'))]
        else:
            references = jobs._workspace_job_targets(job)
        if any(pc.normalize_path_key(p) in targets for p in references):
            inactive(job)
            locks.add(jid)
    return sorted(leases), sorted(locks)


def directory_id(path):
    info = os.stat(path)
    return [info.st_dev, info.st_ino]


def _repo_scope(repo):
    if repo is None:
        return None
    require(pc.is_local_absolute_path(repo), 'local_repo_required')
    worktree._reject_symlink_components(repo)
    return worktree.repository(repo)


def plan(image=None, repo=None):
    _load_legacy()
    repo = _repo_scope(repo)
    hashes, rows, recent = inventory() if image is None else image
    cache, blocked, paths = {}, {}, set()
    pairs, manifests = [], []
    ids = sorted({key.split('/')[1][:32] for key in rows if key.startswith('jobs/') and key != RECENT})
    require(all('jobs/' + jid + '.json' in rows for jid in rows.get(RECENT, [])), 'orphan_recent')
    unsafe_paths = set()
    for jid in ids:
        key = 'jobs/' + jid
        job, result = rows.get(key + '.json'), rows.get(key + '.result.json')
        require(job is not None, 'orphan_result')
        require(job.get('job_id') == jid and jobs._job_meta_valid(job), 'invalid_job')
        require(job['status'] in jobs.TERMINAL and not jobs._pending_recovery(job)
                and not job.get('unsettled'), 'drain_jobs')
        if repo is not None:
            jobs._workspace_job_targets(job)
            source = job.get('repo_path') or job.get('cwd')
            if not pc.paths_equal(source, repo):
                continue
        if result is None and job['status'] != 'done':
            continue
        if result is not None and jobs._receipt_pair_valid(job, result):
            continue
        try:
            require(result is not None, 'missing_result')
            old_pair(jid, job, result)
            path = job['worktree_path']
            mp = manifest_key(path)
            record = rows.get(mp)
            require(record and all(job[k] == record[k] for k in FIELDS), 'unowned_job')
            worktree.validate_snapshot_metadata(record)
            absent(mp, record, cache)
            paths.add(path)
            pairs.append(jid)
        except (Refused, KeyError, *jobs._STATE_ERRORS) as exc:
            blocked[jid] = str(exc) if isinstance(exc, Refused) else 'unverifiable_job'
            if isinstance(job.get('worktree_path'), str):
                unsafe_paths.add(job['worktree_path'])

    for key, row in rows.items():
        if not key.startswith('worktrees/') or row.get('state') in ('removed', 'cleaned'):
            continue
        require(row.get('state') not in ('creating', 'removing', 'in_use', 'unsettled'), 'drain_worktrees')
        if repo is not None:
            require(row.get('status', 'idle') == 'idle', 'drain_worktrees')
            if not pc.paths_equal(jobs._workspace_path(row.get('repo_path')), repo):
                continue
        try:
            worktree.validate_snapshot_metadata(row)
            continue
        except jobs._STATE_ERRORS:
            pass
        try:
            require(row.get('worktree_path') not in unsafe_paths, 'ambiguous_job')
            legacy_manifest(key, row, cache)
            manifests.append(Path(key).stem)
            paths.add(row['worktree_path'])
        except (Refused, KeyError, *jobs._STATE_ERRORS) as exc:
            blocked[Path(key).stem] = str(exc) if isinstance(exc, Refused) else 'unverifiable_manifest'

    require(not any(rows['jobs/' + j + '.json']['worktree_path'] in unsafe_paths for j in pairs),
            'conflicting_jobs')
    leases, locks = related_locks(rows, paths, pairs, ids)
    git_dirs = {repo: directory_id(common) for repo, (common, _, _) in cache.items()}
    public = dict(job_ids=pairs, manifest_ids=manifests, blocked=blocked,
                  recent_removed=[j for j in rows.get(RECENT, []) if j in pairs])
    if repo is not None:
        public['repo'] = repo
    return dict(version=1, state=str(root()), inventory=digest(encode(hashes)),
                state_id=directory_id(root()) if hashes else None, git_identity=digest(encode(git_dirs)),
                leases=leases, job_locks=locks, **public), recent


def changes(data):
    for jid in data['job_ids']:
        yield 'jobs/' + jid + '.result.json'
        yield 'jobs/' + jid + '.json'
    for mid in data['manifest_ids']:
        yield 'worktrees/' + mid + '.json'


def token(data):
    return digest(encode(data))


def sync_dir(directory):
    if not pc.IS_WINDOWS:
        with pc.open_pinned_dir(directory) as pin:
            os.fsync(pin.fd)


def publish(path, raw):
    require(len(raw) <= worktree.MAX_STATE_BYTES, 'oversized_journal')
    pc.atomic_write_bytes(path, raw)
    sync_dir(path.parent)


def update_recent(expected, replacement):
    path = root() / RECENT
    require(read_path(path) == expected, 'recent_changed')
    publish(path, replacement)


def move(src, dst):
    # Both parents are private, fixed directories. Pin them across the rename.
    with pc.open_pinned_dir(src.parent) as source, pc.open_pinned_dir(dst.parent) as target:
        private(source)
        private(target)
        try:
            target.lstat(dst.name)
        except FileNotFoundError:
            pass
        else:
            raise Refused('destination_occupied')
        if pc.IS_WINDOWS:
            os.rename(src, dst)
        else:
            os.rename(src.name, dst.name, src_dir_fd=source.fd, dst_dir_fd=target.fd)
            os.fsync(target.fd)
            os.fsync(source.fd)


def journal():
    try:
        raw = read_path(root() / JOURNAL)
    except FileNotFoundError:
        return None
    entry = decode(raw)
    data = entry['plan']
    require(entry['phase'] in ('pending', 'committed', 'rolled_back')
            and jobs.JOB_ID.fullmatch(entry['backup']) and data['version'] == 1
            and data['state'] == str(root()) and data['state_id'] == directory_id(root())
            and entry['token'] == token(data)
            and all(jobs.JOB_ID.fullmatch(j) for j in data['job_ids'] + data['job_locks'])
            and set(data['job_ids']) <= set(data['job_locks'])
            and set(data['manifest_ids']) <= set(data['leases'])
            and all(HEX64.fullmatch(m) for m in data['manifest_ids'] + data['leases'])
            and all(j in data['job_ids'] for j in data['recent_removed']), 'invalid_journal')
    return entry


def mark(entry, phase):
    publish(root() / JOURNAL, encode(dict(entry, phase=phase)))


@contextlib.contextmanager
def locked(data):
    # Dispatch is held by the caller. Match the bridge's lease -> job order and
    # lock exact manifest keys even when recovering a now absent manifest.
    with contextlib.ExitStack() as stack:
        paths = [root() / 'worktrees' / (m + '.lease.lock') for m in data['leases']]
        paths += [root() / 'jobs' / (j + '.lock') for j in data['job_locks']]
        for path in paths:
            with pc.open_pinned_dir(path.parent) as pin:
                private(pin)
            fd = pc.open_lock_file(path)
            stack.callback(os.close, fd)
            pc.verify_owner(fd, is_dir=False)
            require(os.fstat(fd).st_nlink == 1, 'unsafe_lock')
            pc.lock_file(fd, exclusive=True, nonblocking=True)
            stack.callback(pc.unlock_file, fd)
        yield


def filtered(raw, data):
    return encode([jid for jid in decode(raw) if jid not in data['job_ids']])


def check_image(entry, *, recheck=False):
    """Reconstruct the preimage without writing. Refuse collisions, losses or drift."""
    data = entry['plan']
    hashes, rows, recent = inventory()
    backup = root() / 'doctor' / entry['backup']
    moved = []
    original = None
    with pc.open_pinned_dir(backup) as pin:
        private(pin)
        names = set(pin.listdir())
        for key in changes(data):
            name = Path(key).name
            if name in names:
                require(key not in hashes, 'recovery_collision')
                raw = read_file(pin, name)
                hashes[key] = digest(raw)
                if recheck:
                    rows[key] = decode(raw)
                moved.append(key)
            else:
                require(key in hashes, 'missing_backup')
        if data['recent_removed']:
            original = read_file(pin, 'recent.json')
            require(recent in (original, filtered(original, data)), 'recent_changed')
            hashes[RECENT] = digest(original)
            rows[RECENT] = decode(original)
    require(digest(encode(hashes)) == data['inventory'], 'inventory_changed')
    if recheck:
        # Revalidate even the archived rows under their original locks. Do not
        # restore stale ownership over a newly created worktree or surviving ref.
        reconstructed, _ = plan((hashes, dict(sorted(rows.items())), original or recent), repo=data.get('repo'))
        require(reconstructed == data, 'recovery_plan_changed')
    return moved, original, recent


def rollback(entry, *, recheck=False):
    moved, original, recent = check_image(entry, recheck=recheck)
    backup = root() / 'doctor' / entry['backup']
    if entry['phase'] == 'committed':
        mark(entry, 'pending')
    if recent != original and original is not None:
        update_recent(recent, original)
    for key in reversed(moved):
        move(backup / Path(key).name, root() / key)
    require(not check_image(entry)[0], 'rollback_incomplete')
    mark(entry, 'rolled_back')


def archive(data, recent):
    area = pc.ensure_private_dir(root() / 'doctor')
    sync_dir(root())
    backup = area / uuid.uuid4().hex
    require(worktree._worktree_missing(backup))
    pc.ensure_private_dir(backup)
    sync_dir(area)
    entry = dict(backup=backup.name, token=token(data), phase='pending', plan=data)
    if data['recent_removed']:
        publish(backup / 'recent.json', recent)
    mark(entry, 'pending')
    try:
        for key in changes(data):
            move(root() / key, backup / Path(key).name)
        if data['recent_removed']:
            update_recent(recent, filtered(recent, data))
        moved, old, current = check_image(entry)
        require(moved == list(changes(data)) and (old is None or current == filtered(old, data)))
        mark(entry, 'committed')
    except (Exception, KeyboardInterrupt):
        # An interruption during rollback leaves the durable pending journal.
        rollback(entry)
        raise
    return backup.name


def report(data):
    return {key: data[key] for key in ('job_ids', 'manifest_ids', 'recent_removed', 'blocked')}


def run(apply=None, recover=None, user_authorized=False, repo=None):
    _load_legacy()
    repo = _repo_scope(repo)
    prior = journal()
    if prior and prior['plan'].get('repo') != repo:
        require(prior['phase'] != 'pending' and recover is None, 'transaction_scope_mismatch')
    if apply is None and recover is None:
        if prior and prior['phase'] == 'pending':
            return dict(ok=False, mode='preview', error='recovery_required', recover_token=prior['token'],
                        job_ids=prior['plan']['job_ids'], manifest_ids=prior['plan']['manifest_ids'])
        data, _ = plan(repo=repo)
        result = dict(ok=True, mode='preview', token=token(data) if data['leases'] else None, **report(data))
        if prior and prior['phase'] == 'committed' and prior['plan'].get('repo') == repo:
            result.update(recover_token=prior['token'], backup='doctor/' + prior['backup'])
        return result
    reviewed = recover if recover is not None else apply
    require(user_authorized is True and HEX64.fullmatch(reviewed), 'authorization_required')
    require((apply is None) != (recover is None), 'choose_one_action')
    if apply is not None:
        require(not prior or prior['phase'] != 'pending', 'recovery_required')
        data, _ = plan(repo=repo)
        require(data['leases'] and token(data) == reviewed, 'plan_changed')
    else:
        require(prior and prior['phase'] in ('pending', 'committed') and prior['token'] == reviewed,
                'no_matching_transaction')
        data = prior['plan']
        check_image(prior)
    with jobs.dispatch_locked():
        require(journal() == prior, 'journal_changed')
        with locked(data):
            if recover is not None:
                rollback(prior, recheck=True)
                return dict(ok=True, mode='recover', job_ids=data['job_ids'], manifest_ids=data['manifest_ids'])
            current, recent = plan(repo=repo)
            require(current == data, 'plan_changed')
            backup = archive(data, recent)
            return dict(ok=True, mode='apply', backup='doctor/' + backup, recover_token=reviewed,
                        **report(data))


MAX_ENTRIES = 5000
MAX_PER_DIR = 1000
MAX_DEPTH = 4
MAX_ISSUES = 100
MAX_TOOL_ENTRIES = 500


class _Scan:
    def __init__(self):
        self.deadline = time.monotonic() + 3.0
        self.entries = 0
        self.partial = self.truncated = self.stopped = False
        self.targets = []
        self.issues = 0

    def issue(self):
        if self.stopped or self.issues >= MAX_ISSUES:
            self.stop()
            return False
        self.issues += 1
        if self.issues >= MAX_ISSUES:
            self.stop()
        return True

    def stop(self):
        self.partial = self.truncated = self.stopped = True

    def available(self, deadline=None, *, reserved=False):
        if self.stopped:
            return False
        limit = self.deadline if deadline is None else min(self.deadline, deadline)
        if self.issues >= MAX_ISSUES or (not reserved and self.entries >= MAX_ENTRIES) or time.monotonic() >= limit:
            self.stop()
            return False
        return True

    def record(self, row):
        self.entries += 1
        if row.get('reason') == 'deadline':
            self.stop()
        if row['outcome'] in ('access_denied', 'unknown'):
            self.partial = True
        if row['outcome'] in ('ok', 'missing') and not row['warnings']:
            return
        path = row.get('failed_component', row['path'])
        reason = row['reason'] or row['warnings'][0]
        if any(t['path'] == path and t['reason'] == reason for t in self.targets):
            return
        if not self.issue():
            return
        action = {'owner_mismatch': 'review_owner', 'unsafe_permissions': 'review_permissions',
                  'broad_read_acl': 'review_permissions'}.get(reason, 'inspect_manually')
        self.targets.append(dict(path=path, kind=row['policy'], action=action, reason=reason,
                                 actual_owner=row['actual_owner'], expected_owner=row['expected_owner']))

    def check(self, path, policy, *, expected_type='dir', deadline=None):
        row = si.inspect_path(path, policy=policy, expected_type=expected_type,
                              deadline=self.deadline if deadline is None else deadline)
        self.record(row)
        return row


def _profile(repo, scan, domain):
    if repo is None or not scan.available():
        return {}
    local = Path(repo) / 'local'
    check = scan.check(local, 'ordinary_repo')
    if check['outcome'] != 'ok':
        if check['outcome'] != 'missing':
            scan.partial = True
        return {}
    try:
        si.remaining(scan.deadline)
        with pc.open_pinned_dir(local, verify_owner_check=not pc.IS_WINDOWS) as pin:
            si.remaining(scan.deadline)
            raw = si.read_pinned_file(pin, 'go-work.json', 256 * 1024, deadline=scan.deadline)
        si.remaining(scan.deadline)
        config = decode(raw)
        require(isinstance(config, dict))
        profile = config.get('host_profile', {})
        require(isinstance(profile, dict))
        for key in ('cache_and_temp_root', 'worktree_root'):
            if key in profile:
                value = profile[key]
                require(isinstance(value, str) and '\0' not in value and pc.is_local_absolute_path(value))
        return profile
    except FileNotFoundError:
        return {}
    except TimeoutError:
        scan.stop()
    except (Refused, OSError, ValueError, RecursionError):
        domain['config_error'] = 'unsafe_or_invalid_config'
        scan.partial = True
    return {}


def _inventory(pin, scan, domain, depth=0):
    """Count only metadata under runs. Flat names are hints, never cleanup authority."""
    if not scan.available():
        return
    budget = min(MAX_PER_DIR, MAX_ENTRIES - scan.entries)
    try:
        names = pin.listdir(max_entries=budget)
    except OSError:
        # The listing may have consumed its entire allowance before raising.
        scan.entries = min(MAX_ENTRIES, scan.entries + budget)
        scan.partial = scan.truncated = True
        if scan.entries >= MAX_ENTRIES:
            scan.stop()
        return
    # Reserve the entire batch before descending into any child.
    scan.entries += len(names)
    for name in names:
        if not scan.available(reserved=True):
            return
        try:
            st = pin.lstat(name)
            if stat.S_ISLNK(st.st_mode) or getattr(st, 'st_file_attributes', 0) & pc._REPARSE:
                scan.partial = True
                continue
            if not depth:
                if name.endswith('-gocache') or name.startswith('diag-'):
                    if not scan.issue():
                        return
                    domain['suspected_flat_residue'].append(name)
                if name != 'runs':
                    continue
            if stat.S_ISDIR(st.st_mode):
                if depth >= MAX_DEPTH:
                    scan.partial = scan.truncated = True
                    continue
                if not scan.available():
                    return
                with pin.open_subdir(name) as child:
                    _inventory(child, scan, domain, depth + 1)
            elif depth and stat.S_ISREG(st.st_mode):
                domain['runs_inventory']['file_count'] += 1
                domain['runs_inventory']['bytes'] += st.st_size
            else:
                scan.partial = True
        except (OSError, ValueError):
            scan.partial = True


def _roots(repo, worktree_root, scratch_root, scan):
    domain = dict(suspected_flat_residue=[], runs_inventory=dict(suspected=True, file_count=0, bytes=0))
    profile = _profile(repo, scan, domain)
    work = (worktree_root if worktree_root is not None else
            os.environ.get('AI_BRIDGE_WORKTREE_ROOT') or profile.get('worktree_root'))
    scratch = scratch_root if scratch_root is not None else profile.get('cache_and_temp_root')
    if work is not None and scan.available():
        domain['worktree_root'] = scan.check(work, 'bridge_private_dir')
        base = os.environ.get('AI_BRIDGE_WORKTREE_ROOT')
        target = Path(work)
        if (base and pc.is_local_absolute_path(base) and pc.is_local_absolute_path(work)
                and Path(base) in target.parents):
            intermediate = domain['worktree_parents'] = []
            for path in target.parents:
                if not scan.available():
                    break
                if len(intermediate) >= MAX_DEPTH:
                    scan.partial = scan.truncated = True
                    break
                intermediate.append(scan.check(path, 'bridge_private_dir'))
                if path == Path(base):
                    break
    if scratch is not None and scan.available():
        check = domain['scratch_root'] = scan.check(scratch, 'private_scratch_root')
        if check['outcome'] == 'ok' and scan.available():
            try:
                with pc.open_pinned_dir(Path(scratch)) as pin:
                    _inventory(pin, scan, domain)
            except (OSError, ValueError):
                scan.partial = True
        elif check['outcome'] != 'missing':
            scan.partial = True
    counts = domain['runs_inventory']
    counts['size_mb'] = round(counts['bytes'] / 1_000_000, 6)
    domain['suspected_flat_residue'].sort()
    return domain


def _tool_paths():
    home = Path.home()
    yield home / '.config/go-work', 'dir'
    yield home / '.codex', 'dir'
    yield home / '.gitconfig', 'file'
    if os.environ.get('GOMODCACHE'):
        yield Path(os.environ['GOMODCACHE']), 'dir'
    local = Path(os.environ.get('LOCALAPPDATA') or home / 'AppData/Local')
    yield local / 'npm-cache', 'dir'
    cli = home / '.gemini/antigravity-cli'
    yield cli, 'dir'
    yield cli / 'mcp', 'dir'
    yield cli / 'media_cas', 'dir'
    for path in (os.environ.get('GOPATH') or str(home / 'go')).split(os.pathsep):
        if path:
            yield Path(path), 'dir'


def _tools(scan):
    rows = []
    if not pc.IS_WINDOWS or not scan.available():
        return rows
    deadline = min(scan.deadline, time.monotonic() + 1.5)
    for index, (path, kind) in enumerate(_tool_paths()):
        if index >= MAX_TOOL_ENTRIES or not scan.available(deadline):
            scan.stop()
            break
        check = scan.check(path, 'tool_state', expected_type=kind, deadline=deadline)
        optional = path.parent.name == 'antigravity-cli' and path.name in ('mcp', 'media_cas')
        if not optional or check['outcome'] != 'missing':
            rows.append(check)
        if time.monotonic() >= deadline:
            scan.stop()
            break
    return rows


def check_env(repo=None, worktree_root=None, scratch_root=None):
    scan = _Scan()
    result = dict(ok=True, mode='check-env', process={}, state_tree=[], repo_and_locks=None,
                  worktree_and_scratch={}, tool_state=[])
    if scan.available():
        try:
            context = result['process'] = pc.windows_process_context()
            if context['admin_owner_risk']:
                context['warning'] = ('WARNING: Elevated process or Administrators ownership risk. '
                                      'Run the bridge as the intended non-elevated user.')
        except OSError:
            result['process']['warning'] = 'Process context unavailable'
            scan.partial = True
    if scan.available():
        state = pc.default_state_dir()
        result['state_tree'] = si.inspect_state_tree(state, include_by_repo=True, deadline=scan.deadline)
        for check in result['state_tree']:
            scan.record(check)
    config_repo = None
    if repo is not None and scan.available():
        report = result['repo_and_locks'] = si.inspect_repo_and_locks(repo, state, deadline=scan.deadline)
        for check in report['checks']:
            scan.record(check)
        scan.partial |= report['coverage'] == 'partial'
        scan.truncated |= report['truncated']
        if report['checks'] and report['checks'][0]['outcome'] == 'ok':
            config_repo = repo
    if scan.available():
        result['worktree_and_scratch'] = _roots(config_repo, worktree_root, scratch_root, scan)
    if scan.available():
        result['tool_state'] = _tools(scan)
    if time.monotonic() >= scan.deadline:
        scan.stop()
    guidance = dict(owner_template='<sid>', private_acl_sddl='O:<sid>D:P(A;OICI;FA;;;<sid>)(A;OICI;FA;;;SY)',
                    verify_note='Never trust icacls /C exit code 0 alone. Check for 0 failed files in English '
                                'or localized output, then re-run doctor.py --check-env.')
    result.update(coverage='partial' if scan.partial else 'complete', truncated=scan.truncated,
                  remediation=dict(targets=scan.targets, icacls_guidance=guidance))
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(
        prog='doctor.py', allow_abbrev=False,
        description='Read-only environment diagnostics and offline legacy receipt quarantine. '
                    'Drain and stop all bridge versions before quarantine. '
                    'Uses AI_BRIDGE_STATE_DIR or the normal local bridge state directory.',
        epilog="""python3 doctor.py                         # read-only JSON preview
python3 doctor.py --apply TOKEN --user-authorized
python3 doctor.py --recover TOKEN --user-authorized

Review job_ids (v1.4.2 done pairs missing ok), manifest_ids (idle v1.5
manifests missing snapshot_oids), recent_removed and blocked before approval.
Only listed actions move to private STATE/doctor/<backup>. Blocked items
remain and can still cause unknown status. Never changes Git resources.
After interruption preview again. Use recover_token to roll back the latest
pending or committed transaction before restarting. Changed state, unsafe
files or unclear ownership require manual investigation. Keep backups private.
Exit 0 means preview or action completed, 1 means refused or recovery needed,
2 means invalid CLI usage. A null preview token means no eligible actions.""",
        formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--repo', metavar='PATH', help='select one absolute repository root for preview, apply and recovery')
    actions = parser.add_mutually_exclusive_group()
    actions.add_argument('--check-env', action='store_true', help='inspect local state without changes')
    parser.add_argument('--worktree-root', metavar='PATH', help='worktree directory for --check-env')
    parser.add_argument('--scratch-root', metavar='PATH', help='scratch directory for --check-env')
    actions.add_argument('--apply', metavar='TOKEN', help='archive only the exact reviewed preview')
    actions.add_argument('--recover', metavar='TOKEN', help='restore original receipts and recent index')
    parser.add_argument('--user-authorized', action='store_true',
                        help='attest explicit user approval of this action and token')
    args = parser.parse_args(argv)
    if args.user_authorized != (args.apply is not None or args.recover is not None):
        parser.error('a write action requires both its token and --user-authorized')
    if args.check_env:
        result = check_env(args.repo, args.worktree_root, args.scratch_root)
    elif args.worktree_root is not None or args.scratch_root is not None:
        parser.error('root overrides require --check-env')
    else:
        result = _legacy(args)
    print(json.dumps(result, sort_keys=True))
    return 0 if result['ok'] else 1


def _legacy(args):
    try:
        _load_legacy()
    except (ImportError, OSError, ValueError, RuntimeError):
        return dict(ok=False, error='state_directory_unsafe', hint='Run doctor.py --check-env')
    try:
        result = run(args.apply, args.recover, args.user_authorized, args.repo)
    except Refused as exc:
        result = dict(ok=False, error=str(exc))
    except (KeyError, AttributeError, KeyboardInterrupt, *jobs._STATE_ERRORS):
        result = dict(ok=False, error='unsafe_busy_or_interrupted_preview_again')
    return result


if __name__ == '__main__':
    sys.exit(main())
