"""Offline Markdown, runtime schema, atomic lock and release script checks."""
import base64
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from urllib.parse import unquote, urlsplit


ROOT = Path(__file__).resolve().parents[2]
SKILL_DIR = ROOT / 'skills/go-work'
BRIDGE_DIR = ROOT / 'mcp/ai-bridge-mcp'
LINK_RE = re.compile(
    # Start at the destination so both links in a linked image are checked.
    r'\]\(\s*(<[^>]+>|(?:[^()\s]|\([^()\s]*\))+)(?:\s+["\'][^"\']*["\'])?\s*\)'
    r'|^[ \t]{0,3}\[[^\]]+\]:[ \t]*(<[^>]+>|\S+)', re.MULTILINE,
)
FENCE_RE = re.compile(
    r'^[ \t]*```([\w-]*)[ \t]*\n(.*?)^[ \t]*```[ \t]*$',
    re.MULTILINE | re.DOTALL,
)
BASH_ENV_PIN = '${GO_WORK_SHA:?Set GO_WORK_SHA to the verified v2.2.0 release commit SHA}'
POWERSHELL_ENV_PIN = '[string]$env:GO_WORK_SHA'
RELEASE_HEADINGS = {
    'README.md': "What's New in `v2.2.0`",
    'README.zh-CN.md': '`v2.2.0` 核心更新',
}


# Physical package and independently bounded runtime read sets (UTF-8 bytes).
FILE_CAPS = {
    'SKILL.md': 15000, 'references/setup.md': 15000,
    'references/host-local.md': 24000, 'references/handoff-and-tables.md': 22000,
    'references/host-windows.md': 7000, 'references/host-remote.md': 8000,
    'references/regress.md': 8000, 'references/retro.md': 8000,
    'references/mode-a-bridge.md': 28000,
    'references/mode-b-native.md': 15000, 'references/vcs-svn.md': 8000,
}
A, B, SVN, SETUP, WINDOWS, REMOTE = (
    'references/' + name + '.md' for name in
    ('mode-a-bridge', 'mode-b-native', 'vcs-svn', 'setup', 'host-windows', 'host-remote'))
HOT_SHARED = ('SKILL.md', 'references/host-local.md', 'references/handoff-and-tables.md')
READ_SET_CAPS = {
    'Git A hot': (HOT_SHARED + (A,), 75001),
    'Git B hot': (HOT_SHARED + (B,), 68000),
    'SVN B hot': (HOT_SHARED + (B, SVN), 75000),
    'Git A recovery': (('SKILL.md', A), 40000),
    'Git B recovery': (('SKILL.md', B), 27000),
    'SVN recovery': (('SKILL.md', B, SVN), 34000),
    'full package': (tuple(FILE_CAPS), 138000),
}
SHARED_FILES = set(FILE_CAPS) - {A, B, SVN}
MODE_FILES = {A, B, SVN}
# Inclusive release targets supplement the strict file and read-set caps.
RELEASE_MAX_BYTES = {
    'SKILL.md': 12528, SETUP: 12714,
    'references/host-local.md': 20807, 'references/handoff-and-tables.md': 16344,
    WINDOWS: 6079, REMOTE: 6065, 'references/regress.md': 7019, 'references/retro.md': 6823,
    A: 21400, B: 11290, SVN: 6509,
}
CURRENT_A_ONLY = ('state_preflight_failed', 'landing_lock_liveness', 'landing_lock_job_id',
                  'landing_lock_engine', 'model_launch_entered', '--check-env',
                  'ignored_new_count', 'ignored_new_entries', 'ignored_new_warning',
                  'delta_untracked_files', 'delta_untracked_count', 'review_evidence_mode')
GIT_B_ONLY = ('native-v2', 'unlock-stale')
SVN_OPS = r'\bsvn\b|svn_isolation|single-wc|SVN工作区'
EXCLUSIVE_NAMES = r'(?:mode-a-bridge|mode-b-native|vcs-svn)\.md'
BRIDGE_OPS = (
    r'workspace_status|candidate_inspect|candidate_approve|worktree_cleanup|\bdoctor\.py\b|'
    r'worktree_prepare_patch|worktree_seal_patch|(?a:\breview_mode\b)|review_evidence_mode|triage_overrides|docs_only_exempt|'
    r'dismissed_contrived|review_blockers|auto_cleanup_merged|cleanup_status|landing_confirmed|expected_patch_id|recovery_reason|'
    r'(?<!\w)(?:<(?:e|engine)>|codex|claude|agy|opencode|deepseek|engine|e|\*)_'
    r'(?:read|write|status|cancel|land_full_access)\b|'
    r'AI_BRIDGE_[A-Z_]+|candidate_digest|content_digest|reviewed_content_digest|'
    r'resume_worktree|since_snapshot|resume_scope_ok|snapshot_oids|'
    r'landing_lock_(?:managed|state|release_pending|owner_state|tampered)|'
    r'approval_release_pending|require_managed_lock|'
    r'receipt_(?:valid|missing_fields|invalid_fields|fields_present|truncated)|summary_truncated|'
    r'required_actions|authorized_actions|ai-bridge(?:-wait|-watch|-mcp|-snap)?|mcp_bridge|'
    r'mcp_servers|mcpServers|mcp\(\*\)'
)
NATIVE_CLEANUP = r'git\s+(?:-C\s+(?:"[^"\n]+"|\S+)\s+)?(?:worktree\s+remove|branch\s+-[dD]\b)'
NATIVE_OPS = r'native_idle|\.owner\.json|worktrees\.native|go-work-native|\bN[1-8]\b'
SHARED_OPS = (BRIDGE_OPS + '|' + NATIVE_OPS + '|' + NATIVE_CLEANUP + '|' +
              r'svn_isolation|single-wc|SVN工作区|'
              r'\bsvn\s+(?:info|status|diff|log|update|commit|checkout|propget|changelist)\b')
NATIVE_SECTION = '1-generic-native-execution-and-cli-capability-matrix'
NATIVE_HEADING = '## 1. Generic native execution and CLI capability matrix'
GIT_ONLY_HEADING = '## 2. Git-only native isolation'
PROTOCOL_ROUTES = {'Git + Mode A': A, 'Mode B': B, 'SVN only': SVN}

# Four-tuples: file, exact heading, actual structured field, exact neutral span.
# Each field is enforced below; no section-wide or whole-row exemptions.
ISOLATION_ALLOWLIST = (
    ('SKILL.md', '### Active protocols', 'route:Git + Mode A',
     '[mode-a-bridge.md](./references/mode-a-bridge.md)'),
    ('SKILL.md', '### Active protocols', 'route:Mode B',
     '[mode-b-native.md](./references/mode-b-native.md#' + NATIVE_SECTION + ')'),
    ('SKILL.md', '### Active protocols', 'route:SVN only',
     '[vcs-svn.md](./references/vcs-svn.md)'),
    ('SKILL.md', '### Active protocols', 'route-condition:SVN only', 'SVN'),
    (SETUP, '## 1. Config Schema (`~/.config/go-work/config.json`)', 'json:mode', '"mode": "auto"'),
    (SETUP, '## 1. Config Schema (`~/.config/go-work/config.json`)', 'json:mcp_bridge', '"mcp_bridge": "none"'),
    (SETUP, '## 1. Config Schema (`~/.config/go-work/config.json`)', 'json:host_integrator', '"host_integrator": "auto"'),
    (SETUP, '## 1. Config Schema (`~/.config/go-work/config.json`)', 'json:svn_isolation', '"svn_isolation": "auto"'),
    (B, '## 1. Generic native execution and CLI capability matrix', 'cli:codex', '-c mcp_servers={}'),
    (B, '## 1. Generic native execution and CLI capability matrix', 'cli:agy', '"mcpServers": {}'),
    (B, '## 1. Generic native execution and CLI capability matrix', 'cli:agy', 'permissions.deny: ["mcp(*)"]'),
    (B, '#### N1–N2 · Confirm trust and exclusive use', 'N2:config', 'mcp_bridge: "none"'),
    (B, '#### N3–N7 · Check the checkout, local files and outstanding work', 'N7:config', 'mcp_bridge != "none"'),
    (B, '#### N3–N7 · Check the checkout, local files and outstanding work', 'N7:public-refs',
     "git for-each-ref --format='%(refname)' 'refs/heads/ai-bridge' 'refs/heads/ai-bridge-*' 'refs/heads/ai-bridge-*/**' 'refs/ai-bridge-snap' 'refs/heads/go-work'"),
    (B, '#### N3–N7 · Check the checkout, local files and outstanding work', 'N7:basename', 'ai-bridge-*'),
    (B, '#### N3–N7 · Check the checkout, local files and outstanding work', 'N7:branch', 'refs/heads/ai-bridge/*'),
    (B, '#### N3–N7 · Check the checkout, local files and outstanding work', 'N7:branch', 'refs/heads/ai-bridge-*'),
)


def _normalize_text(text):
    return text.replace('\r\n', '\n')


def _section(text, heading):
    """Extract a section through the next heading of equal or higher level."""
    text = _normalize_text(text)
    match = re.search(r'^' + re.escape(heading) + r'\n', text, re.MULTILINE)
    if not match:
        return ''
    level = len(heading.split(' ', 1)[0])
    return re.split(r'^#{1,' + str(level) + r'} ', text[match.end():],
                    maxsplit=1, flags=re.MULTILINE)[0]


def _heading_lines(text):
    """Track the actual nearest heading; fenced examples cannot change context."""
    heading, fenced = '', False
    for line in _normalize_text(text).splitlines():
        if line.lstrip().startswith('```'):
            fenced = not fenced
        if not fenced and re.match(r'^#{1,6} ', line):
            heading = line
        yield heading, line


def _isolation_lines(name, body):
    """Remove only authorized spans within their actual list item/field/cell."""
    item, fence, json_depth = None, '', 0
    for heading, original in _heading_lines(body):
        line = original
        if re.match(r'^#{1,6} ', original) and not fence:
            item = None
        if not fence and re.match(r'^- ', original):
            match = re.match(r'^- \*\*(N[1-8])\b', original)
            item = match[1] if match else None
        if original.lstrip().startswith('```'):
            fence = '' if fence else original.strip()[3:]
            json_depth = 0
        for file, section, field, exact in ISOLATION_ALLOWLIST:
            if name != file or heading != section:
                continue
            kind, key = field.split(':')
            if kind == 'json':
                # A full key/value field in the config JSON fence only.
                match = re.fullmatch(r'(\s*)(' + re.escape(exact) + r')(,?\s*)', line)
                if (fence == 'json' and json_depth == 1 and match
                        and re.match(r'\s*"' + re.escape(key) + r'"\s*:', line)
                        and key in {'mode', 'mcp_bridge', 'host_integrator', 'svn_isolation'}):
                    line = match[1] + match[3]
            elif kind == 'cli':
                cells = line.split('|')
                if len(cells) == 6 and cells[1].strip() == '`' + key + '`':
                    cells[4] = cells[4].replace(exact, '', 1)
                    line = '|'.join(cells)
            elif (kind == 'N2' and key == 'config' and item == 'N2'
                  and original.startswith('- **N2 Exclusive use**')):
                line = line.replace(exact, '', 1)
            elif kind == 'N7' and item == 'N7':
                if key == 'config' and original.startswith('- **N7 Mixed mode and bridge residue**'):
                    line = line.replace(exact, '', 1)
                elif key == 'public-refs' and fence == 'text' and original.strip() == exact:
                    line = line.replace(exact, '', 1)
                elif key in {'basename', 'branch'} and original.startswith('  Inspect `git worktree list --porcelain -z` for candidate basename '):
                    fields = re.search(r'for candidate basename (?P<basename>.*?) or branch '
                                       r'(?P<branch>.*?)\. Match only the basename or branch,', line)
                    if fields:
                        start, end = fields.span(key)
                        line = line[:start] + line[start:end].replace('`' + exact + '`', '', 1) + line[end:]
            elif kind in {'route', 'route-condition'}:
                cells = line.split('|')
                if len(cells) == 4 and cells[1].strip() == key:
                    # Replace only the exact span in its designated cell. Other
                    # cells and appended execution prose stay visible.
                    cell = 2 if kind == 'route' else 1
                    cells[cell] = cells[cell].replace(exact, '', 1)
                    line = '|'.join(cells)
        if fence == 'json':
            structure = re.sub(r'"(?:\\.|[^"\\])*"', '', original)
            json_depth += structure.count('{') + structure.count('[') - structure.count('}') - structure.count(']')
        yield line


