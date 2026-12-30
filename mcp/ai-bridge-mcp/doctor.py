"""Read-only v2 state and environment diagnostics."""
import sys

sys.dont_write_bytecode = True

import argparse
import hashlib
import json
import os
from pathlib import Path
import stat
import time

import platform_compat as pc
import state_inspect as si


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


MAX_ENTRIES = 5000
MAX_PER_DIR = 1000
MAX_DEPTH = 4
MAX_ISSUES = 100
MAX_TOOL_ENTRIES = 500
_LINUX_USERNS_CLONE_PATH = Path('/proc/sys/kernel/unprivileged_userns_clone')
_LINUX_APPARMOR_USERNS_PATH = Path('/proc/sys/kernel/apparmor_restrict_unprivileged_userns')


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


def _wait_cli():
    sep = ';' if pc.IS_WINDOWS else os.pathsep
    raw = os.environ.get('AI_BRIDGE_PATH') or os.environ.get('PATH', '')
    cleaned = sep.join(entry for entry in raw.split(sep) if entry and pc.is_local_absolute_path(entry))
    search_path = cleaned or sep.join(
        entry for entry in pc.default_system_path().split(sep)
        if entry and pc.is_local_absolute_path(entry)
    )
    command = 'ai-bridge-wait.cmd' if pc.IS_WINDOWS else 'ai-bridge-wait'
    found = pc.find_executable(command, search_path) if search_path else None
    if not found and pc.IS_WINDOWS and search_path:
        found = pc.find_executable('ai-bridge-wait', search_path)
    result = dict(command=command, found=bool(found), path=found)
    if not found:
        result['hint'] = 'Install the ai-bridge-wait shim onto PATH to avoid status polling.'
    return result


def _linux_sandbox(scan):
    """Report advisory user namespace settings without changing the host."""
    if not sys.platform.startswith('linux'):
        return None
    result = dict(platform='linux')
    for key, path, restricted in (
            ('unprivileged_userns_clone', _LINUX_USERNS_CLONE_PATH, b'0'),
            ('apparmor_restrict_unprivileged_userns', _LINUX_APPARMOR_USERNS_PATH, b'1')):
        if not scan.available():
            return None
        try:
            with path.open('rb', buffering=0) as stream:
                value = stream.read(64).strip()
        except FileNotFoundError:
            result[key] = 'not_present'
        except OSError:
            result[key] = 'unknown'
        else:
            if value in (b'0', b'1'):
                result[key] = 'warning' if value == restricted else 'ok'
            else:
                result[key] = 'unknown'
    return result if scan.available() else None


def check_env(repo=None, worktree_root=None, scratch_root=None):
    scan = _Scan()
    result = dict(ok=True, mode='check-env', process={}, state_tree=[], repo_and_locks=None,
                  worktree_and_scratch={}, tool_state=[], wait_cli=None, bridge_path=None, sandbox=None)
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
    if scan.available():
        result['wait_cli'] = _wait_cli()
    if scan.available():
        result['bridge_path'] = pc.inspect_bridge_path()
    if scan.available():
        result['sandbox'] = _linux_sandbox(scan)
    if time.monotonic() >= scan.deadline:
        scan.stop()
    guidance = dict(owner_template='<sid>', private_acl_sddl='O:<sid>D:P(A;OICI;FA;;;<sid>)(A;OICI;FA;;;SY)',
                    verify_note='Never trust icacls /C exit code 0 alone. Check for 0 failed files in English '
                                'or localized output, then re-run doctor.py --check-env.')
    result.update(coverage='partial' if scan.partial else 'complete', truncated=scan.truncated,
                  remediation=dict(targets=scan.targets, icacls_guidance=guidance))
    return result


def state_summary():
    """Summarize directory availability without reading receipts or initializing state."""
    checks = si.inspect_state_tree(pc.default_state_dir(), include_by_repo=True)
    if any(row['outcome'] not in ('ok', 'missing') for row in checks):
        return dict(ok=False, error='state_directory_unsafe', hint='Run doctor.py --check-env')
    return dict(ok=True, mode='state', version='v2', present=checks[1]['outcome'] == 'ok',
                directories={name: row['outcome'] for name, row in
                             zip((*si._STATE_DIRS, 'jobs/by-repo'), checks[2:])})


def main(argv=None):
    parser = argparse.ArgumentParser(prog='doctor.py', allow_abbrev=False,
                                     description='Read-only v2 state summary and environment diagnostics.')
    parser.add_argument('--repo', metavar='PATH', help='repository root for --check-env')
    parser.add_argument('--check-env', action='store_true', help='inspect local state without changes')
    parser.add_argument('--worktree-root', metavar='PATH', help='worktree directory for --check-env')
    parser.add_argument('--scratch-root', metavar='PATH', help='scratch directory for --check-env')
    args = parser.parse_args(argv)
    if args.check_env:
        result = check_env(args.repo, args.worktree_root, args.scratch_root)
    elif any(value is not None for value in (args.repo, args.worktree_root, args.scratch_root)):
        parser.error('root overrides require --check-env')
    else:
        result = state_summary()
    print(json.dumps(result, sort_keys=True))
    return 0 if result['ok'] else 1


if __name__ == '__main__':
    sys.exit(main())