def _isolation_leaks(name, body):
    normalized = re.sub(r'\s+', ' ', '\n'.join(_isolation_lines(name, body))).casefold()
    if name == A:
        patterns = [SVN_OPS, NATIVE_OPS, NATIVE_CLEANUP, r'mode\s*b\b', r'mode-b-native\.md|vcs-svn\.md']
    elif name == B:
        patterns = [SVN_OPS, BRIDGE_OPS, r'mode\s*a\b', r'mode-a-bridge\.md|vcs-svn\.md']
    elif name == SVN:
        patterns = [BRIDGE_OPS, r'mode\s*a\b', EXCLUSIVE_NAMES]
    else:
        patterns = [SHARED_OPS, EXCLUSIVE_NAMES]
    leaks = [m.group() for pattern in patterns for m in re.finditer(pattern, normalized, re.IGNORECASE)]
    if name != A:
        leaks.extend(key for key in CURRENT_A_ONLY if key in normalized)
    git_only = _section(body, GIT_ONLY_HEADING).casefold() if name == B else ''
    # Count occurrences so a valid use in §2 cannot mask a duplicate in §1.
    leaks.extend(key for key in GIT_B_ONLY if normalized.count(key) > git_only.count(key))
    if re.search(r'vcs-and-mode-b\.md|VCS\s*§|HL\s*§3', body, re.IGNORECASE):
        leaks.append('stale reference')
    return leaks


def _runtime_edges(name, body):
    """Parse Markdown edges with source section, trigger and table-cell context."""
    body = _normalize_text(body)
    source = SKILL_DIR / name
    # Preserve line boundaries while removing fenced examples.
    visible = FENCE_RE.sub(lambda m: '\n' * m[0].count('\n'), body)
    contexts, offset = {}, 0
    for (heading, _), raw_line in zip(_heading_lines(visible), visible.splitlines(keepends=True)):
        contexts[offset] = heading
        offset += len(raw_line)
    for path, fragment, match in _links(visible):
        start = visible.rfind('\n', 0, match.start()) + 1
        end = visible.find('\n', match.end())
        line = visible[start:end if end != -1 else len(visible)]
        heading = contexts[start]
        cells = line.split('|') if line.startswith('|') else []
        condition = cells[1].strip() if len(cells) == 4 else None
        target = (source.parent / path).resolve() if path else source
        if not target.is_relative_to(SKILL_DIR):
            continue
        ref = target.relative_to(SKILL_DIR).as_posix()
        in_load_cell = bool(cells and match.start() - start >= len(cells[0]) + len(cells[1]) + 2)
        yield ref, fragment, heading, condition, in_load_cell, line


def _check_runtime_graph(documents):
    """Reject forbidden actual edges before any trigger selection or traversal."""
    generic = _section(documents[B], NATIVE_HEADING)
    generic_headings = {NATIVE_HEADING} | {heading for heading, _ in _heading_lines(generic) if heading}
    git_only_anchors = _anchors(GIT_ONLY_HEADING + '\n' + _section(documents[B], GIT_ONLY_HEADING))
    routes = {}
    for name, body in documents.items():
        for ref, fragment, heading, condition, in_cell, line in _runtime_edges(name, body):
            if name == B and ref == B and heading in generic_headings and fragment in git_only_anchors:
                raise ValueError('generic native §1 links to Git-only §2')
            if ref in MODE_FILES:
                if name == 'SKILL.md':
                    if (heading != '### Active protocols' or not in_cell
                            or PROTOCOL_ROUTES.get(condition) != ref or condition in routes):
                        raise ValueError(f'unconditional/invalid protocol route: {name}: {line}')
                    routes[condition] = (ref, fragment, line)
                elif ref != name:
                    raise ValueError(f'cross-protocol edge: {name} -> {ref}')
            if name in SHARED_FILES - {'SKILL.md'} and ref == SETUP:
                raise ValueError('shared reference bypasses cold routing')
    if set(routes) != set(PROTOCOL_ROUTES):
        raise ValueError('missing protocol routing cells')
    if routes['Mode B'][1] != NATIVE_SECTION or 'Git only: §2' not in routes['Mode B'][2]:
        raise ValueError('native route must bind generic §1; §2 is Git only')
    if 'native §1 only; never §2' not in routes['SVN only'][2]:
        raise ValueError('SVN must use native §1 only')


def _runtime_loads(documents, *, vcs='git', mode='a', cold=False,
                   windows=False, tier_r=False, regress=False, retro=False,
                   recovery=None):
    """Traverse actual edges selected by SOURCE triggers, never destination allowlists."""
    _check_runtime_graph(documents)
    if recovery == 'post-outage-native':
        mode = 'b'  # Frozen origin is resettled in its own separate context.
    elif recovery not in (None, 'single-origin', 'original-origin-resettlement'):
        raise ValueError('unknown recovery context')
    triggers = {
        'Git + Mode A': vcs == 'git' and mode == 'a', 'Mode B': mode == 'b',
        'SVN only': vcs == 'svn',
        'Onboarding/config edit/model warning/outage only': cold,
        'Bootstrap/criteria/handoff/closeout': recovery is None,
        'Landing/Verify/locks/Block 2': recovery is None,
        'Windows only': windows, 'Tier-R only': tier_r,
        '`/go-work regress` or Matrix maintenance': regress,
        '`/go-work retro`, accepted suggestion or natural-language retrospective request': retro,
    }
    found, pending = set(), ['SKILL.md']
    while pending:
        name = pending.pop()
        if name in found:
            continue
        found.add(name)
        body = documents[name]
        if recovery is not None and name != 'SKILL.md':
            # Minimal recovery restores active protocols. Operational links need
            # their resumed phase (bootstrap, landing, locks, etc.), not recovery.
            continue
        if name == B and vcs == 'svn':
            # SVN loads only generic native §1. Never follow Git-only §2 links.
            body = _section(body, NATIVE_HEADING)
        for ref, _, heading, condition, _, line in _runtime_edges(name, body):
            enabled = True
            if name == 'SKILL.md' and heading in {'### Active protocols', '### Shared and optional references'}:
                if condition not in triggers:
                    raise ValueError(f'unknown routing trigger: {condition}')
                enabled = triggers[condition]
            elif 'Only on Windows hosts load' in line:
                enabled = windows
            elif 'Tier-R' in line or 'Tier-R' in heading:
                enabled = tier_r
            elif 'completed [retro.md]' in line:
                enabled = retro
            if enabled and ref in documents:
                pending.append(ref)
    return found


# Bind bounds immediately to their field, or to that field's table Contract cell.
BOUND_FIELDS = ('default_call_cap', 'call_cap', 'AI_BRIDGE_REWORK_CAP', 'extra_rework_reason')
BOUND_RE = re.compile(r'(?<![\w])(?:' + '|'.join(BOUND_FIELDS) + r')(?![\w])')


def _bound_blocks(body):
    """Join wrapped prose without crossing paragraphs, list items or rows."""
    block = []
    for line in _normalize_text(body).splitlines():
        line = line.strip()
        standalone = re.match(r'(?:\||#{1,6}\s|`{3,}|~{3,})', line)
        new_item = re.match(r'(?:[-+*]|\d+[.)])\s+', line)
        if not line or standalone or new_item:
            if block:
                yield ' '.join(block)
                block = []
        if standalone:
            yield line
        elif line:
            block.append(line)
    if block:
        yield ' '.join(block)


def _field_bounds(body, field):
    bounds = []
    for line in _bound_blocks(body):
        fields = list(BOUND_RE.finditer(line))
        for index, match in enumerate(fields):
            if match[0] != field:
                continue
            end = fields[index + 1].start() if index + 1 < len(fields) else len(line)
            suffix = line[match.end():end]
            # A range anywhere in this field's clause is still a declaration;
            # punctuation or prose must not hide a stale range at another site.
            ranges = re.findall(r'(?<![\w.])[-+]?\d+\s*(?:\.\.|[-–])\s*[-+]?\d+(?!\w|\.\d|\.\.)', suffix)
            if ranges:
                bounds.extend(ranges)
                continue
            # A declaration starts in a table Contract cell, parentheses, or an
            # immediately adjacent numeric/cumulative clause. Ordinary references
            # are ignored; malformed declarations remain visible and fail.
            prefix = re.match(r'`?(?:\s*\|\s*|\s+\(\s*|\s+cumulative\s+|\s+(?=`?\d))', suffix)
            if prefix:
                value = suffix[prefix.end():].lstrip('`')
                token = re.match(r'[^\s,|);`]+', value)
                bounds.append(token[0] if token else '<missing>')
    return bounds


def _check_bound_sites(documents):
    for name, field, expected in (
            ('SKILL.md', 'call_cap', '1..150'),
            ('SKILL.md', 'default_call_cap', '1..150'),
            (SETUP, 'call_cap', '1..150'), (SETUP, 'default_call_cap', '1..150'),
            ('references/host-local.md', 'call_cap', '1..150'),
            (A, 'AI_BRIDGE_REWORK_CAP', '1..100'), (A, 'extra_rework_reason', '1..500')):
        bounds = _field_bounds(documents[name], field)
        if not bounds or any(bound != expected for bound in bounds):
            raise ValueError(f'{name}: {field}: expected {expected}, found {bounds}')
    # Check every current Skill file, including declarations outside required
    # sites. Historical CHANGELOG content is not part of this package inventory.
    for name in FILE_CAPS:
        body = _normalize_text(documents[name])
        for field in ('call_cap', 'default_call_cap'):
            bounds = _field_bounds(body, field)
            if any(bound != '1..150' for bound in bounds):
                raise ValueError(f'{name}: {field}: expected 1..150, found {bounds}')
        for match in re.finditer(r'"(default_call_cap|call_cap)"\s*:\s*([^,}\]\s]+)', body):
            if not re.fullmatch(r'\d+', match[2]) or not 1 <= int(match[2]) <= 150:
                raise ValueError(f'{name}: {match[1]}: JSON value must be an integer in 1..150: {match[2]}')


def _probe_env():
    """Keep probes isolated from the host CLI configuration on both platforms."""
    if sys.platform == 'win32':
        system = Path(os.environ['SYSTEMROOT'])
        return {'SYSTEMROOT': str(system), 'WINDIR': str(system), 'PATH': str(system / 'System32'),
                'USERPROFILE': str(Path.home()), 'TEMP': tempfile.gettempdir(),
                'TMP': tempfile.gettempdir(), 'PYTHONDONTWRITEBYTECODE': '1'}
    return {'PATH': '/usr/bin:/bin', 'HOME': str(Path.home()), 'TMPDIR': '/tmp',
            'PYTHONDONTWRITEBYTECODE': '1'}


def _anchors(text):
    # GitHub-style ATX headings, including Unicode text and duplicate suffixes.
    anchors = set()
    for title in re.findall(r'^#{1,6}[ \t]+(.+)$', FENCE_RE.sub('', _normalize_text(text)), re.MULTILINE):
        title = LINK_RE.sub('', title)
        base = re.sub(r'[^\w -]', '', title.strip().lower()).replace(' ', '-')
        slug, suffix = base, 0
        while slug in anchors:
            suffix += 1
            slug = f'{base}-{suffix}'
        anchors.add(slug)
    return anchors


def _links(text):
    for match in LINK_RE.finditer(FENCE_RE.sub('', _normalize_text(text))):
        raw = (match[1] or match[2]).strip('<>')
        target = urlsplit(raw)
        if not target.scheme and not target.netloc:
            yield unquote(target.path), unquote(target.fragment), match


# Each child must contend on the parent's initial lock before the run starts.
# Use the same directory and publish/verify a fresh owner token per acquisition.
PYTHON_WORKER = r"""
import sys
import time
from pathlib import Path

worker, lock_name, rounds = sys.argv[1:]
lock = Path(lock_name)
counter = Path('counter')

def win_retry(fn):
    for attempt in range(25):
        try:
            return fn()
        except PermissionError as exc:
            if sys.platform != 'win32' or getattr(exc, 'winerror', None) != 5 or attempt == 24:
                raise
            time.sleep(0.005)

for i in range(int(rounds)):
    token = f'{worker}-{i}'
    while True:
        try:
            lock.mkdir()
            break
        except (FileExistsError, PermissionError) as exc:
            if isinstance(exc, PermissionError) and (
                    sys.platform != 'win32' or getattr(exc, 'winerror', None) != 5):
                raise
            if i == 0:
                Path(worker + '.ready').touch()
            time.sleep(0.002)
    temp = lock / 'temp'
    owner = lock / 'owner'
    temp.write_text(token)
    win_retry(lambda: temp.replace(owner))
    try:
        value = int(counter.read_text())
        time.sleep(0.001)
        temp.write_text(f'{value + 1}\n')
        win_retry(lambda: temp.replace(counter))
    finally:
        if owner.read_text() != token:
            raise RuntimeError('owner changed')
        win_retry(lambda: owner.replace(worker + '.released'))
        win_retry(lock.rmdir)
"""

def _is_non_atomic_mkdir_version(version_text):
    """Detect uutils coreutils < 0.11.0 mkdir (e.g. Ubuntu 26.04), which can exit 0 on concurrent EEXIST."""
    for line in version_text.splitlines():
        if 'uutils' not in line.lower():
            continue
        match = (
            re.search(r'uutils[^0-9\n]*(\d+)\.(\d+)', line, re.IGNORECASE)
            or re.search(r'(?<!\S)(\d+)\.(\d+)(?:\.\d+)?\s*\(uutils', line, re.IGNORECASE)
        )
        if not match:
            return True
        return (int(match.group(1)), int(match.group(2))) < (0, 11)
    return False


def _mkdir_cli_is_non_atomic(env):
    if sys.platform == 'win32':
        return False
    mkdir_bin = shutil.which('mkdir', path=env.get('PATH')) or 'mkdir'
    probe = subprocess.run([mkdir_bin, '--version'], env=env, stdout=subprocess.PIPE,
                           stderr=subprocess.PIPE, text=True, timeout=5)
    return _is_non_atomic_mkdir_version(f'{probe.stdout}\n{probe.stderr}')


SHELL_WORKER = r"""
set -eu
worker=$1 lock=$2 rounds=$3 atomic_py=${4:-}
i=0
acquire() {
    if [ -n "$atomic_py" ]; then
        rc=0
        "$atomic_py" -I -B -c 'import os,sys
try:
    os.mkdir(sys.argv[1])
except FileExistsError:
    sys.exit(17)' "$lock" || rc=$?
        [ "$rc" -eq 0 ] && return 0
        [ "$rc" -eq 17 ] && return 1
        exit "$rc"
    else
        mkdir "$lock" 2>/dev/null
    fi
}
release() {
    IFS= read -r actual < "$lock/owner"
    [ "$actual" = "$token" ] || exit 2
    mv "$lock/owner" "$worker.released"
    rmdir "$lock"
}
while [ "$i" -lt "$rounds" ]; do
    token=$worker-$i
    until acquire; do
        if [ "$i" -eq 0 ]; then : > "$worker.ready"; fi
        sleep 0.005
    done
    printf '%s\n' "$token" > "$lock/temp"
    mv "$lock/temp" "$lock/owner"
    trap release 0
    IFS= read -r count < counter
    printf '%s\n' "$((count + 1))" > "$lock/temp"
    mv "$lock/temp" counter
    trap - 0
    release
    i=$((i + 1))
done
"""


class SkillConsistencyTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.raw_skill_files = {
            path.relative_to(SKILL_DIR).as_posix(): path.read_bytes()
            for path in sorted(SKILL_DIR.rglob('*'))
            if path.is_file()
        }
        cls.all_skill_files = {name: _normalize_text(raw.decode('utf-8'))
                               for name, raw in cls.raw_skill_files.items()}
        cls.documents = {
            name: text for name, text in cls.all_skill_files.items()
            if name.lower().endswith('.md')
        }
        cls.skill = cls.documents['SKILL.md']
        cls.setup = cls.documents['references/setup.md']
        cls.readmes = {
            name: (ROOT / name).read_text(encoding='utf-8')
            for name in ('README.md', 'README.zh-CN.md', 'mcp/ai-bridge-mcp/README.md')
        }
        cls.bridge = cls.readmes['mcp/ai-bridge-mcp/README.md']
        cls.changelog = (ROOT / 'CHANGELOG.md').read_text(encoding='utf-8')
        cls.markdown = {SKILL_DIR / name: text for name, text in cls.documents.items()}
        cls.markdown.update({ROOT / name: text for name, text in cls.readmes.items()})
        cls.markdown[ROOT / 'CHANGELOG.md'] = cls.changelog
        cls.markdown[ROOT / 'AGENTS.md'] = (ROOT / 'AGENTS.md').read_text(encoding='utf-8')

    def test_markdown_links_and_heading_anchors(self):
        headings = {path: _anchors(body) for path, body in self.markdown.items()}
        preserved = {
            'SKILL.md': {'convergence-rule', 'dispatch-and-review', 'active-protocols', 'standalone-direct-edit'},
            'references/host-local.md': {'5-accounting', '1-local-landing-discipline', '4-receipt',
                                         'lock-protocol-for-both-modes', 'two-speed-verification-gate',
                                         'rolling-dag-dispatch-and-long-tail-backfill'},
            'references/handoff-and-tables.md': {'historical-wave-compaction', 'two-speed-verification-ledger',
                                                 'baseline-and-flake-evidence', 'cold-start-initializer'},
            SETUP: {'strong-model-requirement--weak-model-warning'},
            A: {'1-live-seven-tool-and-versionschema-gate', 'live-v2-schema', 'conditional-full-access',
                'rolling-dag-dispatch-and-long-tail-backfill', 'leader-patch-lease',
                'zero-self-review-and-machine-binding', 'managed-merged-cleanup', 'depth-0-recovery'},
        }
        for name, anchors in preserved.items():
            self.assertLessEqual(anchors, headings[SKILL_DIR / name], name)

        for source, body in self.markdown.items():
            for path, fragment, match in _links(body):
                with self.subTest(source=source.relative_to(ROOT), link=match[0]):
                    target = (source.parent / path).resolve() if path else source
                    self.assertTrue(target.is_relative_to(ROOT) and target.exists(), target)
                    if fragment:
                        if target not in headings:
                            headings[target] = _anchors(target.read_text(encoding='utf-8'))
                        self.assertIn(fragment, headings[target], target)

    def test_skill_size(self):
        self.assertEqual(set(self.all_skill_files), set(FILE_CAPS))
        self.assertFalse((SKILL_DIR / 'references/vcs-and-mode-b.md').exists())
        self.assertFalse((SKILL_DIR / 'references/legacy-bridge.md').exists())
        for name, cap in FILE_CAPS.items():
            with self.subTest(file=name):
                if name != 'SKILL.md':
                    self.assertRegex(name, r'^references/[a-z0-9-]+\.md$')
                raw = self.raw_skill_files[name]
                self.assertLess(len(raw), cap)
                self.assertLessEqual(len(raw), RELEASE_MAX_BYTES[name])
                raw.decode('utf-8')
        self._assert_scratch_contracts()
        self.assertEqual(len(FILE_CAPS) + len(READ_SET_CAPS), 18)
        for label, (names, cap) in READ_SET_CAPS.items():
            with self.subTest(read_set=label):
                self.assertLess(sum(len(self.raw_skill_files[n]) for n in names), cap)
        self.assertLessEqual(sum(map(len, self.raw_skill_files.values())), 138000)

    def _assert_scratch_contracts(self):
        # SSOT markers, not prose snapshots; the existing size/graph/isolation
        # checks independently bound every file and all seven runtime read sets.
        required = {
            'SKILL.md': ('2.2.0', 'Milestone Scratch GC', 'artifacts/', 'scratch',
                         'last_full_base', 'fast_since_full'),
            'references/host-local.md': (
                'At Bootstrap inventory repo and nested `artifacts/`',
                'outputs against baseline', 'Preserve dependencies',
                'shared-cache/<tool>/', 'runs/<topic>/<track-or-job-id>/',
                'diag-*', 'retired/', 'GOCACHE', 'GOMODCACHE', 'Depth-0 Leader', 'QueryOnly',
                'owned_scratch_roots', 'last_full_base', 'fast_since_full', 'Two-speed verification gate'),
            WINDOWS: ('shared-cache/<tool>/', 'runs/<topic>/<track-or-job-id>/',
                      'High Mandatory Level', 'Medium Mandatory Level',
                      'TokenOwner == BUILTIN\\Administrators', 'privatefile',
                      'O:<user>D:P(A;OICI;FA;;;<user>)(A;OICI;FA;;;SY)',
                      'Failed processing 0 files', 'Access is denied',
                      '$LASTEXITCODE == 0', 'parent permissions', 'retired/'),
            'references/handoff-and-tables.md': (
                'artifacts baseline', 'pre-existing artifacts',
                'owned_scratch_roots', 'shared-cache', 'runs/<topic>/', 'Milestone Scratch GC',
                'HARD GATE', 'before/after', 'files/MB reclaimed', '0 orphan',
                'last_full_base', 'fast_since_full'),
            A: ('2.2.0', 'state/v2', 'delta_untracked_files', 'delta_untracked_count',
                'worktree_cleanup(merged_only=True)', 'Milestone Scratch GC',
                'Worktree cleanup excludes scratch',
                'Only confirmed `released` without pending work permits',
                'owned_scratch_roots', 'require_managed_lock', 'landing_lock_managed=true', 'not_acquired',
                'worktree_prepare_patch', 'worktree_seal_patch', 'review_mode', 'triage_overrides',
                'dismissed_contrived', 'review_blockers', 'ignored_new_warning', 'docs_only_exempt',
                'auto_cleanup_merged', 'landing_confirmed', 'cleanup_status'),
        }
        for name, markers in required.items():
            body = re.sub(r'\s+', ' ', self.documents[name])
            for marker in markers:
                with self.subTest(document=name, scratch_contract=marker):
                    self.assertIn(marker, body)

    def test_runtime_load_graph_isolation(self):
        _check_runtime_graph(self.documents)
        for name, text in self.documents.items():
            self.assertNotRegex(text, r'vcs-and-mode-b\.md|VCS\s*§|HL\s*§3', name)
        cases = [
            ('git-a', {}, {A}), ('git-b', dict(mode='b'), {B}),
            ('svn-b', dict(vcs='svn', mode='b'), {B, SVN}),
            ('git-a-recovery', dict(recovery='single-origin'), {A}),
            ('git-b-recovery', dict(mode='b', recovery='single-origin'), {B}),
            ('svn-recovery', dict(vcs='svn', mode='b', recovery='single-origin'), {B, SVN}),
            ('outage-native', dict(recovery='post-outage-native', cold=True), {B}),
            ('origin-resettlement', dict(recovery='original-origin-resettlement'), {A}),
        ]
        for label, flags, exclusive in cases:
            with self.subTest(context=label):
                loaded = _runtime_loads(self.documents, **flags)
                self.assertEqual(loaded & MODE_FILES, exclusive)
                if 'recovery' in flags:
                    expected = {'SKILL.md'} | exclusive | ({SETUP} if flags.get('cold') else set())
                    self.assertEqual(loaded, expected)
                    if not flags.get('cold'):
                        budget = ('SVN recovery' if SVN in exclusive else
                                  'Git ' + flags.get('mode', 'a').upper() + ' recovery')
                        self.assertEqual(loaded, set(READ_SET_CAPS[budget][0]))
                else:
                    self.assertLessEqual(set(HOT_SHARED), loaded)
                self.assertEqual(SETUP in loaded, flags.get('cold', False))
                self.assertFalse(loaded & {WINDOWS, REMOTE, 'references/retro.md', 'references/regress.md'})
        loaded = _runtime_loads(self.documents, cold=True, windows=True, tier_r=True)
        self.assertLessEqual({A, SETUP, WINDOWS, REMOTE}, loaded)
        self.assertNotIn(B, loaded)
        for flag, own, other in [('retro', 'references/retro.md', 'references/regress.md'),
                                  ('regress', 'references/regress.md', 'references/retro.md')]:
            with self.subTest(trigger=flag):
                loaded = _runtime_loads(self.documents, **{flag: True})
                self.assertIn(own, loaded)
                self.assertNotIn(other, loaded)
        # A permitted shared edge in Git-only §2 must never be traversed by SVN.
        documents = dict(self.documents)
        documents[B] += '\nRead [Matrix](./regress.md).\n'
        self.assertIn('references/regress.md', _runtime_loads(documents, mode='b'))
        self.assertNotIn('references/regress.md', _runtime_loads(documents, vcs='svn', mode='b'))
        documents = {name: body.replace('\n', '\r\n') for name, body in self.documents.items()}
        self.assertEqual(_runtime_loads(documents), _runtime_loads(self.documents))
        documents[A] += '\r\n[Schema](#1-live-seven-tool-and-versionschema-gate)\r\n'
        self.assertEqual(_runtime_loads(documents), _runtime_loads(self.documents))

    def test_runtime_graph_mutation_counterexamples(self):
        mutations = [
            (A, self.documents[A] + '\nAlways load [native execution](./mode-b-native.md).\n'),
            (A, self.documents[A] + '\nAlways load [native execution](\n ./mode-b-native.md).\n'),
            ('references/host-local.md', self.documents['references/host-local.md'] +
             '\nAlways load [bridge](./mode-a-bridge.md).\n'),
            ('SKILL.md', self.skill.replace('#' + NATIVE_SECTION, '#2-git-only-native-isolation')),
            ('SKILL.md', self.skill.replace('native §1 only; never §2', 'native §2 Git-only')),
            ('SKILL.md', self.skill + '\nAlways load [bridge](./references/mode-a-bridge.md).\n'),
            (B, self.documents[B] + '\nRead [SVN](./vcs-svn.md).\n'),
            (SVN, self.documents[SVN] + '\nRead [bridge](./mode-a-bridge.md).\n'),
        ]
        for anchor in ('2-git-only-native-isolation', 'standalone-direct-edit-native_idle'):
            mutations.append((B, self.documents[B].replace(
                NATIVE_HEADING + '\n', NATIVE_HEADING + '\n[Git-only](#' + anchor + ')\n', 1)))
        for name, body in mutations:
            with self.subTest(name=name, mutation=body[-100:]):
                mutated = dict(self.documents, **{name: body})
                with self.assertRaises(ValueError):
                    _runtime_loads(mutated)

    def test_mode_a_mode_b_svn_strict_isolation(self):
        for key in CURRENT_A_ONLY:
            self.assertIn(key, self.documents[A])
        git_only = _section(self.documents[B], GIT_ONLY_HEADING)
        for key in GIT_B_ONLY:
            self.assertIn(key, git_only)
        for name, text in self.documents.items():
            with self.subTest(document=name):
                self.assertEqual(_isolation_leaks(name, text), [])
        self.assertTrue(all(len(entry) == 4 for entry in ISOLATION_ALLOWLIST))
        for name, heading, _, exact in ISOLATION_ALLOWLIST:
            matching = [line for section, line in _heading_lines(self.documents[name]) if section == heading]
            self.assertTrue(any(exact in line for line in matching), (name, heading, exact))

    def test_isolation_counterexamples(self):
        for key in CURRENT_A_ONLY:
            with self.subTest(shared_leak=key):
                self.assertIn(key, _isolation_leaks('SKILL.md', key))
        for key in GIT_B_ONLY:
            with self.subTest(generic_leak=key):
                mixed = f'{NATIVE_HEADING}\n{key}\n{GIT_ONLY_HEADING}\n{key}'
                self.assertIn(key, _isolation_leaks(B, mixed))
                self.assertIn(key, _isolation_leaks(SVN, key))
        bad = [
            ('references/host-local.md', 'python3 doctor.py --repo PATH'),
            (WINDOWS, 'python3 doctor.py --repo PATH'),
            ('references/host-windows.md', 'git -C $mainRoot worktree remove -- $candidate'),
            ('references/host-remote.md', 'AI_BRIDGE_PROGRESS_FILE'),
            (B, 'workspace_status(repo_path)'),
            (SETUP, 'review_mode="primary"'),
            (SVN, 'worktree_prepare_patch(repo_path)'),
            (B, 'auto_cleanup_merged=true'),
            ('references/host-local.md', 'mode-a-bridge.md'),
            ('SKILL.md', '### Active protocols\n| Mode B | candidate_inspect |'),
            (B, '#### N3–N7 · Check the checkout, local files and outstanding work\n'
                 '**N7** `mcp_bridge != "none"` workspace_status(repo_path)'),
            (B, '## 1. Generic native execution and CLI capability matrix\n'
                 '| `codex` | `-c mcp_servers={}` workspace_status(repo_path) |'),
            (B, '## 1. Generic native execution and CLI capability matrix\n'
                 '| `codex` | `-c mcp_servers={}` codex_write(repo_path) |'),
            ('SKILL.md', '### Active protocols\n| Git + Mode A | workspace_status |'),
            ('references/host-local.md', 'single-wc'), (B, 'single-wc'),
            ('references/host-local.md', 'svn_isolation'), (B, 'svn_isolation'),
            ('references/host-local.md', 'SVN工作区'), (B, 'SVN工作区'),
            ('references/regress.md', 'VCS §2'),
        ]
        for name, text in bad:
            with self.subTest(name=name, text=text):
                self.assertTrue(_isolation_leaks(name, text))
        good = [
            (B, '#### N3–N7 · Check the checkout, local files and outstanding work\n'
                 '- **N7 Mixed mode and bridge residue** `mcp_bridge != "none"` gives unknown'),
            (SETUP, '## 1. Config Schema (`~/.config/go-work/config.json`)\n'
                    '```json\n{\n  "mode": "auto",\n  "mcp_bridge": "none",\n'
                    '  "svn_isolation": "auto",\n  "host_integrator": "auto"\n}\n```'),
            (SETUP, 'review_model and delta_review_model'),
            ('references/host-local.md', 'host_integrator: "mcp-full"'),
            (B, '## 1. Generic native execution and CLI capability matrix\n'
                '| `codex` | available | read-only | `-c mcp_servers={}` |'),
        ]
        for name, text in good:
            with self.subTest(name=name, text=text):
                self.assertEqual(_isolation_leaks(name, text), [])

    def test_structured_isolation_mutations(self):
        n12 = '#### N1–N2 · Confirm trust and exclusive use\n'
        n37 = '#### N3–N7 · Check the checkout, local files and outstanding work\n'
        cli = '## 1. Generic native execution and CLI capability matrix\n'
        config = '## 1. Config Schema (`~/.config/go-work/config.json`)\n```json\n'
        def config_example(value):
            return config + json.dumps(value, indent=2) + '\n```'

        swapped = self.documents[B].replace(
            'candidate basename `ai-bridge-*` or branch `refs/heads/ai-bridge/*`',
            'candidate basename `refs/heads/ai-bridge/*` or branch `ai-bridge-*`', 1)
        self.assertNotEqual(swapped, self.documents[B])
        self.assertTrue(_isolation_leaks(B, swapped))

        misplaced = [
            (B, n12 + '- **N1 Trust and scope** `mcp_bridge: "none"`'),
            (B, n12 + 'Unrelated `mcp_bridge: "none"`'),
            (B, n37 + '- **N3 Identity** `mcp_bridge != "none"`'),
            (B, n37 + '- **N3 Identity**\n  `refs/heads/ai-bridge/*`'),
            (B, n37 + '- **N7 Mixed mode and bridge residue**\n  Arbitrary ai-bridge-*'),
            (B, n37 + '- **N3 Identity**\n  ```text\n  ' +
             next(exact for _, _, field, exact in ISOLATION_ALLOWLIST if field == 'N7:public-refs') + '\n  ```'),
            (B, cli + '| `codex` | `-c mcp_servers={}` | review | flags |'),
            (SETUP, config_example({'other': {'mcp_bridge': 'none'}})),
            (SETUP, config_example({'other': {'svn_isolation': 'auto'}})),
            (SETUP, config_example({'other_mcp_bridge': 'none'})),
            (SETUP, config_example({'mode': '<engine>_write'})),
            (SETUP, config_example({'mcp_bridge': 'workspace_status'})),
            (SETUP, config_example({'svn_isolation': 'single-wc'})),
            (SETUP, config_example({'host_integrator': 'candidate_inspect'})),
            ('SKILL.md', '### Active protocols\n'
             '| Git + Mode A mode-a-bridge.md | [mode-a-bridge.md](./references/mode-a-bridge.md) |'),
            ('SKILL.md', '### Active protocols\n'
             '| Git + Mode A | [mode-a-bridge.md](./references/mode-a-bridge.md) mode-a-bridge.md |'),
        ]
        for name, addition in misplaced:
            with self.subTest(name=name, addition=addition):
                self.assertTrue(_isolation_leaks(name, self.documents[name] + '\n' + addition))
        for name, tokens in [
                (A, ['mode-b-native.md', 'vcs-svn.md', 'git worktree remove candidate',
                     'git -C repo worktree remove candidate', 'git branch -d candidate']),
                (B, ['mode-a-bridge.md', 'vcs-svn.md']),
                (SVN, ['mode-a-bridge.md']),
                ('references/host-local.md', ['mode-b-native.md', 'mode-a-bridge.md',
                                               'vcs-svn.md', 'git branch -d candidate'])]:
            for token in tokens:
                with self.subTest(name=name, token=token):
                    self.assertTrue(_isolation_leaks(name, self.documents[name] + '\n' + token))
        for name in (B, *SHARED_FILES):
            for engine in ('<e>', '<engine>', '*'):
                for op in ('read', 'write', 'status', 'cancel', 'land_full_access'):
                    token = engine + '_' + op
                    with self.subTest(name=name, token=token):
                        self.assertTrue(_isolation_leaks(name, self.documents[name] + '\n' + token))

    def test_snyk_supply_chain_zero_triggers(self):
        # Distribution scanner hygiene applies to the entire Skill package.
        forbidden = (
            'http://', 'https://', 'github.com', 'git clone', 'git fetch',
            'mcp add', 'ln -sf', 'chmod', 'server.py', 'curl ', 'wget ',
            'pip install', 'npm install', 'npx ',
        )
        for name, text in sorted(self.all_skill_files.items()):
            normalized = re.sub(r'\s+', ' ', text.casefold())
            for trigger in forbidden:
                with self.subTest(document=name, trigger=trigger):
                    self.assertNotIn(trigger, normalized)


    def test_call_cap_bounds(self):
        _check_bound_sites(self.documents)
        host = self.documents['references/host-local.md']
        self.assertRegex(host, r'call_cap\s*=\s*explicit_user_cap\s+or\s+min\(150,\s*estimated_cap\)')
        self.assertRegex(host, r'`estimated_cap`\s+exceeds\s+150')

    def test_bound_site_mutation_counterexamples(self):
        # Distinct fields in a wrapped block retain their own bounds.
        good = 'call_cap (1..150); AI_BRIDGE_REWORK_CAP (1..100); extra_rework_reason (1..500)'
        for text in (good, good.replace(' (', '\n(')):
            for field, expected in [('call_cap', '1..150'), ('AI_BRIDGE_REWORK_CAP', '1..100'),
                                    ('extra_rework_reason', '1..500')]:
                self.assertEqual(_field_bounds(text, field), [expected])
        self.assertEqual(_field_bounds('The cumulative `call_cap` is 1..150.', 'call_cap'), ['1..150'])
        for boundary in ('\n\n', '\n- ', '\n| Other | '):
            self.assertEqual(_field_bounds('call_cap' + boundary + '1..100', 'call_cap'), [])
        positive = dict(self.documents)
        positive['SKILL.md'] += '\n' + good
        _check_bound_sites(positive)
        for name, field, expected in [
                ('SKILL.md', 'call_cap', '1..150'), ('SKILL.md', 'default_call_cap', '1..150'),
                (SETUP, 'call_cap', '1..150'), (SETUP, 'default_call_cap', '1..150'),
                ('references/host-local.md', 'call_cap', '1..150'),
                (A, 'AI_BRIDGE_REWORK_CAP', '1..100'), (A, 'extra_rework_reason', '1..500')]:
            for replacement in ('', '2..150', '150', '1-150', 'missing'):
                with self.subTest(site=name, field=field, replacement=replacement):
                    # Change only lines declaring this field's bound; unrelated
                    # sites and other fields' valid bounds cannot mask the loss.
                    lines = self.documents[name].splitlines()
                    body = '\n'.join(line.replace(expected, replacement)
                                     if _field_bounds(line, field) else line for line in lines)
                    with self.assertRaises(ValueError):
                        _check_bound_sites(dict(self.documents, **{name: body}))
        for bad in ['call_cap (1..100); AI_BRIDGE_REWORK_CAP (1..150)',
                    'call_cap (150); AI_BRIDGE_REWORK_CAP (1..100)',
                    'call_cap (missing); AI_BRIDGE_REWORK_CAP (1..100)']:
            with self.subTest(mixed=bad), self.assertRaisesRegex(ValueError, 'SKILL.md: call_cap:'):
                _check_bound_sites(dict(self.documents, **{'SKILL.md': self.skill + '\n' + bad}))
        body = re.sub(r'`default_call_cap` \| `1\.\.150`', '`default_call_cap` | missing', self.skill)
        with self.assertRaisesRegex(ValueError, 'SKILL.md: default_call_cap:'):
            _check_bound_sites(dict(self.documents, **{
                'SKILL.md': body + '\ndefault_call_cap; call_cap (1..150)'}))
        for name, addition in (
                (A, 'call_cap (1..100); AI_BRIDGE_REWORK_CAP (1..100)'),
                (A, 'The cumulative `call_cap` is 1..100.'),
                (A, 'The cumulative `call_cap`\n(`1..100`); `AI_BRIDGE_REWORK_CAP` (`1..100`).'),
                (SETUP, '```json\n{"default_call_cap": 151}\n```'),
                (SETUP, '{"default_call_cap": 150.5}'),
                (SETUP, '{"default_call_cap": true}'),
                (SETUP, '{"default_call_cap": "150"}'),
                (B, '```json\n{"call_cap": 0}\n```')):
            with self.subTest(site=name, addition=addition), self.assertRaises(ValueError):
                _check_bound_sites(dict(self.documents, **{name: self.documents[name] + '\n' + addition}))

    def test_managed_lock_section_crlf(self):
        body = self.documents[A]
        section = _section(body, '### Conditional full access')
        self.assertTrue(section)
        self.assertIn('require_managed_lock', section)
        self.assertEqual(_section(body.replace('\n', '\r\n'), '### Conditional full access'), section)

    def test_gated_managed_lock_schema(self):
        full_access = re.sub(r'\s+', ' ', _section(self.documents[A], '### Conditional full access'))
        self.assertIn('Pass true for named Landing AND Verify and confirm `landing_lock_managed=true`',
                      full_access)
        self.assertIn('`require_managed_lock`', full_access)
        self.assertIn('`auto_cleanup_merged`', full_access)
        code = """
import json, sys
sys.path.insert(0, sys.argv[1])
import server
print(json.dumps({tool['name']: tool['inputSchema'] for tool in server.tools_for('all')}))
"""
        with tempfile.TemporaryDirectory() as tmp:
            env = _probe_env()
            env.update(AI_BRIDGE_STATE_DIR=str(Path(tmp) / 'state'), HOME=tmp, USERPROFILE=tmp,
                       AI_BRIDGE_ALLOW_FULL_ACCESS='1')
            probe = subprocess.run([sys.executable, '-I', '-B', '-c', code, str(BRIDGE_DIR)],
                                   cwd=tmp, env=env, capture_output=True, timeout=15)
            self.assertEqual(probe.returncode, 0, probe.stderr)
            schemas = json.loads(probe.stdout)
        self.assertIs(schemas['worktree_cleanup']['properties']['merged_only']['default'], False)
        self.assertEqual(schemas['worktree_cleanup']['properties']['merged_only']['type'], 'boolean')
        self.assertNotIn('merged_only', schemas['worktree_cleanup']['required'])
        approval = schemas['candidate_approve']
        required = {'repo_path', 'worktree_path', 'expected_digest', 'note'}
        self.assertCountEqual(approval['required'], required)
        self.assertIs(approval['additionalProperties'], False)
        props = approval['properties']
        self.assertEqual(set(props), required | {'review_job_id', 'docs_only_exempt', 'triage_overrides'})
        self.assertEqual(props['docs_only_exempt'], dict(type='boolean', default=False))
        overrides = props['triage_overrides']
        self.assertEqual(overrides['type'], 'array')
        self.assertEqual(overrides['maxItems'], 32)
        item = overrides['items']
        self.assertEqual(item['type'], 'object')
        self.assertIs(item['additionalProperties'], False)
        fields = {'review_job_id', 'finding_ref', 'severity', 'disposition', 'rationale'}
        self.assertCountEqual(item['required'], fields)
        self.assertEqual(set(item['properties']), fields)
        self.assertEqual(item['properties']['review_job_id'], props['review_job_id'])
        self.assertEqual(item['properties']['severity']['enum'], ['p2', 'dismissed'])
        self.assertEqual(item['properties']['disposition']['enum'],
                         ['p2_style_nitpick', 'dismissed_by_review', 'deferred_nonblocking', 'dismissed_contrived'])
        land_tools = {name for name in schemas if name.endswith('_land_full_access')}
        self.assertEqual(land_tools, {'codex_land_full_access', 'claude_land_full_access',
                                      'agy_land_full_access', 'opencode_land_full_access'})
        for name in land_tools:
            with self.subTest(tool=name):
                schema = schemas[name]
                self.assertIs(schema['additionalProperties'], False)
                for field in ('require_managed_lock', 'auto_cleanup_merged'):
                    flag = schema['properties'][field]
                    self.assertEqual(flag['type'], 'boolean')
                    self.assertIs(flag['default'], False)
                    self.assertNotIn(field, schema['required'])
                self.assertNotIn('exclude_job_id', schema['properties'])
                self.assertNotIn('not_acquired', schema['properties'])
                for field in ('required_actions', 'authorized_actions'):
                    self.assertEqual(set(schema['properties'][field]['items']['enum']),
                                     {'push', 'remote-deploy', 'load-test', 'physical-device', 'credentialed', 'remote-read'})
                self.assertIs(schema['properties']['required_actions']['uniqueItems'], True)

    def test_runtime_contract_and_release(self):
        # Probe the actual inventory and handshake without inheriting operator overrides.
        code = """
import io, json, sys
sys.path.insert(0, sys.argv[1])
import runner, server
sink = io.BytesIO()
instance = server.Server('all', server.Transport(io.BytesIO(), sink))
instance.dispatch(dict(jsonrpc='2.0', id=1, method='initialize',
                       params=dict(protocolVersion='2025-11-25')))
print(json.dumps(dict(info=json.loads(sink.getvalue())['result']['serverInfo'],
                      models=runner.DEFAULT_MODELS, tools=server.tools_for('all'),
                      receipt_fields=server.RECEIPT_FIELDS, optional_fields=server.RECEIPT_OPTIONAL_FIELDS)))
"""
        with tempfile.TemporaryDirectory() as tmp:
            env = _probe_env()
            env.update(AI_BRIDGE_STATE_DIR=str(Path(tmp) / 'state'), HOME=tmp, USERPROFILE=tmp)
            probe = subprocess.run([sys.executable, '-I', '-B', '-c', code, str(BRIDGE_DIR)],
                                   cwd=tmp, env=env, capture_output=True, timeout=15)
            self.assertEqual(probe.returncode, 0, probe.stderr)
            runtime = json.loads(probe.stdout)
        self.assertEqual(runtime['info']['version'], '2.2.0')
        for name, heading in RELEASE_HEADINGS.items():
            self.assertIn('## ' + heading, self.readmes[name].splitlines())
        self.assertIn('## v2.2.0 — 2027-01-01', self.changelog.splitlines())
        self.assertIn("## What's New in `v2.2.0`", self.bridge.splitlines())
        self.assertEqual(len(runtime['receipt_fields']), 16)
        self.assertEqual(len(runtime['optional_fields']), 6)
        self.assertLessEqual(set(runtime['optional_fields']), set(runtime['receipt_fields']))
        host = self.documents['references/host-local.md']
        receipt_lines = set(re.findall(r'^([a-z_]+):', host, re.MULTILINE))
        self.assertEqual(receipt_lines, set(runtime['receipt_fields']))
        for field in ('receipt', 'receipt_valid', 'receipt_missing_fields', 'receipt_invalid_fields',
                      'receipt_fields_present', 'receipt_truncated', 'summary_truncated'):
            self.assertIn('`' + field + '`', self.documents[A])
        models = runtime['models']
        self.assertEqual(set(models), {'codex', 'agy', 'claude', 'opencode', 'deepseek'})
        self.assertEqual(models['codex'], 'gpt-6.1-sol')
        for engine, model in sorted(models.items()):
            for name, text, marker in (
                ('setup.md', self.setup, '`ai-{}`'.format(engine)),
                ('bridge README', self.bridge, '**`{}`**'.format(engine)),
            ):
                with self.subTest(document=name, engine=engine):
                    rows = [line for line in text.splitlines()
                            if line.startswith('|') and marker in line]
                    self.assertEqual(len(rows), 1, 'Expected one default-model row')
                    self.assertEqual(rows[0].split('|')[3].strip(), '`{}`'.format(model))
            for doc_name in ('README.md', 'README.zh-CN.md'):
                with self.subTest(document=doc_name, engine=engine):
                    rows = [line for line in self.readmes[doc_name].splitlines()
                            if line.startswith('|') and '(`{}`)'.format(engine) in line]
                    self.assertEqual(len(rows), 1, 'Expected one engine row for ' + engine)
                    self.assertIn('`{}`'.format(model), rows[0].split('|')[3])

        shared = {
            'workspace_status': ({'repo_path'}, {'lock_owner_token'}),
            'candidate_inspect': ({'repo_path', 'worktree_path'}, {'since_snapshot', 'list_offset', 'list_limit'}),
            'worktree_prepare_patch': (
                {'repo_path'}, {'base_ref', 'branch_name', 'worktree_root', 'allowed_paths', 'worktree_path',
                                'expected_digest', 'expected_resume_count', 'expected_latest_snapshot_oid',
                                'allow_extra_rework', 'extra_rework_reason'}),
            'worktree_seal_patch': (
                {'repo_path', 'worktree_path'},
                {'patch_token', 'action', 'expected_patch_id', 'expected_digest', 'recovery_reason'}),
            'worktree_cleanup': ({'repo_path', 'worktree_path', 'branch_name'}, {'merged_only'}),
        }
        ordinary = {engine + '_' + action for engine in models
                    for action in ('read', 'write', 'status', 'cancel')}
        self.assertCountEqual([tool['name'] for tool in runtime['tools']], ordinary | set(shared))
        for tool in runtime['tools']:
            name = tool['name']
            with self.subTest(tool=name):
                if name in shared:
                    required, optional = shared[name]
                    schema = tool['inputSchema']
                    self.assertCountEqual(schema['required'], required)
                    self.assertIs(schema['additionalProperties'], False)
                    props = schema['properties']
                    self.assertEqual(set(props), required | optional)
                    if name == 'worktree_prepare_patch':
                        self.assertEqual(props['allowed_paths']['maxItems'], 256)
                    elif name == 'worktree_seal_patch':
                        self.assertEqual(props['action']['enum'], ['seal', 'abandon', 'recover'])
                        self.assertEqual(props['action']['default'], 'seal')
                else:
                    engine, action = name.split('_', 1)
                    self._assert_ordinary_schema(engine, action, tool)
                    if action in ('read', 'write'):
                        self.assertEqual(tool['inputSchema']['properties']['model']['default'], models[engine])
                        effort = 'reasoning_effort' if engine == 'codex' else 'effort'
                        self.assertEqual(tool['inputSchema']['properties'][effort]['default'], 'high')
                        self.assertNotIn('effort' if engine == 'codex' else 'reasoning_effort',
                                         tool['inputSchema']['properties'])
                    if action == 'write':
                        self.assertEqual(tool['inputSchema']['properties']['allowed_paths']['maxItems'], 256)

    def test_effective_dynamic_schema_limits(self):
        code = """
import json, sys
sys.path.insert(0, sys.argv[1])
import server
print(json.dumps({t['name']: t['inputSchema'] for t in server.tools_for('all')}))
"""
        with tempfile.TemporaryDirectory() as tmp:
            env = _probe_env()
            env.update(HOME=tmp, USERPROFILE=tmp, AI_BRIDGE_STATE_DIR=str(Path(tmp) / 'state'),
                       AI_BRIDGE_MAX_ALLOWED_PATHS='300', AI_BRIDGE_ALLOW_FULL_ACCESS='1')
            probe = subprocess.run([sys.executable, '-I', '-B', '-c', code, str(BRIDGE_DIR)],
                                   cwd=tmp, env=env, capture_output=True, timeout=15)
            self.assertEqual(probe.returncode, 0, probe.stderr)
            schemas = json.loads(probe.stdout)
        self.assertEqual(schemas['worktree_prepare_patch']['properties']['allowed_paths']['maxItems'], 300)
        for name, schema in schemas.items():
            if name.endswith('_write'):
                self.assertEqual(schema['properties']['allowed_paths']['maxItems'], 300)

    def _assert_ordinary_schema(self, engine, action, tool):
        effort = 'reasoning_effort' if engine == 'codex' else 'effort'
        options = {'model', effort, 'title', 'timeout_sec'}
        required, optional = {
            'read': ({'kind', 'cwd'}, options | {'prompt', 'instructions', 'expected_digest', 'base',
                                                 'commit', 'uncommitted', 'since_snapshot', 'review_mode'}),
            'write': ({'prompt', 'repo_path'}, options | {'base_ref', 'branch_name', 'worktree_root',
                      'keep_worktree', 'allowed_paths', 'resume_worktree', 'expected_digest',
                      'allow_extra_rework', 'extra_rework_reason'}),
            'status': ({'job_id'}, {'wait_sec'}),
            'cancel': ({'job_id'}, {'graceful', 'drain_sec'}),
        }[action]
        schema = tool['inputSchema']
        self.assertEqual(set(schema), {'type', 'properties', 'required', 'additionalProperties'})
        self.assertEqual(schema['type'], 'object')
        self.assertIs(schema['additionalProperties'], False)
        self.assertCountEqual(schema['required'], required)
        props = schema['properties']
        self.assertEqual(set(props), required | optional)
        self.assertIs(tool['annotations']['readOnlyHint'], action in ('read', 'status'))
        if action == 'read':
            self.assertCountEqual(props['kind']['enum'], ['ask', 'review'])
            self.assertEqual(props['review_mode']['enum'], ['primary', 'delta'])
            timeout = props['timeout_sec']
            self.assertNotIn('default', timeout)
            self.assertEqual((timeout['exclusiveMinimum'], timeout['maximum']), (0, 1800))
        elif action == 'write':
            self.assertEqual(props['timeout_sec'], dict(type='number', exclusiveMinimum=0, maximum=7200, default=3600))
            self.assertIs(props['allow_extra_rework']['default'], False)
            self.assertEqual(props['extra_rework_reason']['maxLength'], 500)
        elif action == 'status':
            self.assertEqual(props['wait_sec'], dict(type='number', minimum=0, maximum=120, default=0))
        else:
            self.assertEqual(props['graceful'], dict(type='boolean', default=False))
            self.assertEqual(props['drain_sec'], dict(type='number', minimum=0, maximum=120, default=30))

    def test_install_upgrade_subshells_verify_pinned_sha_before_checkout(self):
        repo = '"$HOME/.local/share/go-work"'
        register = 'agy mcp add ai-codex -- python3 "$HOME/.local/share/go-work/mcp/ai-bridge-mcp/server.py" --mode codex'
        check = f'''test "$(git -C {repo} rev-parse 'v2.2.0^{{commit}}')" = "$EXPECTED_SHA"'''
        checkout = f'git -C {repo} checkout --detach "$EXPECTED_SHA"'
        pins = set()
        install_blocks = []
        for name, text in self.readmes.items():
            actions = []
            for language, body in FENCE_RE.findall(text):
                if language not in ('sh', 'bash', 'shell'):
                    continue
                self.assertNotRegex(body, r'(?i)<v[^>\n]*>')
                raw_lines = [line.strip() for line in body.splitlines() if line.strip()]
                if not any(re.match(r'git\s+.*\b(?:clone|fetch|checkout)\b', c) for c in raw_lines):
                    continue
                with self.subTest(document=name, block=raw_lines[:2]):
                    # Default interactive zsh rejects inline `#` comments inside pasted subshells.
                    self.assertFalse(any(line.startswith('#') for line in raw_lines),
                                     'Copyable install/upgrade block must not contain `#` comments')
                    self.assertFalse(any(re.search(r'\bset\s+\+[a-z]*[eu]', line) for line in raw_lines),
                                     'Subshell must not disable -e or -u')
                    commands = raw_lines
                    self.assertEqual(commands[0], '( set -euo pipefail')
                    self.assertEqual(commands[-1], ')')
                    assignments = [c for c in commands if 'EXPECTED_SHA=' in c]
                    self.assertEqual(len(assignments), 1)
                    self.assertRegex(assignments[0], rf'^EXPECTED_SHA="(?:{re.escape(BASH_ENV_PIN)}|[0-9a-f]{{40}})"$')
                    pins.add(assignments[0])
                    self.assertEqual(commands[1:4], [assignments[0], 'test "${#EXPECTED_SHA}" -eq 40',
                                                     'test -z "${EXPECTED_SHA//[0123456789abcdef]/}"'])
                    self.assertEqual(commands.count(check), 1)
                    self.assertEqual([c for c in commands if ' checkout ' in c], [checkout])
                    self.assertLess(commands.index(assignments[0]), commands.index(check))
                    self.assertLess(commands.index(check), commands.index(checkout))
                    is_upgrade = False
                    for i, line in enumerate(commands):
                        if re.search(r'\bmcp add\b|^(?:ln|chmod)\b', line):
                            self.assertGreater(i, commands.index(checkout))
                        if line.startswith('git clone '):
                            actions.append('clone')
                            self.assertRegex(line, r'--no-checkout\b.*--branch v2\.2\.0\b')
                            self.assertTrue(line.endswith(repo))
                            self.assertLess(i, commands.index(check))
                        if ' fetch ' in line:
                            actions.append('fetch')
                            is_upgrade = True
                            self.assertIn(f'dirty="$(git -C {repo} status --short)"', commands[:i])
                            self.assertIn('test -z "$dirty"', commands[:i])
                            self.assertLess(commands.index(f'dirty="$(git -C {repo} status --short)"'),
                                            commands.index('test -z "$dirty"'))
                            self.assertTrue(line.endswith('origin tag v2.2.0'))
                            self.assertLess(i, commands.index(check))
                    self.assertEqual([c for c in commands if 'mcp add' in c],
                                     [register] if name in RELEASE_HEADINGS and not is_upgrade else [])
                    install_blocks.append((name, body, is_upgrade))
            self.assertEqual(actions, ['clone', 'fetch'])
        self.assertEqual(len(install_blocks), 6)
        self.assertEqual(len(pins), 1, 'Install and upgrade must agree on the release pin')
        # Verify ALL shell blocks across README.md, README.zh-CN.md, mcp/ai-bridge-mcp/README.md, and AGENTS.md
        # contain zero `#` comments or `<...>` redirects, and execute cleanly under bash.
        copyable_shell_blocks = self._collect_all_copyable_shell_blocks()
        if sys.platform == 'win32':
            self.skipTest('Native Windows uses static checks for Bash fences.')
        shells = [('bash', ['/bin/bash', '-s'])]
        if Path('/bin/zsh').is_file():
            shells.append(('zsh', ['/bin/zsh', '-f', '-s']))
        self._verify_install_blocks_in_shells(install_blocks, copyable_shell_blocks, shells)

    def test_windows_powershell_install_upgrade_fences(self):
        self._check_powershell_fences(self.readmes)
        # Exercise the release follow-up commit without rewriting any README.
        if POWERSHELL_ENV_PIN in self.readmes['README.md']:
            sha = '0123456789abcdef' * 2 + '01234567'
            pinned = {}
            for name, text in self.readmes.items():
                quote = "'" if name in ('README.md', 'README.zh-CN.md') else '"'
                pinned[name] = text.replace(BASH_ENV_PIN, sha).replace(POWERSHELL_ENV_PIN, quote + sha + quote)
            self._check_powershell_fences(pinned)

    def _check_powershell_fences(self, readmes):
        register = (r'agy mcp add ai-codex -- py -3 "$env:LOCALAPPDATA\go-work'
                    r'\mcp\ai-bridge-mcp\server.py" --mode codex')
        opt_in = register.replace('add ', 'add --env AI_BRIDGE_ALLOW_FULL_ACCESS=1 ')
        scripts = []
        bash_pins = []
        for name, text in readmes.items():
            for lang, body in FENCE_RE.findall(text):
                if lang in ('sh', 'bash', 'shell'):
                    bash_pins.extend(re.findall(r'(?m)^\s*EXPECTED_SHA="([^"\n]+)"\s*$', body))
            blocks = [body for lang, body in FENCE_RE.findall(text) if lang == 'powershell']
            overview = name in ('README.md', 'README.zh-CN.md')
            self.assertEqual(len(blocks), 2 if overview else 4)
            for body in blocks:
                self.assertNotRegex(body, r'(?m)(?:^|\s)#|<[^>\n]+>', name)
            if not overview:
                self.assertEqual([block.strip() for block in blocks[2:]], [register, opt_in])
            for index, body in enumerate(blocks[:2]):
                upgrade = index == 1
                lines = [line.strip() for line in body.splitlines()]
                self.assertEqual(lines[:2], ['& {', "$ErrorActionPreference = 'Stop'"])
                self.assertEqual(lines[-1], '}')
                assignments = [line for line in lines if re.match(r'(?i)^\$expectedSha\s*=', line)]
                self.assertEqual(len(assignments), 1)
                pin = re.fullmatch(r"""\$expectedSha = (?:\[string\]\$env:GO_WORK_SHA|(['"])([0-9a-f]{40})\1)""",
                                   assignments[0])
                self.assertIsNotNone(pin, assignments[0])
                if pin[2] is None:
                    self.assertIn("if (-not $expectedSha) { throw 'Set GO_WORK_SHA to the verified "
                                  "v2.2.0 release commit SHA' }", lines)
                ordered = [
                    assignments[0],
                    r"if ($expectedSha -cnotmatch '\A[0-9a-f]{40}\z') { throw ",
                    r'$repo = "$env:LOCALAPPDATA\go-work"',
                ]
                if upgrade:
                    ordered += ['$dirty = git -C $repo status --short',
                                'if ($LASTEXITCODE -ne 0 -or $dirty) { throw ',
                                'git -C $repo fetch --tags --depth 1 origin tag v2.2.0']
                else:
                    ordered.append('git clone -c core.autocrlf=false --no-checkout --branch v2.2.0 --depth 1 '
                                   r'https://github.com/AiTaste/go-work.git "$env:LOCALAPPDATA\go-work"')
                ordered += [
                    'if ($LASTEXITCODE -ne 0) { throw ',
                    "$actualSha = git -C $repo rev-parse 'v2.2.0^{commit}'",
                    'if ($LASTEXITCODE -ne 0 -or $actualSha -cne $expectedSha) { throw ',
                    'git -C $repo -c core.autocrlf=false checkout --detach $expectedSha',
                    'if ($LASTEXITCODE -ne 0) { throw ',
                    r'$bin = "$env:LOCALAPPDATA\go-work\bin"',
                    '[void][IO.Directory]::CreateDirectory($bin)',
                ]
                for tool in ('wait', 'watch'):
                    self.assertIn(f"'/bin/ai-bridge-{tool}.cmd'", body)
                    ordered.append(rf'Set-Content -LiteralPath "$bin\ai-bridge-{tool}.cmd" '
                                   rf"""-Encoding Ascii -Value '@py -3 "%~dp0..\mcp\ai-bridge-mcp\{tool}.py" %*'""")
                if overview and not upgrade:
                    ordered.extend([register, "if ($LASTEXITCODE -ne 0) { throw 'Registration failed' }"])
                remaining = body
                for command in ordered:
                    _, found, remaining = remaining.partition(command)
                    self.assertTrue(found, f'{name}: missing or out of order: {command}')
                self.assertEqual(body.count('checkout --detach'), 1)
                self.assertEqual(body.count('agy mcp add'), int(overview and not upgrade))
                scripts.append((name, body, upgrade, pin[2]))
        self.assertEqual(len(scripts), 6)
        self.assertEqual(len(bash_pins), 6)
        pins = set(bash_pins) | {sha or BASH_ENV_PIN for _, _, _, sha in scripts}
        self.assertEqual(len(pins), 1, 'All Bash and PowerShell blocks must use the same release pin')
        if sys.platform == 'win32':
            for name, body, upgrade, sha in scripts:
                self._verify_powershell_block(name, body, upgrade, sha)

    def _verify_powershell_block(self, name, body, upgrade, sha):
        # Batch all cases for one script into a single Windows PowerShell host so CI avoids
        # 17-31 cold .NET CLR startups while still executing the verbatim `& { ... }` block
        # in an isolated per-case directory and environment.
        runner_ps = (
            r"""
$script:calls = $null
function git {
    $global:LASTEXITCODE = 0
    $i = 0
    while ($args[$i] -ceq '-C' -or $args[$i] -ceq '-c') { $i += 2 }
    $op = $args[$i]
    [void]$script:calls.Add($op)
    if ($op -eq 'status' -and $env:CASE -eq 'dirty') { ' M file' }
    if ($op -eq 'rev-parse') { $env:STUB_SHA }
    if ($env:CASE -eq "$op-fail") { $global:LASTEXITCODE = 1 }
}
function agy {
    $global:LASTEXITCODE = 0
    [void]$script:calls.Add('agy')
}
$plan = Get-Content -LiteralPath $env:PLAN_FILE -Encoding Ascii -Raw | ConvertFrom-Json
$results = New-Object System.Collections.ArrayList
foreach ($item in @($plan)) {
    $script:calls = New-Object System.Collections.ArrayList
    $env:LOCALAPPDATA = $item.tmp
    $env:USERPROFILE = $item.tmp
    $env:CASE = $item.case
    $env:STUB_SHA = $item.stub_sha
    if ($null -eq $item.go_work_sha) {
        Remove-Item Env:GO_WORK_SHA -ErrorAction SilentlyContinue
    } else {
        $env:GO_WORK_SHA = $item.go_work_sha
    }
    Set-Location -LiteralPath $item.tmp
    $global:LASTEXITCODE = 0
    $ErrorActionPreference = 'Continue'
    $ok = $true
    $err = ''
    try {
"""
            + body
            + r"""
    } catch {
        $ok = $false
        $err = $_.Exception.Message
    }
    [void]$results.Add([PSCustomObject]@{
        case = $item.case
        ok = $ok
        calls = [string[]]$script:calls.ToArray([string])
        err = $err
    })
}
$json = ConvertTo-Json -InputObject @($results) -Depth 4 -Compress
[IO.File]::WriteAllText($env:RESULT_FILE, $json, [Text.UTF8Encoding]::new($false))
"""
        )
        powershell = Path(os.environ['SYSTEMROOT']) / 'System32/WindowsPowerShell/v1.0/powershell.exe'
        encoded = base64.b64encode(runner_ps.encode('utf-16le')).decode('ascii')
        initial = ['status', 'fetch'] if upgrade else ['clone']
        checked = initial + ['rev-parse']
        success = checked + ['checkout'] + (['agy'] if name in RELEASE_HEADINGS and not upgrade else [])
        target_sha = sha or 'a' * 40
        mismatch = 'b' * 40 if target_sha != 'b' * 40 else 'a' * 40
        cases = {'ok': success, 'sha-mismatch': checked, 'rev-parse-fail': checked,
                 'checkout-fail': checked + ['checkout']}
        if sha is None:
            cases.update({'missing-sha': [], 'uppercase-sha': [], 'short-sha': []})
        if upgrade:
            cases.update({'dirty': ['status'], 'status-fail': ['status'], 'fetch-fail': initial})
        else:
            cases['clone-fail'] = initial
        with tempfile.TemporaryDirectory(prefix='go-work ps ') as root_tmp:
            root_path = Path(root_tmp)
            plan = []
            case_dirs = {}
            for case in cases:
                case_dir = root_path / case
                case_dir.mkdir()
                case_dirs[case] = case_dir
                repo = case_dir / 'go-work'
                if upgrade:
                    (repo / '.git/info').mkdir(parents=True)
                    (repo / '.git/info/exclude').write_bytes(b'/bin/ai-bridge-wait.cmd\n')
                    (repo / 'bin').mkdir()
                    for tool in ('wait', 'watch'):
                        (repo / 'bin' / f'ai-bridge-{tool}.cmd').write_bytes(b'old')
                go_work_sha = None
                if sha is None and case != 'missing-sha':
                    go_work_sha = {'uppercase-sha': 'A' * 40, 'short-sha': 'a' * 39}.get(case, target_sha)
                plan.append({
                    'case': case,
                    'tmp': str(case_dir),
                    'stub_sha': mismatch if case == 'sha-mismatch' else target_sha,
                    'go_work_sha': go_work_sha,
                })
            plan_file = root_path / 'plan.json'
            result_file = root_path / 'result.json'
            plan_file.write_text(json.dumps(plan), encoding='ascii')
            env = _probe_env()
            env.update(PLAN_FILE=str(plan_file), RESULT_FILE=str(result_file))
            proc = subprocess.run([str(powershell), '-NoProfile', '-NonInteractive', '-EncodedCommand', encoded],
                                  cwd=root_tmp, env=env, capture_output=True, timeout=120)
            self.assertEqual(proc.returncode, 0,
                             f'{name} upgrade={upgrade} ps failed: stderr={proc.stderr!r} stdout={proc.stdout!r}')
            raw_results = json.loads(result_file.read_text(encoding='utf-8'))
            if isinstance(raw_results, dict):
                raw_results = [raw_results]
            by_case = {entry['case']: entry for entry in raw_results}
            self.assertEqual(set(by_case), set(cases))
            for case, expected_calls in cases.items():
                with self.subTest(document=name, upgrade=upgrade, pinned=sha is not None, case=case):
                    entry = by_case[case]
                    self.assertEqual(bool(entry['ok']), case == 'ok', entry.get('err'))
                    calls = entry['calls'] if isinstance(entry['calls'], list) else ([entry['calls']] if entry['calls'] else [])
                    self.assertEqual(calls, expected_calls, entry.get('err'))
                    repo = case_dirs[case] / 'go-work'
                    for tool in ('wait', 'watch'):
                        shim = repo / 'bin' / f'ai-bridge-{tool}.cmd'
                        if case == 'ok':
                            self.assertEqual(shim.read_text(encoding='ascii').strip(),
                                             rf'@py -3 "%~dp0..\mcp\ai-bridge-mcp\{tool}.py" %*')
                            exclusions = (repo / '.git/info/exclude').read_text(encoding='ascii').splitlines()
                            self.assertEqual(exclusions.count('/bin/' + shim.name), 1)
                        elif upgrade:
                            self.assertEqual(shim.read_bytes(), b'old')
                        else:
                            self.assertFalse(shim.exists())


    def _collect_all_copyable_shell_blocks(self):
        agents_text = self.markdown[ROOT / 'AGENTS.md']
        copyable_shell_blocks = []
        for doc_label, doc_text in (
            ('README.md', self.readmes['README.md']),
            ('README.zh-CN.md', self.readmes['README.zh-CN.md']),
            ('mcp/ai-bridge-mcp/README.md', self.bridge),
            ('AGENTS.md', agents_text),
        ):
            for lang, body in FENCE_RE.findall(doc_text):
                if lang not in ('sh', 'bash', 'shell'):
                    continue
                for line in body.splitlines():
                    self.assertFalse(line.lstrip().startswith('#'),
                                     f'{doc_label} block must not contain `#` comment: {line}')
                    self.assertNotIn(' #', line, f'{doc_label} block must not contain inline `#` comment: {line}')
                self.assertNotRegex(body, r'<[^>\n]+>',
                                    f'{doc_label} block must not contain angle-bracket redirection placeholders')
                if not any(re.match(r'\s*git\s+.*\b(?:clone|fetch)\b', ln) for ln in body.splitlines()):
                    copyable_shell_blocks.append((doc_label, body))
        self.assertTrue(copyable_shell_blocks)
        return copyable_shell_blocks


    def _verify_install_blocks_in_shells(self, install_blocks, copyable_shell_blocks, shells):
        """Exercise copyable shell blocks under Bash and available zsh with inert stubs."""
        good_sha = 'a' * 40
        stub_header = (
            'log="$STUB_LOG"\n'
            'git() {\n'
            '  printf "git %s\\n" "$*" >> "$log"\n'
            '  case "$*" in\n'
            '    *"status --short"*) [ "${STUB_STATUS_RC:-0}" -eq 0 ] || return "$STUB_STATUS_RC"; printf "%s" "${STUB_STATUS_OUT:-}"; return 0 ;;\n'
            '    *"rev-parse v2.2.0^{commit}"*) printf "%s\\n" "${STUB_REV_SHA:-}" ; return 0 ;;\n'
            '    *) return 0 ;;\n'
            '  esac\n'
            '}\n'
            'agy() { printf "agy %s\\n" "$*" >> "$log"; return 0; }\n'
            'codex() { printf "codex %s\\n" "$*" >> "$log"; return 0; }\n'
            'claude() { printf "claude %s\\n" "$*" >> "$log"; return 0; }\n'
            'opencode() { printf "opencode %s\\n" "$*" >> "$log"; return 0; }\n'
            'npx() { printf "npx %s\\n" "$*" >> "$log"; return 0; }\n'
            'python3() { printf "python3 %s\\n" "$*" >> "$log"; return 0; }\n'
            'ai-bridge-wait() { printf "wait %s\\n" "$*" >> "$log"; return 0; }\n'
            'ai-bridge-watch() { printf "watch %s\\n" "$*" >> "$log"; return 0; }\n'
            'env() { printf "env %s\\n" "$*" >> "$log"; return 0; }\n'
            'cd() { printf "cd %s\\n" "$*" >> "$log"; return 0; }\n'
            'chmod() { printf "chmod %s\\n" "$*" >> "$log"; return 0; }\n'
            'ln() { printf "ln %s\\n" "$*" >> "$log"; return 0; }\n'
            'mkdir() { printf "mkdir %s\\n" "$*" >> "$log"; return 0; }\n'
        )
        with tempfile.TemporaryDirectory(prefix='go-work-shell-') as tmp:
            for name, body, is_upgrade in install_blocks:
                m = re.search(r'EXPECTED_SHA="([0-9a-f]{40})"', body)
                target_sha = m.group(1) if m else good_sha
                bad_sha = 'b' * 40 if target_sha != 'b' * 40 else 'a' * 40
                for shell_name, argv in shells:
                    cases = [('ok', target_sha, 0, '', True), ('sha-mismatch', bad_sha, 0, '', False)]
                    if not m:
                        cases += [('missing-sha', target_sha, 0, '', False),
                                  ('uppercase-sha', 'A' * 40, 0, '', False),
                                  ('short-sha', 'a' * 39, 0, '', False)]
                    if is_upgrade:
                        cases += [('dirty', target_sha, 0, ' M a.py\n', False),
                                  ('status-fail', target_sha, 128, '', False)]
                    for case_name, rev_sha, st_rc, st_out, expect_ok in cases:
                        with self.subTest(doc=name, shell=shell_name, case=case_name):
                            log_file = Path(tmp) / f'{shell_name}-{is_upgrade}-{case_name}.log'
                            log_file.write_text('')
                            env = {
                                'PATH': '/usr/bin:/bin',
                                'HOME': tmp,
                                'GO_WORK_SHA': target_sha,
                                'PREV_TAG': 'v1.7.5',
                                'STUB_LOG': str(log_file),
                                'STUB_REV_SHA': rev_sha,
                                'STUB_STATUS_RC': str(st_rc),
                                'STUB_STATUS_OUT': st_out,
                            }
                            if case_name == 'missing-sha':
                                env.pop('GO_WORK_SHA')
                            elif case_name in ('uppercase-sha', 'short-sha'):
                                env['GO_WORK_SHA'] = rev_sha
                            proc = subprocess.run(argv, input=stub_header + body + '\n', env=env,
                                                  stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                                                  timeout=10, start_new_session=True)
                            logged = log_file.read_text()
                            self.assertNotIn('command not found: #', proc.stderr)
                            self.assertNotIn('bad pattern', proc.stderr)
                            if expect_ok:
                                self.assertEqual(proc.returncode, 0, proc.stderr)
                                self.assertIn('checkout --detach ' + target_sha, logged)
                                self.assertIn('ln -sf', logged)
                                self.assertEqual('agy mcp add' in logged, name in RELEASE_HEADINGS and not is_upgrade)
                            else:
                                self.assertNotEqual(proc.returncode, 0, f'Expected abort for {case_name}')
                                if case_name in ('missing-sha', 'uppercase-sha', 'short-sha'):
                                    self.assertEqual(logged, '')
                                self.assertNotIn('checkout --detach', logged)
                                self.assertNotIn('agy mcp add', logged)
                                self.assertNotIn('ln -sf', logged)
            for idx, (doc_label, body) in enumerate(copyable_shell_blocks):
                for shell_name, argv in shells:
                    with self.subTest(doc=doc_label, idx=idx, shell=shell_name):
                        log_file = Path(tmp) / f'copy-{idx}-{shell_name}.log'
                        log_file.write_text('')
                        env = {
                            'PATH': '/usr/bin:/bin',
                            'HOME': tmp,
                            'PREV_TAG': 'v1.7.5',
                            'STUB_LOG': str(log_file),
                        }
                        proc = subprocess.run(argv, input=stub_header + body + '\n', env=env,
                                              stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                                              timeout=10, start_new_session=True)
                        self.assertEqual(proc.returncode, 0, f'{doc_label} failed in {shell_name}: {proc.stderr}')
                        self.assertNotIn('command not found', proc.stderr)
                        self.assertNotIn('bad pattern', proc.stderr)
                        self.assertNotIn('unmatched', proc.stderr)


    def test_atomic_mkdir_lock(self):
        env = _probe_env()
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            lock = root / 'lock'
            lock.mkdir()
            counter = root / 'counter'
            counter.write_text('0\n')
            python = [sys.executable, '-I', '-B', '-c', PYTHON_WORKER]
            other = python
            if sys.platform != 'win32':
                other = ['/bin/sh', '-c', SHELL_WORKER, 'sh']
            fallback = [sys.executable] if _mkdir_cli_is_non_atomic(env) else []
            workers = []
            try:
                for name, cmd, extra in [('a', python, []), ('b', other, fallback)]:
                    workers.append(subprocess.Popen(cmd + [name, 'lock', '5'] + extra, cwd=tmp, env=env))
                deadline = time.monotonic() + 15
                while not all((root / (name + '.ready')).exists() for name in ('a', 'b')):
                    self.assertTrue(all(proc.poll() is None for proc in workers))
                    self.assertLess(time.monotonic(), deadline, 'workers did not reach initial lock')
                    time.sleep(0.01)
                lock.rmdir()
                for proc in workers:
                    self.assertEqual(proc.wait(timeout=15), 0)
                self.assertEqual(int(counter.read_text()), 10)
                self.assertFalse(lock.exists())
            finally:
                for proc in workers:
                    if proc.poll() is None:
                        proc.kill()
                    proc.wait()


if __name__ == '__main__':
    unittest.main()
