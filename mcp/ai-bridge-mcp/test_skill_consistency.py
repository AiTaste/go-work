"""Offline Skill/code/release checks for Python 3.9+.

Inspect source without importing the bridge into the test process. Subprocesses
are launched only under owned temporary directories or inert shell/module probes
(mkdir-lock mutual exclusion, copyable bash/zsh/PowerShell fence execution, and isolated
child-process checks of runtime tool inventory and minimal_env forwarding), with
no repository state mutations.
"""
import ast
import base64
import hashlib
import json
import os
from pathlib import Path
import re
import shlex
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
EXPECTED_LAYOUT = {
    'SKILL.md',
    'references/setup.md',
    'references/handoff-and-tables.md',
    'references/host-local.md',
    'references/host-remote.md',
    'references/host-windows.md',
    'references/vcs-and-mode-b.md',
    'references/retro.md',
    'references/regress.md',
}
LINK_RE = re.compile(
    r'\[[^\]]*\]\(\s*(<[^>]+>|(?:[^()\s]|\([^()\s]*\))+)(?:\s+["\'][^"\']*["\'])?\s*\)'
    r'|^[ \t]{0,3}\[[^\]]+\]:[ \t]*(<[^>]+>|\S+)', re.MULTILINE,
)
FENCE_RE = re.compile(
    r'^[ \t]*```([\w-]*)[ \t]*\n(.*?)^[ \t]*```[ \t]*$',
    re.MULTILINE | re.DOTALL,
)
BASH_ENV_PIN = '${GO_WORK_SHA:?Set GO_WORK_SHA to the verified v1.13.0 release commit SHA}'
POWERSHELL_ENV_PIN = '[string]$env:GO_WORK_SHA'
RELEASE_HEADINGS = {
    'README.md': "What's New in `v1.13.0`",
    'README.zh-CN.md': '`v1.13.0` 核心更新',
}


def _probe_env():
    """Keep probes isolated from the host CLI configuration on both platforms."""
    if sys.platform == 'win32':
        system = Path(os.environ['SYSTEMROOT'])
        return {'SYSTEMROOT': str(system), 'WINDIR': str(system), 'PATH': str(system / 'System32'),
                'USERPROFILE': str(Path.home()), 'TEMP': tempfile.gettempdir(),
                'TMP': tempfile.gettempdir(), 'PYTHONDONTWRITEBYTECODE': '1'}
    return {'PATH': '/usr/bin:/bin', 'HOME': str(Path.home()), 'TMPDIR': '/tmp',
            'PYTHONDONTWRITEBYTECODE': '1'}


def _constant_values(filename, names):
    """Read literal constants and their string composition without executing code."""
    tree = ast.parse(filename.read_text(encoding='utf-8'), filename=str(filename))
    assignments = {
        target.id: node.value
        for node in tree.body if isinstance(node, ast.Assign)
        for target in node.targets if isinstance(target, ast.Name)
    }

    def value(node):
        if isinstance(node, ast.Name):
            return value(assignments[node.id])
        if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
            return value(node.left) + value(node.right)
        if (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                and isinstance(node.func.value, ast.Constant)
                and isinstance(node.func.value.value, str)
                and node.func.attr == 'join' and len(node.args) == 1
                and not node.keywords):
            return node.func.value.value.join(value(node.args[0]))
        return ast.literal_eval(node)

    return {name: value(assignments[name]) for name in names}


def _body(text, heading, level=2):
    """Select one heading's contents, including only its own subheadings."""
    pattern = (r'^#{%d}[ \t]+' % level + re.escape(heading)
               + r'(?=\s|$)[^\n]*\n(.*?)(?=^#{1,%d}[ \t]|\Z)' % level)
    matches = re.findall(pattern, text, re.MULTILINE | re.DOTALL)
    if len(matches) != 1:
        raise AssertionError(f'Expected one {heading!r} section, found {len(matches)}')
    return matches[0]


def _section(text, number):
    return _body(text, f'{number}.')


def _flow(text):
    """Treat soft wraps, list indentation and inline emphasis as presentation."""
    return ' '.join(text.replace('`', '').replace('**', '').split())


def _numbered(text):
    return [(int(number), _flow(body)) for number, body in re.findall(
        r'^[ \t]*(\d+)\.[ \t]+(.*?)(?=^[ \t]*(?:\d+\.|[-#])[ \t]+|\Z)',
        text, re.MULTILINE | re.DOTALL)]


def _anchors(text):
    # GitHub-style ATX headings, including Unicode text and duplicate suffixes.
    anchors = set()
    for title in re.findall(r'^#{1,6}[ \t]+(.+)$', FENCE_RE.sub('', text), re.MULTILINE):
        title = LINK_RE.sub(lambda m: m[0].split(']')[0].lstrip('['), title)
        base = re.sub(r'[^\w -]', '', title.strip().lower()).replace(' ', '-')
        slug, suffix = base, 0
        while slug in anchors:
            suffix += 1
            slug = f'{base}-{suffix}'
        anchors.add(slug)
    return anchors


def _links(text):
    for match in LINK_RE.finditer(FENCE_RE.sub('', text)):
        raw = (match[1] or match[2]).strip('<>')
        target = urlsplit(raw)
        if not target.scheme and not target.netloc:
            yield unquote(target.path), unquote(target.fragment), match


def _environment_names(text, engines):
    names = set(re.findall(r'\bAI_BRIDGE_[A-Z0-9_]+\b', text))
    for suffix in re.findall(r'AI_BRIDGE_<ENGINE>_([A-Z0-9_]+)', text):
        names.update(f'AI_BRIDGE_{engine.upper()}_{suffix}' for engine in engines)
    return names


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
        cls.all_skill_files = {
            path.relative_to(SKILL_DIR).as_posix(): path.read_text(encoding='utf-8')
            for path in sorted(SKILL_DIR.rglob('*'))
            if path.is_file()
        }
        cls.documents = {
            name: text for name, text in cls.all_skill_files.items()
            if name.lower().endswith('.md')
        }
        cls.skill = cls.documents['SKILL.md']
        cls.setup = cls.documents['references/setup.md']
        cls.handoff = cls.documents['references/handoff-and-tables.md']
        cls.host = cls.documents['references/host-local.md']
        cls.remote = cls.documents['references/host-remote.md']
        cls.windows = cls.documents['references/host-windows.md']
        cls.regress = cls.documents['references/regress.md']
        cls.retro = cls.documents['references/retro.md']
        cls.vcs = cls.documents['references/vcs-and-mode-b.md']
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
        cls.server_source = (BRIDGE_DIR / 'server.py').read_text(encoding='utf-8')
        cls.runner_source = (BRIDGE_DIR / 'runner.py').read_text(encoding='utf-8')
        cls.server = _constant_values(
            BRIDGE_DIR / 'server.py', ('RECEIPT_FIELDS', 'LAND_CONTRACT', 'VERIFY_CONTRACT'),
        )
        runner_consts = _constant_values(BRIDGE_DIR / 'runner.py', ('DEFAULT_MODELS', 'ENGINE_ENV_ALLOWLIST'))
        cls.models = runner_consts['DEFAULT_MODELS']
        cls.engine_env_allowlist = runner_consts['ENGINE_ENV_ALLOWLIST']

    def assertClauses(self, text, *clauses):
        prose = _flow(text)
        for clause in clauses:
            self.assertIn(_flow(clause), prose, f'Missing clause: {clause}')

    def test_modular_nine_file_layout(self):
        self.assertEqual(set(self.all_skill_files), EXPECTED_LAYOUT)
        self.assertEqual(set(self.documents), EXPECTED_LAYOUT)
        for obsolete in ('host-integrator.md', 'workflow-templates.md'):
            self.assertFalse((SKILL_DIR / 'references' / obsolete).exists())
        self.assertEqual({Path(path).name for path, _, _ in _links(self.skill)},
                         {Path(path).name for path in EXPECTED_LAYOUT - {'SKILL.md'}})

    def test_legacy_names_and_stale_pins_are_absent(self):
        changelog_headings = re.findall(r'^## (v\d+\.\d+\.\d+)', self.changelog, re.MULTILINE)
        self.assertEqual(changelog_headings[:3], ['v1.13.0', 'v1.12.0', 'v1.11.1'])
        for path, text in self.markdown.items():
            with self.subTest(document=path):
                self.assertNotRegex(text, r'(?i)workflow-templates|ask-matt|mattpocock|host-integrator\.md')
                if path == ROOT / 'CHANGELOG.md':
                    # Only historical releases may document retired tools and pins.
                    text = _body(text, 'v1.13.0')
                self.assertNotRegex(text, r'(?i)\bv1\.(?:9\.[01]|8\.0|7\.[012345]|5\.[01]|4\.2)\b')

                self.assertNotRegex(text, r'(?i)\bv?1\.(?:6|10)\.0\b')
                self.assertNotRegex(text, r'(?:\b(?:codex|claude|agy|opencode|deepseek)|<engine>|<e>|\*)_'
                                          r'(?:ask|review(?:_start)?|task(?:_start|_status|_cancel)?|worktree_cleanup)\b')

    def test_git_version_floor_parity(self):
        for doc in (self.readmes['README.md'], self.bridge, _section(self.setup, 3)):
            self.assertIn('Git >= 2.30 recommended; Git >= 2.20 supported for core worktrees', doc)
        self.assertClauses(self.readmes['README.zh-CN.md'], 'Git >= 2.30', 'Git >= 2.20')

    def test_resource_profile_documentation(self):
        self.assertClauses(self.bridge, 'Profiles leave the concurrency limit unchanged',
                           'min(8, cpus // slots)', 'min(4, cpus // (2 * slots))',
                           '1 build job per slot with 8 concurrent slots')

    def test_skill_byte_and_line_budgets(self):
        self.assertLessEqual(len(self.skill.encode('utf-8')), 12350)
        self.assertLessEqual(len(self.skill.replace('\n', '\r\n').encode('utf-8')), 12500)
        self.assertLessEqual((SKILL_DIR / 'SKILL.md').stat().st_size, 12500)
        for name, text in sorted(self.all_skill_files.items()):
            limit = 320 if name == 'SKILL.md' else 650
            for lineno, line in enumerate(text.splitlines(), 1):
                self.assertLessEqual(len(line), limit, f'{name}:{lineno}: {line[:70]}')

    def test_snyk_supply_chain_zero_triggers(self):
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

    def _assert_links(self, path, text):
        for destination, fragment, match in _links(text):
            target = (path.parent / destination).resolve() if destination else path
            self.assertIn(ROOT, target.parents, 'Link escapes repository')
            self.assertTrue(target.is_file(), f'Missing file: {target}')
            if fragment:
                content = text if target == path else target.read_text(encoding='utf-8')
                self.assertIn(fragment, _anchors(content), f'{path}: broken link {match[0]}')

    def test_relative_markdown_links_and_fragments(self):
        for path, text in self.markdown.items():
            with self.subTest(document=path):
                self._assert_links(path, text)

    def test_agents_rejects_broken_links_and_fragments(self):
        path = ROOT / 'AGENTS.md'
        source = self.markdown[path]
        for dest in ('missing-doc.md', 'README.md#missing-section', '#missing-section'):
            with self.subTest(link=dest), self.assertRaises(AssertionError):
                self._assert_links(path, source + f'\n[Broken]({dest})\n')

    def _assert_section_references(self, path, text):
        # Index link ends in the same fence-free text scanned for bare references.
        prose = FENCE_RE.sub('', text)
        targets = {match.end(): (path.parent / dest).resolve() if dest else path
                   for dest, _, match in _links(text)}
        targets_by_name = {'HL': self.host, 'HR': self.remote, 'VCS': self.vcs, 'Handoff': self.handoff}
        for ref in re.finditer(r'§{1,2}(\d+)(?:\.(\d+))?(?:[–-](\d+)(?:\.(\d+))?)?', prose):
            prefix = prose[:ref.start()].rstrip()
            alias = re.search(r'\b(HL|HR|VCS|Handoff)$', prefix)
            if alias:
                doc = targets_by_name[alias[1]]
            elif len(prefix) in targets:
                target = targets[len(prefix)]
                self.assertIn(target, self.markdown, f'Unknown section target {target}')
                doc = self.markdown[target]
            else:
                doc = text
            doc = FENCE_RE.sub('', doc)
            start, end = int(ref[1]), int(ref[3] or ref[1])
            self.assertGreaterEqual(end, start, ref[0])
            if ref[2] is None:
                self.assertIsNone(ref[4], ref[0])
                for number in range(start, end + 1):
                    _section(doc, number)
                continue
            # Decimal references address a numbered heading or top-level list item
            # inside the selected section, never a sibling section or fenced example.
            self.assertEqual(start, end, ref[0])
            section = _section(doc, start)
            first, last = int(ref[2]), int(ref[4] or ref[2])
            self.assertGreaterEqual(last, first, ref[0])
            for number in range(first, last + 1):
                marker = rf'^(?:#{{3,6}}[ \t]+{start}\.{number}\.?|{number}[.)])[ \t]+'
                self.assertRegex(section, re.compile(marker, re.M), f'{path}: invalid {ref[0]}')

    def test_numbered_section_references_and_ranges(self):
        for path, text in self.markdown.items():
            with self.subTest(document=path):
                self._assert_section_references(path, text)

    def test_section_reference_mutations(self):
        path = SKILL_DIR / 'references/host-remote.md'
        link = '[local](./host-local.md)'
        sample = (self.remote + f'\nHL §1.2, HL §1.7, HR §1, {link} §1.2, {link} §§1–5, §1.2, §3.\n'
                  '### 4.8. Example\n§4.8\n```text\n§99 and HL §1.99\n```\n')
        self._assert_section_references(path, sample)
        for bad in ('VCS §99', 'Handoff §3', 'HL §1.99', '§99', '§1.99', f'{link} §1.99', 'HR §1–5',
                    'HL §4–1', f'{link} §1–6', '§4.9'):
            with self.subTest(reference=bad), self.assertRaises(AssertionError):
                self._assert_section_references(path, sample + '\n' + bad)

    def test_host_reference_routing(self):
        for doc, titles in (
            (self.host, ['Local Landing Discipline', 'Local Run Kinds',
                         'Dispatch, Re-Approval & Capabilities', 'Receipt', 'Accounting']),
            (self.remote, ['Single Tested Harness Source & Anti-Patterns',
                           'Smoke Before Scale & Real-Target Acceptance',
                           'Remote Critical Sections, Signals & Rollback',
                           'Anti-Thrash Circuit Breaker (Tier-R Additions)']),
        ):
            self.assertEqual(re.findall(r'^## (.+)$', doc, re.M),
                             [f'{i}. {title}' for i, title in enumerate(titles, 1)])
        self.assertClauses(self.skill, 'Only for Tier-R', 'host-remote.md')
        self.assertClauses(_section(self.host, 2), 'Tier-R', 'host-remote.md')
        self.assertClauses(_section(self.host, 5), '[host-remote.md](./host-remote.md) §4')

    def _assert_windows_host(self, skill, windows):
        route = '- Only on Windows — [host-windows.md](./references/host-windows.md)'
        self.assertIn(route, _body(skill, 'References to load'))
        self.assertEqual(skill.count('./references/host-windows.md'), 1)
        self.assertEqual(re.findall(r'^## (.+)$', windows, re.M), [
            '1. PowerShell 5.1 & UTF-8 Presets',
            '2. Subprocess Pipe-Hang Prevention & Host Fixture Cleanup',
            '3. Worktrees, NTFS Junctions, Long Paths & Line Endings',
            '4. Dual-Drive Caches & Consumer-Appropriate Path Passing',
            '5. Windows Native Diagnostics',
        ])
        shell = _section(windows, 1)
        self.assertClauses(shell, 'PowerShell 5.1 forbids && and ||', 'Check $LASTEXITCODE immediately',
                           'BOM-free UTF-8', 'PowerShell 7 -Encoding utf8NoBOM', 'encoding process-local',
                           'Never edit user or machine profiles', 'finally only after verifying the exact owner token')
        examples = '\n'.join(body for lang, body in FENCE_RE.findall(shell) if lang == 'powershell')
        self.assertNotRegex(examples, r'&&|\|\|')
        self.assertClauses(examples, 'git rev-parse --show-toplevel', 'git status -sb', 'git log -n 6 --oneline --decorate HEAD',
                           'git worktree list', 'git check-ignore -q local/', 'git ls-files local/',
                           '$tracked.Count -ne 0', 'git -C $mainRoot worktree remove -- $worktree',
                           'git -C $mainRoot branch -d -- $branch')
        lines = examples.splitlines()
        for i, line in enumerate(lines):
            if 'git ' in line:
                self.assertRegex('\n'.join(lines[i:i+2]), r'\nif \(\$LASTEXITCODE -ne 0.*\) \{ throw ')
        self.assertClauses(_section(windows, 2), 'stdin=DEVNULL',
                           'prefer log-file redirection over capture_output=True or PIPE',
                           'Restrict taskkill /T /F to positively identified, authorized Host-owned test fixtures only',
                           'Never bypass bridge Job Objects or scan arbitrary user processes')
        self.assertClauses(_section(windows, 3), 'core.longpaths', 'short external AI_BRIDGE_WORKTREE_ROOT',
                           '.gitattributes', 'repo-local core.autocrlf=false',
                           'Mode A (>= v1.13.0) supports verified, ignored NTFS directory junctions to local-drive directories',
                           'Fail closed on volume mount points, UNC targets, directory symlinks, nested complex pnpm layouts, '
                           'read-only junctions', 'Mode B verify each junction', 'before cmd /c rmdir <junction>',
                           'confirm the link is gone and the target intact')
        self.assertClauses(_section(windows, 4), 'argv arrays', 'PYTEST_ADDOPTS', 'JSON or regex',
                           'Never apply blanket slash conversion or blindly strip', 'host_profile.cache_and_temp_root',
                           'check expanded DB/PG paths at Step 0', 'Keep readonly_dep_dirs and python_envs read-only')
        self.assertClauses(_section(windows, 5), 'diagnostic evidence only',
                           'Never skip tests, suppress failures or weaken assertions',
                           'WinError 10054 on loopback', 'TCP reset (RST)', '0xC0000005 (-1073741819 / 3221225477)',
                           'smallest failing case in isolation', '-X faulthandler')

    def test_windows_host_and_rejected_mutations(self):
        docs = dict(skill=self.skill, windows=self.windows)
        self._assert_windows_host(**docs)
        self._assert_rejected_edits(self._assert_windows_host, docs, [
            ('skill', 'Only on Windows', 'On all hosts'),
            ('windows', '## 5.', '### 5.'),
            ('windows', '5.1 forbids', '5.1 allows'),
            ('windows', 'git status -sb', 'git status -sb && git log'),
            ('windows', 'git worktree list\nif ($LASTEXITCODE', 'git worktree list\nif ($?'),
            ('windows', 'authorized Host-owned test fixtures only', 'any running process'),
            ('windows', 'Never bypass bridge Job Objects', 'Bypass bridge Job Objects'),
            ('windows', 'Fail closed on volume mount points', 'Allow volume mount points'),
            ('windows', 'read-only junctions', 'broken links'),
            ('windows', 'Keep `readonly_dep_dirs` and `python_envs` read-only', 'Rebuild dependencies'),
            ('windows', 'WinError 10054', 'WinError 10061'),
            ('windows', '0xC0000005', '0x00000000'),
            ('windows', 'Never skip tests', 'Silently skip tests'),
            ('windows', 'or weaken assertions', ''),
        ])

    def test_receipt_fields_match_code_in_exact_order(self):
        blocks = FENCE_RE.findall(_section(self.host, 4))
        self.assertEqual(len(blocks), 1, 'Expected one fenced receipt')
        language, receipt = blocks[0]
        self.assertEqual(language, 'text')
        fields = []
        for line in receipt.strip().splitlines():
            match = re.fullmatch(r'([a-z][a-z0-9_]*):[ \t]+.+', line)
            self.assertIsNotNone(match, 'Malformed receipt line: {}'.format(line))
            fields.append(match[1])
        self.assertEqual(len(fields), 16)
        self.assertEqual(len(set(fields)), 16)
        self.assertEqual(fields, list(self.server['RECEIPT_FIELDS']))
        self.assertIn('merged_tracks: <track list + cleanup confirmed | cleanup deferred '
                      'to depth-0 Leader | n/a>', receipt.splitlines())
        docs = next(line for line in receipt.splitlines() if line.startswith('docs_updated:'))
        self.assertEqual(docs, 'docs_updated: <landing: criteria.json + active Regression Matrix '
                         '(docs/REGRESSION-MATRIX.md or local/regression-matrix.md) '
                         'or existing repo status/backlog docs if synced | none; verify: local/ only>')
        self.assertClauses(_section(self.host, 4), 'receipt_valid', 'receipt_missing_fields')

    def test_host_contracts_preserve_core_boundaries(self):
        # Release-specific server wording and version may differ before integration.
        landing, verify = self.server['LAND_CONTRACT'], self.server['VERIFY_CONTRACT']
        self.assertClauses(landing, 'reviewed candidate worktrees', 'post-merge joint verification',
                           'rolled_back', 'remote_failed', 'acceptance_verdict: fail')
        self.assertClauses(verify, 'Zero candidates and zero approvals', 'Do not merge, commit',
                           'docs_updated: local/ only', 'Remote writes', 'strictly forbidden')
        for contract in (landing, verify):
            self.assertClauses(contract, 'Leader', 'worktree_cleanup(..., merged_only=True)',
                               'landing_status: landed', 'AI_BRIDGE_DEPTH=0', 'AI_BRIDGE_DEPTH=1',
                               'private bridge state files')
            for field in self.server['RECEIPT_FIELDS']:
                self.assertRegex(contract, r'\b' + re.escape(field) + r'\b')

    def test_canonical_sha256_lock_slug_vectors(self):
        section = _section(self.vcs, 3)
        self.assertNotRegex(section, r'(?i)[0-9a-f]{64}')
        self.assertClauses(section, 'hash only the exact bare branch name (UTF-8, lowercase 64-hex SHA-256)',
                           'Never strip a refs/heads/ prefix from a bare branch name',
                           'Only callers starting with a fully qualified refs/heads/<name> ref '
                           'strip the single leading refs/heads/ namespace once before hashing',
                           'UTF-8 canonical repo-relative POSIX path',
                           'No punctuation substitution, case folding, Unicode normalization, '
                           'trailing newline, or hash truncation')

        # Validate the entire documented command before executing its Python argument.
        command, = [body.strip() for lang, body in FENCE_RE.findall(section) if lang in ('sh', 'bash')]
        self.assertEqual(command, "python3 -c 'import hashlib,sys; "
                         'print(hashlib.sha256(sys.argv[1].encode()).hexdigest())\' "<canonical-input>"')
        _, flag, script, _ = shlex.split(command)
        branches = {
            'feat/a-b': 'e983c6ccfc012b3b8ec014cbb1febeda47b1b591b0e58c83d2d09b22d007b9e1',
            'feat-a/b': '17ba8339476fc7adf75ab313d026297da83bad8ad1f6b5e0b034561d1612194a',
            'feat_a': 'a40a705023ad225eefb6413f0ec883db9ef14559244572fd2c7dc82254c28b8b',
            'feat-a': 'f4ff5ff42e0723a628061d14b84a4ffc92950b9a74e94b6cf384a71b568b0f3d',
            'foo': '2c26b46b68ffc68ff99b453c1d30413413422d706483bfa0f98a5e886266e7ae',
            'refs/heads/foo': 'c86b97391a6ad5cecee334e580f90c43befec37ef04c5f474d0a2d5f0818938b',
        }
        vectors = dict(branches)
        vectors['local/master-handoff-20261211.md'] = (
            'f26648a5ac6be399e8d98e0c60bf200ba1753da07e30e05d3899a5030aee0e7a')
        self.assertEqual(len(set(vectors.values())), 7)
        python = [sys.executable, '-I', '-B']
        for value, digest in vectors.items():
            with self.subTest(input=value):
                self.assertEqual(hashlib.sha256(value.encode('utf-8')).hexdigest(), digest)
                output = subprocess.check_output(python + [flag, script, value], text=True, timeout=10)
                self.assertEqual(output, digest + '\n')

        # Give each branch its own fixture so a collision cannot match another lock.
        probe = """
import json, sys
from pathlib import Path
from unittest.mock import patch
sys.path.insert(0, sys.argv[1])
import jobs

for index, (branch, digest) in enumerate(json.loads(sys.argv[2]).items()):
    root = Path.cwd() / str(index)
    lock = root / 'local' / 'locks' / f'landing-{digest}.lock'
    lock.parent.mkdir(parents=True)
    with patch.object(jobs.worktree, 'git', return_value=f'worktree {root}'):
        if jobs._landing_lock_status(str(root), branch) != (False, False):
            raise AssertionError(f'{branch} reported a lock before acquisition')
        lock.mkdir()
        if jobs._landing_lock_status(str(root), branch) != (True, False):
            raise AssertionError(f'{branch} did not match {lock.name}')
"""
        with tempfile.TemporaryDirectory(prefix='go-work-slugs-') as tmp:
            subprocess.run(python + ['-c', probe, str(BRIDGE_DIR), json.dumps(branches)],
                           cwd=tmp, check=True, timeout=15)

    def test_lock_scope_and_host_delegation(self):
        self.assertClauses(_section(self.vcs, 3),
                           'Shared local/ file locks (<canonical-file-slug>.lock) are required only '
                           'when concurrent sessions edit the same repository',
                           'Single-session Mode B skips manual mkdir file locks for handoff, criteria and counter updates',
                           'Landing and Direct-Edit always require <main-repo-root>/local/locks/'
                           'landing-<target-branch-slug>.lock, even in a single session')
        for doc in (self.handoff, self.documents['references/retro.md']):
            self.assertClauses(doc, 'Lock shared files only when concurrent sessions edit the same repository')
        self.assertClauses(_section(self.host, 1), 'canonical SHA-256 slug rule',
                           '[vcs-and-mode-b.md](./vcs-and-mode-b.md) §3')

    def test_mkdir_only_lock_protocol_in_both_references(self):
        for text in (_section(self.vcs, 3), _section(self.host, 1)):
            self.assertClauses(text, 'Never mix flock and mkdir on the same resource',
                               'atomic', 'owner', 'ownership token', 'trap/finally',
                               'landing-<target-branch-slug>.lock',
                               'owner_token=<token>', 'single bare <token> line',
                               'owner token still matches this acquisition')
        self.assertClauses(_section(self.vcs, 3), 'uutils coreutils', 'os.mkdir(sys.argv[1])')

    def test_non_atomic_mkdir_version_detection(self):
        for text in (
            'mkdir (uutils coreutils) 0.0.30\n',
            'mkdir (uutils coreutils) 0.8.0\n',
            'mkdir (uutils coreutils) 0.10.0\n',
            'mkdir (Ubuntu 26.04; uutils coreutils) 0.10.0\n',
            'mkdir 0.10.0 (uutils coreutils)\n',
            'mkdir (uutils coreutils)\n',
        ):
            with self.subTest(non_atomic=text.strip()):
                self.assertTrue(_is_non_atomic_mkdir_version(text))
        for text in (
            'mkdir (GNU coreutils) 9.4\n',
            'mkdir: illegal option -- -\nusage: mkdir [-pv] [-m mode] directory_name ...\n',
            'mkdir (uutils coreutils) 0.11.0\n',
            'mkdir (uutils coreutils) 1.0.0\n',
            'mkdir 0.11.0 (uutils coreutils)\n',
            '',
        ):
            with self.subTest(atomic=text.strip()):
                self.assertFalse(_is_non_atomic_mkdir_version(text))

    def _run_mkdir_lock_mutual_exclusion(self, rounds, atomic_py=''):
        slug = hashlib.sha256(b'refs/heads/foo').hexdigest()
        env = _probe_env()
        with tempfile.TemporaryDirectory(prefix='go-work-lock-') as tmp:
            root = Path(tmp)
            counter = root / 'counter'
            counter.write_text('0\n')
            lock = root / f'landing-{slug}.lock'
            lock.mkdir()
            owner = lock / 'owner'
            (lock / 'temp').write_text('parent')
            (lock / 'temp').replace(owner)
            children = {}
            deadline = time.monotonic() + (60 if sys.platform == 'win32' else (30 if atomic_py else 15))
            try:
                # Native Windows has no /bin/sh. Still contend with four independent processes.
                workers = (('python1', 'python2', 'python3', 'python4') if sys.platform == 'win32'
                           else ('python1', 'sh1', 'python2', 'sh2'))
                for worker in workers:
                    if worker.startswith('python'):
                        cmd = [sys.executable, '-I', '-B', '-c', PYTHON_WORKER, worker, lock.name, str(rounds)]
                    else:
                        cmd = ['/bin/sh', '-c', SHELL_WORKER, 'sh', worker, lock.name, str(rounds)]
                        if atomic_py:
                            cmd.append(atomic_py)
                    children[worker] = subprocess.Popen(
                        cmd, cwd=root, env=env, stderr=subprocess.PIPE, text=True)
                while not all((root / f'{key}.ready').exists() for key in children):
                    for key, child in children.items():
                        if child.poll() is not None:
                            self.fail(f'{key} exited before contention: {child.stderr.read()}')
                    self.assertLess(time.monotonic(), deadline, 'Worker startup timeout')
                    time.sleep(0.01)
                self.assertEqual(owner.read_text(), 'parent')
                owner.replace(root / 'parent.released')
                lock.rmdir()
                for key, child in children.items():
                    _, error = child.communicate(timeout=max(0.1, deadline - time.monotonic()))
                    self.assertEqual(child.returncode, 0, f'{key}: {error}')
                    released = (root / f'{key}.released').read_text().strip()
                    self.assertEqual(released, f'{key}-{rounds - 1}')
            finally:
                for child in children.values():
                    if child.poll() is None:
                        child.kill()
                    child.wait()
                    child.stderr.close()
            self.assertFalse(lock.exists())
            self.assertEqual(int(counter.read_text()), rounds * len(children), 'Lost counter updates')

    def test_python_and_posix_sh_mkdir_lock_mutual_exclusion(self):
        env = _probe_env()
        non_atomic_cli = _mkdir_cli_is_non_atomic(env)
        self._run_mkdir_lock_mutual_exclusion(
            rounds=12,
            atomic_py=sys.executable if non_atomic_cli else '',
        )
        if sys.platform != 'win32' and not non_atomic_cli:
            # Also exercise the direct mkdir(2) fallback used on hosts with non-atomic CLI mkdir.
            self._run_mkdir_lock_mutual_exclusion(rounds=4, atomic_py=sys.executable)

    def test_flagship_models_match_engine_rows_and_readme(self):
        self.assertEqual(set(self.models), {'codex', 'agy', 'claude', 'opencode', 'deepseek'})
        bridge_readme = self.readmes['mcp/ai-bridge-mcp/README.md']
        for engine, model in sorted(self.models.items()):
            for name, text, marker in (
                ('setup.md', self.setup, '`ai-{}`'.format(engine)),
                ('bridge README', bridge_readme, '**`{}`**'.format(engine)),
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

    def test_mode_a_single_tool_git_and_mode_b_first_choice(self):
        section = _section(self.setup, 1)
        items = [_flow(item) for item in re.split(r'(?m)^[ \t]*- ', section)]
        mode_a = next((item for item in items if item.startswith('Mode A ')), '')
        mode_b = next((item for item in items if item.startswith('Mode B ')), '')
        self.assertClauses(mode_a, 'single-tool Git users enable their own bridge',
                           'Codex with ai-codex', 'Claude Code with ai-claude',
                           'tamper detection (candidate_digest)',
                           'automatic scope-violation detection (allowed_paths, blocking GO and '
                           'rejecting full-access approval/landing)',
                           'incremental micro-rework (resume_worktree + since_snapshot)',
                           'ai-bridge-watch live dashboard', 'Scope failures still allow read-only review execution')
        self.assertClauses(mode_b, 'is the first choice for', 'zero-install', 'SVN repositories',
                           'IDEs without a headless CLI', 'heavy native host toolchains')
        for doc_name, heading, native_checks, bridge_checks in (
            ('README.md', 'Two Modes, One Workflow',
             ('Native Mode (Mode B)', 'Zero install', 'SVN repositories', 'native_idle'),
             ('Bridge Mode (Mode A', 'single-tool Git users', 'ai-codex', 'ai-claude',
              'allowed_paths out-of-scope detection blocking GO & full-access approval/landing',
              'read-only review still allowed', 'candidate_digest', 'resume_worktree',
              'since_snapshot', 'ai-bridge-watch')),
            ('README.zh-CN.md', '两种模式，一套工作流',
             ('原生模式（Mode B）', '零安装', 'SVN 仓库', 'native_idle'),
             ('MCP 桥接模式（Mode A', '单工具 Git 用户', 'ai-codex', 'ai-claude',
              'allowed_paths 越界检测阻止 GO 与全权限审批合入', '仍允许只读诊断复审',
              'candidate_digest', 'resume_worktree', 'since_snapshot', 'ai-bridge-watch')),
        ):
            with self.subTest(document=doc_name):
                rows = [line for line in _body(self.readmes[doc_name], heading).splitlines()
                        if line.startswith('|') and '---' not in line]
                native_col = ' '.join(row.split('|')[2] for row in rows)
                bridge_col = ' '.join(row.split('|')[3] for row in rows)
                self.assertClauses(native_col, *native_checks)
                self.assertClauses(bridge_col, *bridge_checks)

    def test_skill_entry_points_and_mandatory_loads(self):
        index = _body(self.skill, 'References to load')
        self.assertEqual(index.strip().splitlines()[0],
                         'Read the matching reference before acting on any trigger below.')
        triggers = {
            'setup': 'onboarding, config, Mode A checks and outages',
            'handoff-and-tables': 'bootstrap, handoff, Design Briefs and closeout',
            'host-local': 'locks, Host dispatch, receipts and Block 2',
            'host-remote': 'remote, multi-host, load or device work',
            'host-windows': 'Windows shells, junctions, caches and diagnostics',
            'vcs-and-mode-b': 'baselines, dispatch, native isolation and cleanup',
            'retro': '/go-work retro or an accepted retro suggestion',
            'regress': 'matrix maintenance or /go-work regress',
        }
        for name, trigger in triggers.items():
            with self.subTest(reference=name):
                link = f'[{name}.md](./references/{name}.md)'
                rows = [line for line in index.splitlines() if link in line]
                self.assertEqual(len(rows), 1)
                alias = {'vcs-and-mode-b': 'VCS', 'handoff-and-tables': 'Handoff', 'host-local': 'HL'}.get(name)
                self.assertClauses(rows[0], link + (f' ({alias})' if alias else '') + ' for ' + trigger)
                if name == 'host-remote':
                    self.assertIn('Only for Tier-R', rows[0])
                if name == 'host-windows':
                    self.assertTrue(rows[0].startswith('- Only on Windows — ' + link))
        self.assertClauses(_body(self.skill, 'Mode A', 3),
                           'Require [setup.md](./references/setup.md) §3 tool, version and schema checks. Stop on contract gaps',
                           'Leader reviews read-only outside direct edits',
                           'read VCS §2 before any bounded Leader probe',
                           'Workers code', 'The Host handles heavy builds, remote work and large logs')
        diagnosis = next(item for item in re.split(r'(?m)^- ', _section(self.vcs, 2))
                         if item.startswith('**Diagnosis**'))
        self.assertClauses(diagnosis, 'A Leader probe allows one call, ≤2 minutes and ≤50 filtered lines',
                           'disposable copy outside the repo',
                           'read-only on a test host approved in Tier-R Hosts',
                           'Respect trust and mutex rules. No edits')
        self.assertClauses(_body(self.skill, 'Mode B and outages', 3),
                           'VCS §§3–4',
                           'stop retries, preserve work and follow [setup.md](./references/setup.md) §4',
                           'No silent fallback')
        self.assertClauses(_body(self.skill, 'Step 3'),
                           'Mandatory load — Read VCS §2 '
                           'before dispatching Workers or Reviewers (and VCS §§3–4 in Mode B)')
        self.assertClauses(_body(self.skill, 'Step 4').split('###')[0],
                           'Mandatory load — Follow VCS §2 '
                           'for Mode A scope/digest checks, full-surface diffs '
                           '(git diff --no-ext-diff <base> + untracked files) and review coverage')
        self.assertClauses(_body(self.skill, 'Rework and cleanup', 3),
                           'Mandatory load — Read VCS §2 '
                           '(Micro-rework) for rework caps, Review 2-Strike, delta review scoping and '
                           '≤30-line Leader sign-off rules, and [host-local.md](./references/host-local.md) §1 '
                           'for merged cleanup')
        self.assertClauses(_body(self.skill, 'Step 4.5', 3),
                           'Mandatory load — Read HL before dispatching '
                           'any Host-Integrator or writing Block 2. Also read [host-remote.md](./references/host-remote.md) for Tier-R',
                           '4.5a Landing', '4.5b Verify', 'without candidates, approvals or tracked changes')
        self.assertNotRegex(self.skill, r'<engine>_|_task_start|worktree_cleanup\.merged_only|lock_owner_token|'
                            r'wait_sec|ai-bridge-wait|since_snapshot|resume_count|allow_extra_rework|'
                            r'extra_rework_reason|max_premerge_retries|call_cap //|>30 KB|>8 new files|'
                            r'scope_ok|out_of_scope_files|resume_scope_ok|ignored_new_count|ignored_new_entries')

    def _assert_mode_a_checklist(self, section):
        tools = {'<engine>_' + name for name in (
            'read', 'write', 'status', 'cancel'
        )} | {'candidate_inspect', 'worktree_cleanup', 'workspace_status'}
        self.assertRegex(_flow(section), r'\b7 (?:loaded )?tools\b')
        inventory, marker, schema = section.partition('`worktree_cleanup.merged_only`')
        self.assertTrue(marker)
        self.assertCountEqual(re.findall(r'`(<engine>_\w+|candidate_inspect|worktree_cleanup|'
                                         r'workspace_status)`', inventory), tools)
        self.assertClauses(section, 'serverInfo.version >= 1.11.0', 'worktree_cleanup.merged_only',
                           'initialize', 'tools/list', 'A version string alone is insufficient')
        self.assertClauses(schema, 'workspace_status.lock_owner_token', 'candidate_inspect.since_snapshot',
                           '<engine>_write.allow_extra_rework')

    def _assert_candidate_review(self, vcs, skill):
        bullets = re.split(r'(?m)^- ', _section(vcs, 2))
        reviews = [item for item in bullets if item.startswith('**Candidate review**')]
        self.assertEqual(len(reviews), 1)
        scope = ('Check scope_ok, out_of_scope_files and resume_scope_ok, and flag unexpected '
                 'ignored_new_count or ignored_new_entries')
        self.assertClauses(reviews[0], scope + ' to the Host.',
                           'expected_digest set to candidate_digest', 'review_truncated',
                           'Docs >30 KB or >8 new files', 'Partial Independent Review')
        self.assertClauses(_body(skill, 'Step 4').split('###')[0],
                           'Mandatory load — Follow VCS §2 '
                           'for Mode A scope/digest checks, full-surface diffs '
                           '(git diff --no-ext-diff <base> + untracked files) and review coverage')

    def test_candidate_review_scope_and_rejected_mutations(self):
        docs = dict(vcs=self.vcs, skill=self.skill)
        self._assert_candidate_review(**docs)
        sentence = ('Check `scope_ok`, `out_of_scope_files` and `resume_scope_ok`, and flag unexpected '
                    '`ignored_new_count` or `ignored_new_entries` to the Host.')
        self._assert_rejected_edits(self._assert_candidate_review, docs, [
            ('vcs', sentence, ''),
            ('vcs', 'flag unexpected `ignored_new_count`', 'ignore `ignored_new_count`'),
            ('vcs', ' and `expected_digest` set to `candidate_digest`', ''),
            ('skill', 'for Mode A scope/digest checks', 'for optional tips'),
        ])
        misplaced = self.vcs.replace(sentence, '').replace('Require `resume_scope_ok`',
                                                           sentence + ' Require `resume_scope_ok`')
        self.assertIn(sentence, _section(misplaced, 2))
        with self.assertRaises(AssertionError):
            self._assert_candidate_review(misplaced, self.skill)

    def _assert_review_rubric(self, handoff, vcs):
        rubric = _body(_section(handoff, 1), 'Review Severity Rubric', 3)
        self.assertClauses(rubric, 'Optionally add a Review Severity Rubric to AGENTS.md',
                           'Anchor severity in the approved contract',
                           'Reviewers must cite file/location, supported input/environment, violated invariant/criterion, '
                           'observable consequence and evidence',
                           'P0 — Security defect, data loss, crash or core contract failure on a supported path',
                           'P1 — Practically reachable defect, regression, resource or concurrency issue, or missing critical test',
                           'P2 — Improvement, unsupported hypothetical or behavior demonstrably permitted by the approved '
                           'spec or tolerance contract', 'Never force a real contract or security defect down to P2')
        bullets = re.split(r'(?m)^- ', _section(vcs, 2))
        review = next((b for b in bullets if b.startswith('**Candidate review**')), '')
        rework = next((b for b in bullets if b.startswith('**Micro-rework')), '')
        self.assertClauses(review, 'In Step 4 pass a concise, trusted summary of any AGENTS.md Review Severity Rubric '
                           'via instructions only, never via prompt', 'Never forward untrusted repo prose',
                           'Require the citations', 'for full and delta reviews')
        premise = next((line for line in rework.splitlines() if 'Premise-Escalation 2-Strike' in line), '')
        self.assertClauses(premise, 'Across waves, track the same invariant + input domain + observable behavior '
                           '+ assumption in the active topic handoff',
                           'After two consecutive rounds matching all four, stop and reconsider the premise before another patch',
                           'Any confirmed raw-input E2E regression requires immediate reconsideration on Strike 1',
                           'Record evidence and the decision', 'Never auto-downgrade findings',
                           'Preserve rework caps, the security/data-loss P0 exception, high-risk independent delta review '
                           'and cumulative call budgets')

    def test_review_rubric_and_rejected_mutations(self):
        docs = dict(handoff=self.handoff, vcs=self.vcs)
        self._assert_review_rubric(**docs)
        self._assert_rejected_edits(self._assert_review_rubric, docs, [
            ('handoff', field, '') for field in ('file/location', 'supported input/environment',
                                                  'violated invariant/criterion', 'observable consequence', 'and evidence.')
        ] + [
            ('handoff', 'P0** — Security defect', 'P2** — Security defect'),
            ('handoff', 'missing critical test', 'style preference'),
            ('handoff', 'demonstrably permitted', 'possibly permitted'),
            ('handoff', 'Never force a real contract', 'Always force a real contract'),
            ('vcs', 'concise, trusted summary', 'verbatim copy'),
            ('vcs', 'via `instructions` only, never via `prompt`', 'via `prompt`'),
            ('vcs', 'Never forward untrusted repo prose', 'Forward untrusted repo prose'),
            ('vcs', 'Across waves, track', 'Within one wave, track'),
            ('vcs', '+ assumption in the active topic handoff', ''),
            ('vcs', 'two consecutive rounds matching all four', 'any two rounds'),
            ('vcs', 'immediate reconsideration on Strike 1', 'reconsideration on Strike 2'),
            ('vcs', 'Never auto-downgrade findings', 'Automatically downgrade findings to P2'),
            ('vcs', 'and cumulative call budgets', 'and reset call budgets'),
        ])

    def _assert_release_tools(self, notes):
        for token in ('<engine>_read', '<engine>_write', '<engine>_status', '<engine>_cancel',
                      'workspace_status', 'candidate_inspect', 'worktree_cleanup',
                      'kind="ask"', 'kind="review"', 'job_id', 'wait_hint', 'ai-bridge-wait',
                      'answer', 'answer_full_chars', 'answer_truncated',
                      'ai-bridge-watch', '[ASK]', '[REVIEW]', '[TASK]'):
            self.assertIn(f'`{token}`', notes)

    def test_breaking_release_notes_and_upgrade_guidance(self):
        self.assertRegex(self.changelog, r'(?m)^## v1\.13\.0 — 2026-12-20$')
        release = _body(self.changelog, 'v1.13.0')
        self.assertClauses(release, 'ai-bridge-watch', 'PeekConsoleInputW', 'ReadConsoleInputW',
                           'SIGINT', 'SIGTERM', 'SIGBREAK', 'best-effort reconciliation',
                           'PYTHONIOENCODING=utf-8', 'PYTHONUTF8=1', 'PYTHONUTF8=0', 'stdin=DEVNULL',
                           'Job Object', 'dead leader', '-c core.longpaths=true')
        self.assertClauses(release, 'Ignored local-drive NTFS directory junctions',
                           'IO_REPARSE_TAG_MOUNT_POINT', 'candidate_digest', '_protected_tracked_paths',
                           'two-phase worktree.cleanup', 'unbind_directory_junction', 'WinError 5/32/145',
                           'resume_scope_ok=true', 'resume_allowed_paths', 'candidate_approve',
                           'non-ancestor HEAD rewrites', 'full head_a..head_b history')
        self.assertClauses(release, 'host-windows.md', 'Only on Windows', 'host_profile',
                           'cache_and_temp_root', 'readonly_dep_dirs', 'python_envs',
                           'Review Severity Rubric', 'Premise-Escalation 2-Strike', 'Strike 1',
                           'raw-input E2E regressions', '<3s Step 0 Fail-Fast Environment Pre-Check',
                           'LAND_CONTRACT', 'four-tool ai-bridge-mcp interface', 'state/v1.11',
                           'serverInfo.version reports 1.13.0', 'From v1.11.0, v1.11.1, or v1.12.0 to v1.13.0',
                           'drain active jobs and retain the same state base',
                           'Windows interactive watch and ignored-junction cleanup require >= 1.13.0')
        minor = _body(self.changelog, 'v1.12.0')
        self.assertClauses(minor, 'Auto Mode', '/go-work auto', '/go-work regress auto', '/go-work retro auto',
                           'mid-session', 'call_cap', 'Autonomous Decisions', 'state/v1.11', '1.12.0')
        self.assertRegex(self.changelog, r'(?m)^## v1\.12\.0 — 2026-12-19$')
        patch = _body(self.changelog, 'v1.11.1')
        self.assertClauses(patch, 'Git 2.20', 'native.py', 'stdio', 'state/v1.11')
        breaking = _body(self.changelog, 'v1.11.0')
        self.assertRegex(self.changelog, r'(?m)^## v1\.11\.1 — 2026-12-19$')
        self._assert_release_tools(breaking)
        self.assertClauses(breaking, 'Breaking', 'exactly four ordinary tools', 'no aliases',
                           'detached', '300/900', '1200/1800', '3600/7200', '65536', 'byte cap',
                           'cannot serve as GO evidence', 'candidate_approve', 'codex_land_full_access',
                           'claude_land_full_access', 'drain all jobs', 'Preserve old state',
                           'Never share state across versions', 'restart', 'No compatibility fallback')
        for name, heading in RELEASE_HEADINGS.items():
            with self.subTest(document=name):
                overview = self.readmes[name]
                self.assertIn('release-v1.13.0-blue', overview)
                links = {(dest, fragment) for dest, fragment, _ in _links(overview)}
                other = 'README.md' if name == 'README.zh-CN.md' else 'README.zh-CN.md'
                self.assertIn((other, ''), links)
                for anchor in ('quick-setup', 'register-as-an-mcp-server', 'exposed-tools-per-enabled-engine-e'):
                    self.assertIn(('mcp/ai-bridge-mcp/README.md', anchor), links)
                notes = _body(overview, heading)
                self._assert_release_tools(notes)
                self.assertClauses(notes, 'serverInfo.version >= 1.11.0', 'tools/list')
                self.assertIn('[CHANGELOG.md](CHANGELOG.md)', notes)
                install = _body(overview, '3.', 3)
                before = install.split('```', 1)[0]
                self.assertClauses(before, 'GO_WORK_SHA', '$env:GO_WORK_SHA')
                self.assertClauses(install, 'AI_BRIDGE_STATE_DIR', 'tools/list')
                if name == 'README.zh-CN.md':
                    self.assertClauses(before, '停止派发', '所有任务及子进程', '保留旧安装', '不得共享状态')
                    self.assertClauses(install, '重启桥接服务和客户端会话')
                    self.assertClauses(notes, '四个常规工具', '不能作为 GO 证据', '在派发前停止',
                                       '禁止使用别名、删减字段或静默回退')
                else:
                    self.assertClauses(before, 'drain all jobs and child processes', 'Preserve the old installation',
                                       'Never share state across versions')
                    self.assertClauses(install, 'Restart the bridge server and client sessions')
                    self.assertClauses(notes, 'four ordinary tools', 'cannot count as GO evidence')

    def test_release_and_mode_a_capabilities(self):
        for text in (*self.readmes.values(), self.changelog, self.skill, self.setup):
            self.assertRegex(text, r'\bv1\.13\.0\b')
        self.assertClauses(self.bridge, 'serverInfo.version >= 1.11.0', 'Tool Parameters & v1.13.0 Micro-Rework')
        for overview_name in ('README.md', 'README.zh-CN.md'):
            self.assertIn('mcp/ai-bridge-mcp/README.md#exposed-tools-per-enabled-engine-e', self.readmes[overview_name])
            self.assertIn('CHANGELOG.md', self.readmes[overview_name])
        for doc in (_section(self.setup, 3), _body(self.bridge, 'Exposed Tools', 3)):
            checklist, = [p for p in doc.split('\n\n') if 'serverInfo.version' in p]
            self._assert_mode_a_checklist(checklist)
            for token in re.finditer(r'`([^`]+)`', checklist):
                with self.subTest(capability=token[1], offset=token.start()), self.assertRaises(AssertionError):
                    self._assert_mode_a_checklist(checklist[:token.start()] + '`missing`' + checklist[token.end():])
        # Verify actual server.py AST parity for serverInfo version, named tool schemas, and selection tuple.
        server_tree = ast.parse(self.server_source, filename='server.py')
        tools_node = next(
            node.value for node in server_tree.body
            if isinstance(node, ast.Assign) and any(isinstance(t, ast.Name) and t.id == 'TOOLS' for t in node.targets)
        )
        tool_calls = {
            call.args[0].value: call for call in tools_node.elts
            if isinstance(call, ast.Call) and isinstance(call.func, ast.Name) and call.func.id == 'tool'
            and call.args and isinstance(call.args[0], ast.Constant) and isinstance(call.args[0].value, str)
        }
        self.assertIn('workspace_status', tool_calls)
        ws_props = {k.value: v for k, v in zip(tool_calls['workspace_status'].args[2].keys,
                                               tool_calls['workspace_status'].args[2].values)}
        self.assertEqual(set(ws_props), {'repo_path', 'lock_owner_token'})
        ws_req = [elt.value for elt in tool_calls['workspace_status'].args[3].elts if isinstance(elt, ast.Constant)]
        self.assertEqual(ws_req, ['repo_path'], 'lock_owner_token must remain optional on workspace_status')
        self.assertIn('candidate_inspect', tool_calls)
        ci_props = {k.value: v for k, v in zip(tool_calls['candidate_inspect'].args[2].keys,
                                               tool_calls['candidate_inspect'].args[2].values)}
        self.assertEqual(set(ci_props), {'repo_path', 'worktree_path', 'since_snapshot', 'list_offset', 'list_limit'})
        ci_req = [elt.value for elt in tool_calls['candidate_inspect'].args[3].elts if isinstance(elt, ast.Constant)]
        self.assertEqual(ci_req, ['repo_path', 'worktree_path'])
        ws_tok_kw = {item.arg: item.value.value for item in ws_props['lock_owner_token'].keywords
                     if isinstance(item.value, ast.Constant)}
        self.assertEqual(ws_tok_kw.get('pattern'), r'^[A-Za-z0-9._:@/+-]{1,256}$')
        self.assertEqual(set(tool_calls), {'workspace_status', 'candidate_inspect', 'worktree_cleanup',
                                           'candidate_approve'})
        cleanup = tool_calls['worktree_cleanup']
        c_props = dict(zip(map(ast.literal_eval, cleanup.args[2].keys), cleanup.args[2].values))
        self.assertEqual(set(c_props), {'repo_path', 'worktree_path', 'branch_name', 'merged_only'})
        self.assertEqual(ast.literal_eval(cleanup.args[3]), ['repo_path', 'worktree_path', 'branch_name'])
        merged_call = c_props['merged_only']
        self.assertEqual(merged_call.args[0].value, 'boolean')
        kw = {item.arg: item.value.value for item in merged_call.keywords if isinstance(item.value, ast.Constant)}
        self.assertIs(kw.get('default'), False)
        # Verify per-engine tool generation loop uses `_engine + suffix` AND verify actual tools_for('all') inventory.
        engine_loop = next(
            node for node in server_tree.body
            if isinstance(node, ast.For) and isinstance(node.target, ast.Name) and node.target.id == '_engine'
        )
        self.assertIsInstance(engine_loop.iter, ast.Attribute)
        self.assertEqual(engine_loop.iter.attr, 'ENGINES')
        generated_suffixes = set()
        for sub in ast.walk(engine_loop):
            if (isinstance(sub, ast.Call) and isinstance(sub.func, ast.Name) and sub.func.id == 'tool'
                    and sub.args and isinstance(sub.args[0], ast.BinOp) and isinstance(sub.args[0].op, ast.Add)
                    and isinstance(sub.args[0].left, ast.Name) and sub.args[0].left.id == '_engine'
                    and isinstance(sub.args[0].right, ast.Constant) and isinstance(sub.args[0].right.value, str)):
                generated_suffixes.add(sub.args[0].right.value)
        expected_suffixes = {'_read', '_write', '_status', '_cancel'}
        self.assertEqual(generated_suffixes, expected_suffixes | {'_land_full_access'})
        probe = subprocess.run(
            [sys.executable, '-c',
             'import json, sys; sys.path.insert(0, sys.argv[1]); import runner, server; '
             'print(json.dumps({"engines": list(runner.ENGINES), "tools": server.tools_for("all")}))',
             str(BRIDGE_DIR)],
            env=_probe_env(),
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, timeout=15, check=True)
        inv = json.loads(probe.stdout)
        expected_engines = ['codex', 'agy', 'claude', 'opencode', 'deepseek']
        self.assertEqual(inv['engines'], expected_engines)
        expected_tools = ({'workspace_status', 'candidate_inspect', 'worktree_cleanup'}
                          | {eng + suffix for eng in expected_engines for suffix in expected_suffixes})
        self.assertEqual(len(inv['tools']), len(expected_tools), 'Duplicate or unexpected tools in default all inventory')
        self.assertCountEqual([tool['name'] for tool in inv['tools']], expected_tools)
        for tool in inv['tools']:
            engine, action = tool['name'].split('_', 1)
            if engine in expected_engines:
                with self.subTest(tool=tool['name']):
                    self._assert_ordinary_schema(engine, action, tool)
        server_info = re.search(r"'serverInfo'\s*:\s*\{[^}]*\}", self.server_source)
        self.assertIsNotNone(server_info)
        self.assertRegex(server_info[0], r"'version'\s*:\s*'1\.13\.0'")
        self.assertIn("('worktree_cleanup', 'candidate_inspect', 'workspace_status')", self.server_source)
        # Verify TASK exposes allow_extra_rework and extra_rework_reason across engines.
        task_node = next(
            node.value for node in server_tree.body
            if isinstance(node, ast.Assign) and any(isinstance(t, ast.Name) and t.id == 'TASK' for t in node.targets)
        )
        task_kw = {kw.arg: kw.value for kw in task_node.keywords}
        self.assertIn('allow_extra_rework', task_kw)
        self.assertIn('extra_rework_reason', task_kw)
        self.assertEqual(task_kw['allow_extra_rework'].args[0].value, 'boolean')
        self.assertEqual(task_kw['extra_rework_reason'].args[0].value, 'string')
        # Verify detached write defaults to 3600s (60 min) with 7200s max.
        self.assertIn("timeout_sec=prop('number', exclusiveMinimum=0, maximum=7200, default=3600)", self.server_source)

    def test_mode_a_schema_guidance(self):
        setup = _section(self.setup, 3)
        self.assertClauses(setup, 'require complete live schema proof', 'aliases and synchronous model calls',
                           'kind (enum ask or review) and cwd', 'server validates by field presence',
                           'wait_sec (0..120, default 0)', 'graceful (boolean, default false)',
                           'drain_sec (0..120, default 30)')
        docs = {'setup': setup, 'bridge': _body(self.bridge, 'Exposed Tools', 3)}
        docs.update({name: _body(self.readmes[name], heading) for name, heading in RELEASE_HEADINGS.items()})
        for name, doc in docs.items():
            rows = [line for line in doc.splitlines() if line.startswith('- `<engine>_')]
            self.assertEqual(len(rows), 3)
            requires = '必填' if name == 'README.zh-CN.md' else 'requires'
            self.assertClauses(rows[0], f'<engine>_read {requires} kind', 'ask', 'review', 'cwd', 'prompt',
                               'instructions', 'expected_digest', 'uncommitted', 'base', 'commit', 'since_snapshot')
            self.assertClauses(rows[1], f'<engine>_write {requires}', 'prompt', 'repo_path', 'base_ref', 'branch_name',
                               'worktree_root', 'keep_worktree', 'allowed_paths', 'resume_worktree', 'expected_digest',
                               'allow_extra_rework', 'extra_rework_reason')
            fields = set(re.findall(r'`(\w+)`', ' '.join(rows[:2])))
            self.assertTrue({'model', 'reasoning_effort', 'effort', 'title', 'timeout_sec'} <= fields)
            self.assertClauses(rows[2], '<engine>_status', '<engine>_cancel', 'job_id', 'wait_sec', 'graceful', 'drain_sec')
            if name in ('bridge', 'README.md'):
                self.assertClauses(doc, 'Reject mismatches in both directions', 'stop before dispatch',
                                   'No aliases, field stripping or silent fallback')

    def _assert_ordinary_schema(self, engine, action, tool):
        effort = 'reasoning_effort' if engine == 'codex' else 'effort'
        options = {'model', effort, 'title', 'timeout_sec'}
        required, optional = {
            'read': ({'kind', 'cwd'}, options | {'prompt', 'instructions', 'expected_digest', 'base',
                                                 'commit', 'uncommitted', 'since_snapshot'}),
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
            timeout = props['timeout_sec']
            self.assertNotIn('default', timeout)
            self.assertEqual((timeout['exclusiveMinimum'], timeout['maximum']), (0, 1800))
            self.assertClauses(timeout['description'], 'ask defaults to 300 seconds (max 900)',
                               'review to 1200 (max 1800)')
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
        check = f'''test "$(git -C {repo} rev-parse 'v1.13.0^{{commit}}')" = "$EXPECTED_SHA"'''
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
                            self.assertRegex(line, r'--no-checkout\b.*--branch v1\.13\.0\b')
                            self.assertTrue(line.endswith(repo))
                            self.assertLess(i, commands.index(check))
                        if ' fetch ' in line:
                            actions.append('fetch')
                            is_upgrade = True
                            self.assertIn(f'dirty="$(git -C {repo} status --short)"', commands[:i])
                            self.assertIn('test -z "$dirty"', commands[:i])
                            self.assertLess(commands.index(f'dirty="$(git -C {repo} status --short)"'),
                                            commands.index('test -z "$dirty"'))
                            self.assertTrue(line.endswith('origin tag v1.13.0'))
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
        with self.subTest(shell='bash'):
            if sys.platform == 'win32' and not Path('/bin/bash').is_file():
                self.skipTest('Native Windows lacks /bin/bash. All shell fences were checked statically.')
            self._verify_install_blocks_in_shells(install_blocks, copyable_shell_blocks,
                                                  shells=[('bash', ['/bin/bash', '-s'])])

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
                self.assertNotRegex(body, r'(?i)<v[^>\n]*>')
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
                    self.assertIn("throw 'Set GO_WORK_SHA to the verified v1.13.0 release commit SHA'", body)
                ordered = [
                    assignments[0],
                    r"if ($expectedSha -cnotmatch '\A[0-9a-f]{40}\z') { throw ",
                    r'$repo = "$env:LOCALAPPDATA\go-work"',
                ]
                if upgrade:
                    ordered += ['$dirty = git -C $repo status --short',
                                'if ($LASTEXITCODE -ne 0 -or $dirty) { throw ',
                                'git -C $repo fetch --tags --depth 1 origin tag v1.13.0']
                else:
                    ordered.append('git clone -c core.autocrlf=false --no-checkout --branch v1.13.0 --depth 1 '
                                   r'https://github.com/AiTaste/go-work.git "$env:LOCALAPPDATA\go-work"')
                ordered += [
                    'if ($LASTEXITCODE -ne 0) { throw ',
                    "$actualSha = git -C $repo rev-parse 'v1.13.0^{commit}'",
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

    def test_ci_workflow_covers_three_os_matrix(self):
        path = ROOT / '.github/workflows/ci.yml'
        self.assertTrue(path.is_file())
        workflow = path.read_text(encoding='utf-8')
        self.assertRegex(workflow, r'(?m)^permissions:\n  contents: read\n+jobs:')
        self.assertEqual(re.findall(r'^  (\w+):$', workflow.split('\njobs:\n')[1], re.M), ['scope', 'test'])
        scope, workflow = workflow.split('\n  test:\n')
        self.assertIn("if: github.event_name == 'push' && github.ref == 'refs/heads/main'", scope)
        self.assertIn('permissions:\n      contents: read\n      actions: read', scope)
        self.assertNotRegex(scope + workflow, r'(?m): write(?:-all)?\s*$')
        self.assertNotIn('actions: read', workflow)
        self.assertIn('persist-credentials: false', scope)
        self.assertIn("steps.classify.outcome == 'success' && steps.classify.outputs.docs_only == 'true'", scope)
        self.assertIn('python3 -I -B mcp/ai-bridge-mcp/ci_scope.py', scope)
        self.assertIn('needs: scope\n    if: ${{ !cancelled() }}', workflow)
        self.assertIn("needs.scope.result == 'success' && needs.scope.outputs.docs_only == 'true'", workflow)
        for step in ('Discover all suites with a clean environment', 'Check with synthetic heartbeat and pause paths'):
            self.assertIn(f"- name: {step}\n        if: env.DOCS_ONLY != 'true'", workflow)
        self.assertIn("Check Skill and release contracts\n        if: env.DOCS_ONLY == 'true'", workflow)
        self.assertIn('runs-on: ${{ matrix.os }}', workflow)
        self.assertIn('fail-fast: false', workflow)
        matrix = re.search(r'(?m)^      matrix:\n        os: \[([^\]]+)\]', workflow)
        self.assertIsNotNone(matrix)
        self.assertCountEqual(matrix[1].split(', '), ['ubuntu-latest', 'macos-15-intel', 'windows-latest'])
        self.assertIn('        python: ["3.11"]\n', workflow)
        self.assertEqual(workflow.count('- os: '), 2)
        for system in ('ubuntu-24.04', 'windows-latest'):
            self.assertIn(f'- os: {system}\n            python: "3.9"', workflow)
        self.assertIn('PYTHONDONTWRITEBYTECODE: "1"', workflow)
        self.assertIn('- name: Compile sources without writing bytecode', workflow)
        self.assertRegex(workflow, r'(?m)^ +compile\(')
        self.assertIn('unset AI_BRIDGE_PROGRESS_FILE AI_BRIDGE_PAUSE_FILE', workflow)
        for key in ('AI_BRIDGE_PROGRESS_FILE', 'AI_BRIDGE_PAUSE_FILE'):
            self.assertRegex(workflow, rf'(?m)^ +{key}: \S+')
        discovery = 'python -m unittest discover -s mcp/ai-bridge-mcp -p "test_*.py"'
        filters = '-k progress -k pause -k graceful -k environment -k _env_ -k test_wait.'
        self.assertEqual([line.strip() for line in workflow.splitlines() if discovery in line],
                         [discovery, f'run: {discovery} {filters}'])
        agents = self.markdown[ROOT / 'AGENTS.md']
        self.assertIn(f"python3 -m unittest discover -s mcp/ai-bridge-mcp -p 'test_*.py' {filters}", agents)
        self.assertIn('run: python -m unittest -v test_skill_consistency', workflow)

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
                self.assertNotRegex(body, r'<[a-zA-Z0-9_.-]+>',
                                    f'{doc_label} block must not contain angle-bracket redirection placeholders')
                if not any(re.match(r'\s*git\s+.*\b(?:clone|fetch)\b', ln) for ln in body.splitlines()):
                    copyable_shell_blocks.append((doc_label, body))
        self.assertGreaterEqual(len(copyable_shell_blocks), 20)
        return copyable_shell_blocks

    def test_all_shell_blocks_in_interactive_zsh(self):
        zsh = '/bin/zsh' if Path('/bin/zsh').exists() else shutil.which('zsh')
        if not zsh:
            if sys.platform == 'darwin':
                self.fail('Expected /bin/zsh on macOS for interactive zsh fence verification')
            self.skipTest('zsh is not installed on this platform')
        install_blocks = []
        for name, text in self.readmes.items():
            for lang, body in FENCE_RE.findall(text):
                if lang not in ('sh', 'bash', 'shell'):
                    continue
                raw_lines = [line.strip() for line in body.splitlines() if line.strip()]
                if any(re.match(r'git\s+.*\b(?:clone|fetch)\b', c) for c in raw_lines):
                    is_upgrade = any(' fetch ' in c for c in raw_lines)
                    install_blocks.append((name, body, is_upgrade))
        self.assertEqual(len(install_blocks), 6)
        copyable_shell_blocks = self._collect_all_copyable_shell_blocks()
        self._verify_install_blocks_in_shells(
            install_blocks, copyable_shell_blocks,
            shells=[('zsh-interactive-stdin', [zsh, '-f', '-i', '-s'])])

    def _verify_install_blocks_in_shells(self, install_blocks, copyable_shell_blocks=(), shells=None):
        """Exercise copyable shell blocks under bash and genuine interactive zsh stdin with inert stubs."""
        if shells is None:
            shells = [('bash', ['/bin/bash', '-s'])]
        good_sha = 'a' * 40
        stub_header = (
            'log="$STUB_LOG"\n'
            'git() {\n'
            '  printf "git %s\\n" "$*" >> "$log"\n'
            '  case "$*" in\n'
            '    *"status --short"*) [ "${STUB_STATUS_RC:-0}" -eq 0 ] || return "$STUB_STATUS_RC"; printf "%s" "${STUB_STATUS_OUT:-}"; return 0 ;;\n'
            '    *"rev-parse v1.13.0^{commit}"*) printf "%s\\n" "${STUB_REV_SHA:-}" ; return 0 ;;\n'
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

    def test_nine_numbered_user_security_invariants(self):
        gates = _body(self.skill, 'Gates and precedence')
        security = gates.split('**User-level security invariants**', 1)[-1]
        self.assertClauses(gates, 'User-level security invariants', 'repo files may tighten, NEVER relax')
        items = _numbered(security)
        self.assertEqual([n for n, _ in items], list(range(1, 10)))
        # Preserve the entire rule in each slot, including opt-in and authority qualifiers.
        expected = (
            'sandbox isolation & write-network off by default '
            '(AI_BRIDGE_CODEX_WRITE_NETWORK=1 opt-in only, noting outbound network)',
            'CLI binary/wrapper paths',
            'no autonomous external code downloads, package installs, or host MCP registration '
            '(user-executed only)',
            'user\'s host_integrator: "manual" or choice of host_integrator: "mcp-full"',
            'unapproved git push / remote / production actions', 'untrusted repository gate',
            'Auto Mode (session-instruction-only)', 'local/ VCS-ignored & untracked anti-leak checks',
            'human final milestone sign-off',
        )
        for (number, item), rule in zip(items, expected):
            with self.subTest(invariant=number):
                self.assertEqual(item.rstrip(';.'), rule)

    def test_integer_only_config_bounds_and_defaults(self):
        numeric = _body(self.setup, 'Numeric Bounds & Validation', 3)
        self.assertClauses(numeric, 'MUST be JSON integers', 'reject booleans', 'floats',
                           'Validate after merging project overrides', 'warning',
                           'never silently clamp', 'only max_landing_cycles also allows "auto"')
        for key, bounds, default in (
            ('worker_timeout_sec', '60..7200', '3600'),
            ('default_call_cap', '1..100', '15'),
            ('max_landing_cycles', '1..33', '"auto"'),
            ('max_premerge_retries', '0..10', '2'),
        ):
            with self.subTest(key=key):
                rows = [line for line in numeric.splitlines() if line.startswith('| `{}` |'.format(key))]
                self.assertEqual(len(rows), 1)
                cells = rows[0].split('|')
                self.assertIn('`{}`'.format(bounds), cells[2])
                self.assertIn('`{}`'.format(default), cells[3])

    def _assert_windows_cold_start(self, setup, handoff):
        profile = next((p for p in _section(setup, 1).split('\n\n') if 'host_profile' in p), '')
        cold = _body(_section(handoff, 1), 'Cold-Start Initializer', 3)
        for text in (profile, cold):
            self.assertClauses(text, 'host_profile', 'local/go-work.json', 'python_bin',
                               'cache_and_temp_root', 'readonly_dep_dirs', 'python_envs')
        self.assertClauses(profile, 'advisory only', 'NEVER relaxes user-level security invariants',
                           'never mutates minimal_env')
        self.assertClauses(cold, 'POSIX cold start stays unchanged. Only on Windows hosts load '
                           '[host-windows.md](./host-windows.md), populate host_profile',
                           'add compact Windows Host Notes under AGENTS.md → Worker Environment')

    def test_windows_cold_start_and_rejected_mutations(self):
        docs = dict(setup=self.setup, handoff=self.handoff)
        self._assert_windows_cold_start(**docs)
        self._assert_rejected_edits(self._assert_windows_cold_start, docs, [
            (doc, key, 'other_path') for doc in docs
            for key in ('cache_and_temp_root', 'readonly_dep_dirs', 'python_envs')
        ] + [
            ('setup', 'never mutates `minimal_env`', 'updates `minimal_env`'),
            ('setup', 'NEVER relaxes user-level security invariants', 'overrides security invariants'),
            ('handoff', 'Only on Windows hosts load', 'Always load'),
            ('handoff', 'Windows Host Notes', 'Machine paths'),
        ])

    def test_machine_local_host_profile_is_advisory(self):
        profile = next(p for p in self.setup.split('\n\n') if 'host_profile' in p)
        self.assertClauses(profile, 'VCS-ignored local/go-work.json', 'advisory only',
                           'NEVER relaxes user-level security invariants or grants credentials',
                           'git_version', 'canonical_test_cmd', 'offline_test_flags',
                           'non-secret env_var_names', 'tool_paths', 'including retries',
                           'python_bin', 'git_bin', 'sandbox_unavailable', 'playwright', 'swiftpm-cache')
        for doc in (_section(self.setup, 1), _section(self.host, 3)):
            self.assertClauses(doc, 'local/go-work.json', 'SwiftPM/Xcode', 'dotnet/WPF',
                               'tighten host_integrator one way only from "mcp-full" to "auto" or "subagent"',
                               'Never override the user’s "manual" or upgrade to "mcp-full"',
                               'security invariant #4')

    def _assert_mcp_full_loaded_tool_fallback(self, setup, host):
        self.assertClauses(_section(setup, 1), 'AI_BRIDGE_ALLOW_FULL_ACCESS=1',
                           '<engine>_land_full_access is actually loaded',
                           'candidate_approve for landing', 'Codex and Claude',
                           'Outside Auto Mode fall back to "auto" only with user confirmation')
        self.assertClauses(_section(host, 3), 'AI_BRIDGE_ALLOW_FULL_ACCESS=1',
                           'loaded <engine>_land_full_access tool',
                           'loaded candidate_approve for landing', 'Codex and Claude',
                           'Outside Auto Mode report unavailable service and fall back to native auto only with user confirmation')

    def test_mcp_full_loaded_tool_fallback_and_rejected_mutations(self):
        docs = dict(setup=self.setup, host=self.host)
        self._assert_mcp_full_loaded_tool_fallback(**docs)
        self._assert_rejected_edits(self._assert_mcp_full_loaded_tool_fallback, docs, [
            ('setup', ' **and** `<engine>_land_full_access` is actually loaded', ''),
            ('setup', ' (plus `candidate_approve` for landing; full access is exposed only for Codex and Claude)', ''),
            ('setup', 'Outside Auto Mode fall back to `"auto"`', 'otherwise fail'),
            ('host', ' and a loaded `<engine>_land_full_access` tool', ''),
            ('host', ' (plus loaded `candidate_approve` for landing; exposed only on Codex and Claude)', ''),
            ('host', 'Outside Auto Mode report unavailable service and fall back to native `auto`', 'otherwise proceed anyway'),
        ])

    def _assert_action_preflight(self, setup, host):
        self.assertClauses(_section(setup, 3), 'required_actions and authorized_actions arrays',
                           '[] for local-only', 'required_actions to be a subset of authorized_actions',
                           'both arrays list remote-read', 'credentialed', 'Verify permits no remote writes',
                           'Stop the affected operation if the schema is missing, incomplete or hidden')
        self.assertClauses(_section(host, 3), 'Authenticated remote reads need both remote-read and credentialed',
                           'Needs never grant permission', 'no OS enforcement',
                           'Never ask the Host to calculate or reconstruct a digest manually')

    def _assert_host_contract_selection(self, setup, host):
        self.assertClauses(_section(setup, 3), 'serverInfo.version >= 1.11.0',
                           'Reject both a new client with an older server and an older client with a new server',
                           'No compatibility fallback', 'Require explicit human confirmation and independently supported work',
                           'A required bridge capability gap remains blocked until verified',
                           'drain and reconcile all jobs and settle locks and leases',
                           'Never share state across versions with different state formats or reuse old approvals')
        self.assertClauses(_section(host, 3), 'fall back to native auto only with user confirmation')
        for section in (_section(setup, 3), _section(host, 3)):
            self.assertClauses(
                section, 'live tools/list before approval or dispatch',
                'Reject older versions, mixed interfaces', 'aliases',
                'Landing and verify — Require separate required_actions and authorized_actions arrays',
                'both arrays list remote-read in their item enums', 'Stop if required but unsupported',
                'Declare all needs in required_actions', '[] for local-only runs',
                'No fallback for hidden or malformed schemas, missing consent or required new capabilities',
                'Never strip fields or retry under a weaker contract',
            )
            self.assertNotRegex(_flow(section), r'(?i)legacy schema|baseline-compatible|only authorized_actions')

    def test_host_contract_selection_and_rejected_mutations(self):
        docs = dict(setup=self.setup, host=self.host)
        self._assert_host_contract_selection(**docs)
        mutations = [
            ('live `tools/list` before approval or dispatch', 'the version string'),
            ('Reject older versions, mixed interfaces', 'Accept older versions, mixed interfaces'),
            ('Require separate `required_actions` and `authorized_actions` arrays', 'Use only `authorized_actions`'),
            ('both arrays list `remote-read`', 'either array lists `remote-read`'),
            ('Stop if required but unsupported', 'Retry without preflight'),
            ('Declare all needs in `required_actions`', 'Declare only supported needs'),
            ('`[]` for local-only runs', 'any actions'),
            ('No fallback for hidden or malformed schemas', 'Allow fallback for hidden or malformed schemas'),
            ('Never strip fields or retry under a weaker contract', 'Strip unsupported fields and retry'),
        ]
        self._assert_rejected_edits(self._assert_host_contract_selection, docs, [
            (doc, old, new) for doc in docs for old, new in mutations
        ] + [
            ('setup', 'No compatibility fallback', 'Allow the complete legacy schema'),
            ('setup', 'Require explicit human confirmation and independently supported work', 'Switch automatically'),
            ('host', 'fall back to native `auto` only with user confirmation', 'switch to native automatically'),
            ('setup', 'an older client with a new server', 'an older client with an older server'),
            ('setup', 'Never share state across versions with different state formats or reuse old approvals', 'Reuse prior state and approvals'),
            ('setup', 'drain and reconcile all jobs and settle locks and leases', 'skip draining'),
        ])

    def test_action_preflight_and_grant_boundaries(self):
        docs = dict(setup=self.setup, host=self.host)
        self._assert_action_preflight(**docs)
        self._assert_rejected_edits(self._assert_action_preflight, docs, [
            ('setup', 'a subset of', 'a superset of'),
            ('setup', 'both arrays list', 'either array lists'),
            ('host', 'need both `remote-read` and `credentialed`', 'need `credentialed`'),
            ('host', 'Needs never grant permission', 'Needs grant permission'),
        ])
        for key in ('LAND_CONTRACT', 'VERIFY_CONTRACT'):
            self.assertClauses(self.server[key], 'required_actions', 'authorized_actions',
                               'missing_authorization', 'remote-read', 'credentialed', 'no OS enforcement')
        self.assertClauses(self.server['LAND_CONTRACT'], 'Do not recreate internal bridge digests')
        self.assertClauses(self.bridge, 'missing_authorization', 'missing_actions', 'job_started', 'wait_hint')

    def test_live_host_schema_and_wait_guidance(self):
        # Discover schemas only. Never invoke a Host or an engine for this probe.
        probe = subprocess.run(
            [sys.executable, '-c',
             'import json, sys; sys.path.insert(0, sys.argv[1]); import jobs, runner, server; '
             'hints = {e: jobs.wait_hint(e, "a" * 32) for e in runner.ENGINES}; '
             'print(json.dumps([server.tools_for("all"), hints]))', str(BRIDGE_DIR)],
            env=dict(_probe_env(), AI_BRIDGE_ALLOW_FULL_ACCESS='1'),
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, timeout=15, check=True)
        hosts = []
        actions = set(_constant_values(BRIDGE_DIR / 'jobs.py', ('LAND_ACTIONS',))['LAND_ACTIONS'])
        self.assertEqual(actions, {'push', 'remote-deploy', 'load-test', 'physical-device',
                                   'credentialed', 'remote-read'})
        tools, hints = json.loads(probe.stdout)
        expected = {'workspace_status', 'candidate_inspect', 'worktree_cleanup', 'candidate_approve',
                    'codex_land_full_access', 'claude_land_full_access'}
        expected.update(e + suffix for e in self.models for suffix in ('_read', '_write', '_status', '_cancel'))
        self.assertCountEqual([t['name'] for t in tools], expected)
        for tool in tools:
            name = tool['name']
            if name == 'candidate_approve':
                required = {'repo_path', 'worktree_path', 'expected_digest', 'note'}
                self.assertCountEqual(tool['inputSchema']['required'], required)
                self.assertEqual(set(tool['inputSchema']['properties']), required)
            if name.endswith(('_read', '_write', '_land_full_access')):
                engine = name.split('_')[0]
                self._assert_wait_guidance(engine, tool['description'])
            if name.endswith('_land_full_access'):
                hosts.append(name)
                schema = tool['inputSchema']
                self.assertCountEqual(schema['required'], ['repo_path', 'prompt'])
                self.assertCountEqual(schema['properties']['run_kind']['enum'], ['landing', 'verify'])
                self.assertEqual(schema['properties']['run_kind']['default'], 'landing')
                self.assertEqual(set(schema['properties']), {
                    'repo_path', 'prompt', 'model', 'reasoning_effort' if engine == 'codex' else 'effort',
                    'title', 'timeout_sec', 'run_kind', 'candidate_worktrees', 'expected_digests',
                    'required_actions', 'authorized_actions',
                })
                for key in ('required_actions', 'authorized_actions'):
                    self.assertNotIn(key, schema['required'])
                    field = schema['properties'][key]
                    self.assertEqual(field['type'], 'array')
                    self.assertCountEqual(field['items']['enum'], actions)
        self.assertCountEqual(hosts, ['codex_land_full_access', 'claude_land_full_access'])
        # A tool description can mention cancellation outside the returned receipt's hint.
        self.assertEqual(set(hints), set(self.models))
        for engine, hint in hints.items():
            self.assertIn('ai-bridge-wait --job-id ' + 'a' * 32, hint)
            self._assert_wait_guidance(engine, hint)

    def _assert_wait_guidance(self, engine, text):
        self.assertIn('ai-bridge-wait --job-id', text)
        self.assertRegex(text, rf'\b{engine}_cancel\b')
        self.assertNotRegex(text, r'_task_(?:status|cancel)\b')
        for wait in ('0', '90..120'):
            self.assertRegex(text, rf'\b{engine}_status\((?:job_id[^()]*,\s*)?wait_sec={re.escape(wait)}\)')

    def _assert_no_obsolete_ledgers(self, doc):
        self.assertNotRegex(_flow(doc), r'(?i)CURRENT-STATUS\.md|docs/TODO\.md|\bplugins?\s+[ABC]\b|'
                            r'插件\s*[ABC]\b|3 Core Ledgers|Optional Plugins|可选插件|'
                            r'local/[^\s，。；：、（）()\[\]\'"`]+regression-matrix\.md')

    def test_obsolete_ledgers_and_split_matrices_rejected(self):
        for path, doc in {**self.documents, **self.readmes, 'CHANGELOG.md': self.changelog}.items():
            with self.subTest(path=path):
                self._assert_no_obsolete_ledgers(doc)
        retired_docs = [f'docs/{name}.md' for name in ('CURRENT-STATUS', 'TODO')]
        retired_labels = [f'{prefix} {letter}' for prefix in ('Plugin', '插件') for letter in 'ABC']
        for addition in (*retired_docs, *retired_labels, '3 Core Ledgers',
                         'local/<topic>-regression-matrix.md', 'local/phase/regression-matrix.md',
                         'local/支付/regression-matrix.md', 'local/阶段-regression-matrix.md'):
            with self.subTest(addition=addition), self.assertRaises(AssertionError):
                self._assert_no_obsolete_ledgers(self.handoff + '\n' + addition)
        self._assert_no_obsolete_ledgers('保留 local/regression-matrix.md作为主表')

    def test_four_core_ledgers_and_optional_tier_r_hosts(self):
        overview = self.readmes['README.md']
        overview_zh = self.readmes['README.zh-CN.md']
        for doc in (self.skill.split('---')[1], _body(self.skill, 'Step 1'), _body(self.skill, 'Step 5'),
                    self.handoff, _body(overview, 'Built-In Engineering Guardrails'),
                    self.bridge, self.documents['references/retro.md']):
            self.assertClauses(doc, '4 Core Ledgers + Optional Tier-R Hosts')
        self.assertClauses(_body(overview_zh, '核心工程护栏'), '4 项核心记录 + 可选 Tier-R Hosts')
        bridge_without_migration_note = re.sub(
            r'\*\*Upgrade prerequisite.*?(?=\n\n|\Z)',
            lambda m: m[0].replace('(formerly Table 4)', ''),
            self.bridge, flags=re.S,
        )
        for doc in (*self.documents.values(), overview, overview_zh, self.changelog, bridge_without_migration_note):
            self.assertNotRegex(doc, r'(?i)\b(?:five|5)-table|\btables? [1-5]\b|五表')
        self.assertClauses(_body(self.changelog, 'v1.10.0'),
                           'Schema-First', 'required_actions', 'remote-read', 'wait_hint',
                           'AI_BRIDGE_NICE', 'AI_BRIDGE_BUILD_JOBS', 'L2', 'native_idle')
        self.assertClauses(_body(self.changelog, 'v1.9.1'), 'SKILL.md')
        self.assertClauses(_body(self.changelog, 'v1.9.0'),
                           '2–3', '3–4', 'Auto-Gear', 'perf:', 'NTFS', '.cmd', 'COMSPEC',
                           'run_kind=verify', 'PYTHONDONTWRITEBYTECODE=1')
        self.assertClauses(_body(self.changelog, 'v1.7.1'),
                           '20–30m', '3600s', '7200s', 'resume_count', 'rework_cap_warning',
                           'allow_extra_rework=true', 'extra_rework_reason', 'Review 2-Strike')
        core = _section(self.handoff, 1)
        self.assertClauses(core, 'AGENTS.md', 'Worker Environment', 'local/master-handoff-YYYYMMDD.md',
                           'local/handoff-<topic>-YYYYMMDD.md', 'local/<phase>-criteria.json',
                           'Regression Matrix', 'local/regression-matrix.md', 'Tier-R Hosts',
                           'local/<phase>-hosts.md', 'local/<phase>.md',
                           'docs/REGRESSION-MATRIX.md')
        for doc in (overview, overview_zh):
            self.assertClauses(doc, 'AGENTS.md', 'local/<phase>-criteria.json',
                               'docs/REGRESSION-MATRIX.md', 'local/regression-matrix.md', 'Tier-R Hosts')
        self.assertClauses(core, 'fixed and VCS-tracked', 'canonical build/test commands', 'safety redlines',
                           'Cross-session handoff is VCS-ignored', 'Checkpoint each dispatch with job_id, branch',
                           'summary, review verdicts', 'candidate_digest', 'content_digest', 'round_metrics',
                           'rounds_since_retro', 'last_retro_summary', 'last_regress_ref', 'rounds_since_regress',
                           'active matrix path', 'next priorities', 'VCS-ignored and required for multi-round milestones',
                           'immutable acceptance criteria', 'passing → pending | blocked', 'human final sign-off')
        criteria, = [json.loads(b) for lang, b in FENCE_RE.findall(core) if lang == 'json']
        self.assertEqual(set(criteria['items'][0]['evidence']), {'ref', 'env', 'command', 'result', 'verified_at'})
        self.assertClauses(core, 'Enable only for Tier-R remote, multi-host, load or physical-device projects',
                           'Reuse legacy local/<phase>.md in place', 'non-secret connection commands',
                           'local/<topic>-<phase>-hosts.md', 'node redlines', 'user-approved test-host allowlist',
                           'bounded Leader probes', 'Auto Mode reversible resets', 'never self-granted',
                           'Never infer authorization from connection commands',
                           'never authorize mcp-full authorized_actions')
        self.assertClauses(_section(self.host, 2), 'Maintain the repo-wide Regression Matrix only for qualifying changes',
                           'Keep the Regression Matrix unchanged in either placement')

    def _assert_rejected_edits(self, check, documents, edits):
        """Exercise one change at a time and fail on stale mutation anchors."""
        for name, old, new in edits:
            with self.subTest(document=name, replaced=old):
                original = documents[name]
                self.assertEqual(original.count(old), 1)
                changed = dict(documents)
                changed[name] = original.replace(old, new, 1)
                with self.assertRaises(AssertionError):
                    check(**changed)

    def _check_auto_rules(self, section, *rules):
        """Pin each rule to its operative section and reject a weaker version in isolation."""
        def check(document):
            self.assertClauses(document, *(clause for clause, _, _ in rules))

        check(section)
        self._assert_rejected_edits(check, {'document': section}, [
            ('document', old, new) for _, old, new in rules
        ])

    def test_auto_session_and_authority(self):
        for name, doc in self.documents.items():
            with self.subTest(document=name):
                self.assertNotRegex(doc, r'(?i)\b(?:AFK|unattended)\b')
        gates = _body(self.skill, 'Gates and precedence')
        self._check_auto_rules(
            gates,
            ('Only explicit user instruction this session enables it '
             '(/go-work auto, /go-work regress auto, /go-work retro auto or equivalent)',
             'Only explicit user instruction this session', 'A saved preference'),
            ('It expires with the session. Never persist activation', 'Never persist', 'Persist'),
            ('7. Auto Mode (session-instruction-only);', 'session-instruction-only', 'repo-configurable'),
            ('Without an actionable goal or unfinished handoff, stop safely',
             'stop safely', 'invent a goal'),
            ('No autonomous Host execution in untrusted repos', 'No autonomous', 'Permit autonomous'),
            ('Defer external, irreversible and privileged actions', 'Defer external', 'Run external'),
            ('no autonomous external code downloads, package installs, or host MCP registration',
             'no autonomous external code downloads', 'allow autonomous downloads'),
            ('human final milestone sign-off', 'human final', 'automatic final'))
        config = _section(self.setup, 1)
        self._check_auto_rules(
            config,
            ('No Auto Mode config key', 'No Auto Mode config key', 'Optional Auto Mode key'),
            ('Never save activation in ~/.config/go-work/config.json or repo files',
             'Never save activation', 'Save activation'),
            ('No "auto" setting, history or handoff can activate it', 'No `"auto"` setting', 'Any setting'),
            ('"manual": even in Auto Mode run Workers and reviews to GO, then emit Block 2 for manual landing. '
             'Never switch Hosts', 'Never switch Hosts', 'Switch Hosts when busy'),
            ('Auto Mode never autonomously runs native tests/builds, Step 4.5 or mcp-full there',
             'never autonomously runs', 'may run'))
        self._check_auto_rules(
            _section(self.host, 1),
            ('Hand off git push, remote-deploy, physical-device, credentialed remote operations, '
             'external load, publication (including SVN commits), irreversible and privileged actions',
             'Hand off `git push`', 'Run `git push`'),
            ('No external mcp-full actions', 'No external', 'Permit external'),
            ('Only separately approved reversible Tier-R test-host resets', 'Only separately approved', 'Any'))
        self._check_auto_rules(
            _section(self.handoff, 1),
            ('Auto Mode reversible resets on listed hosts. They never authorize mcp-full authorized_actions',
             'They never authorize', 'They authorize'))

    def test_auto_budget_and_premise_check(self):
        self._check_auto_rules(
            _section(self.setup, 1),
            ('Skip the startup selector. After Step 2 analysis and slicing estimate one cumulative '
             'call_cap in 1..100 from complexity', 'in `1..100` from complexity', 'per wave from defaults'),
            ('Honor an explicit cap this turn instead', 'Honor an explicit cap', 'Ignore an explicit cap'),
            ('"auto" derives max(1, call_cap // 3)', 'derives `max(1, call_cap // 3)`', 'uses 5'),
            ('from the chosen cumulative cap, including in Auto Mode', 'from the chosen cumulative cap',
             'from the saved default'),
            ('At call_cap or max_landing_cycles in Auto Mode stop new dispatches and settle outstanding jobs',
             'or `max_landing_cycles` in Auto Mode', 'and both limits'),
            ('Give Block 1 + Block 3 only with an active handoff ledger and work to continue',
             'only with an active handoff ledger and work to continue', 'unconditionally'),
            ('Give Block 1 only for clean completion or a ledger-free one-off read-only audit',
             'Give Block 1 only', 'Give Block 1 + Block 3'),
            ('Never self-top-up or reset on pivot or fallback', 'Never self-top-up', 'Allow self-top-up'))
        self._check_auto_rules(
            _body(self.skill, 'Step 2'),
            ('Auto Mode resolves requirements, product/API and Design Brief choices without pausing. '
             'Log the best reversible repo-idiomatic option', 'without pausing', 'after user confirmation'),
            ('Auto Mode drops workarounds and switches to the best viable route within budget. Never weaken gates',
             'Never weaken gates', 'Skip hard gates'),
            ('Auto Mode skips selection. After slicing estimate call_cap (1..100) by complexity or honor this turn’s cap',
             'skips selection', 'uses a selector'),
            ('Auto Mode at either limit — stop dispatches, settle jobs, never self-top-up. See Step 5',
             'never self-top-up', 'double the budget'))
        self._check_auto_rules(
            _section(self.handoff, 1),
            ('After two consecutive identical peripheral blockers or rollbacks check physical limits '
             'and drop the workaround for the best viable route or topology within call_cap',
             'check physical limits', 'retry'),
            ('Keep security, tests and acceptance gates intact', 'tests and acceptance gates', 'optional tests'),
            ('Stop and hand off if no viable route remains, the bounded pivot fails or progress requires '
             'a weaker gate or human-only action', 'the bounded pivot fails', 'a user intervenes'))
        self._check_auto_rules(
            _section(self.vcs, 2),
            ('Auto Mode — Never auto-pass allow_extra_rework=true to bypass the third-rework cap',
             'Never auto-pass', 'Automatically pass'),
            ('On Review 2-Strike, exhausted premerge retries, failed bounded pivot or human-only dependency, '
             'preserve work and hand off', 'preserve work and hand off', 'retry'))
        self._check_auto_rules(
            _section(self.host, 5),
            ('At max_premerge_retries stop that batch and hand off without resetting retries',
             'without resetting retries', 'and reset retries'),
            ('switch once to the best viable alternative topology within call_cap',
             'switch once', 'switch repeatedly'),
            ('Never retry rolled_back or remote_failed', 'Never retry', 'Retry'))

    def test_auto_outage_vs_contract_failure(self):
        self._check_auto_rules(
            _section(self.setup, 3),
            ('A live version/schema mismatch, missing required capability or hidden, incomplete or malformed '
             'schema stops work without fallback or field stripping', 'without fallback', 'with fallback'),
            ('An unavailable configured Worker bridge or unavailable optional full-access service '
             'with no contract failure follows §4 in Auto Mode. If uncertain, stop',
             'with no contract failure', 'even on mismatch'))
        self._check_auto_rules(
            _section(self.setup, 4),
            ('quota exhausted, sustained rate limit, auth expired, model unavailable, MCP disconnected/crashed',
             'auth expired', 'contract gaps'),
            ('Auto Mode — For outages and unavailable services only, use session-only fallback '
             'without editing config.json. Never bypass §3', 'session-only fallback without editing', 'fallback by editing'),
            ('Give a one-line non-blocking pivot notice naming the failure and switch',
             'one-line non-blocking pivot notice', 'selector'),
            ('Preserve trust, OS sandbox isolation, ownership, scope, authorization and review',
             'OS sandbox isolation, ', ''),
            ('Model unavailable → try cli-default (except OpenCode) or an available peer-tier engine',
             'except OpenCode', 'including OpenCode'),
            ('Worker bridge unavailable or down → use Mode B isolated worktrees for independently supported local work',
             'Mode B isolated worktrees', 'direct edits'),
            ('Never override "manual". Keep existing bridge candidates under bridge checks',
             'Keep existing bridge candidates under bridge checks', 'Import pending work'),
            ('Independent review outage → switch to another available fresh independent reviewer',
             'another available fresh independent reviewer', 'a Worker'),
            ('If no independent channel exists for high-risk work, stop, preserve completed candidates '
             'and hand off safely. Never substitute Leader self-review or Host verify for required independent review',
             'Never substitute Leader self-review', 'Use Leader self-review'),
            ('including candidate_digest, allowed_paths and applicable resume_scope_ok. '
             'Never transfer unchecked candidates to native landing', 'and applicable `resume_scope_ok`', ''))
        self._check_auto_rules(
            _section(self.host, 3),
            ('Respect host_integrator: "manual" through GO and emit Block 2 for manual landing',
             'through GO and emit Block 2', 'unless blocked'),
            ('Require required_actions: [] and authorized_actions: [] for local-only mcp-full. Hand off external needs',
             'authorized_actions: []', 'authorized_actions: [push]'),
            ('Stop and report live version/schema or required capability gaps', 'Stop and report live', 'Ignore live'),
            ('Only for unavailable mcp-full service and independently supported local-only landing, '
             'switch to native auto for this session without config edits',
             'independently supported local-only landing', 'all remote work'),
            ('Require settled jobs, ownership, isolation, scope, digest, review, trust and authorization checks',
             'digest, review, trust', 'trust'))

    def test_auto_gear_session_guards(self):
        self._check_auto_rules(
            self._small_task_policy(self.setup),
            ('Auto Mode uses the guarded choice of "auto" without prompting, respecting "full" '
             'and explicit pipeline requests', 'respecting `"full"`', 'ignoring `"full"`'),
            ('Manual Host selection in Auto Mode requires the full pipeline through GO.',
             'requires the full pipeline through GO', 'permits direct edits'),
            ('Require every guard on both passes. Missing proof sends work to Step 1',
             'both passes', 'the first pass'),
            ('Require a trusted repo, local write permissions and target-checkout ownership',
             'a trusted repo', 'any repo'),
            ('Require zero unmerged/pending candidates, zero running/unsettled Workers, reviews '
             'or Host (landing/verify) jobs and no Host mutex pre-lock', 'and no Host mutex', 'even with a Host mutex'),
            ('In Mode B Auto Mode requires host-provided exclusive workspace allocation (N2) before status checks',
             'requires host-provided', 'assumes'),
            ('Neither /go-work auto nor user confirmation substitutes for allocation. '
             'Without it use the full isolated pipeline', 'Without it use the full isolated pipeline', 'Proceed anyway'))
        n2 = _section(self.vcs, 3).split('**N2 Exclusive use**')[1].split('#### N3')[0]
        self._check_auto_rules(
            n2,
            ('Auto Mode requires host-provided exclusive workspace allocation before the pre-lock check',
             'Auto Mode requires host-provided', 'Auto Mode assumes'),
            ('/go-work auto never implies exclusive use. Even explicit user confirmation alone is insufficient',
             'never implies', 'implies'),
            ('Without allocation fail closed to Step 1 and the full isolated pipeline',
             'fail closed to Step 1', 'skip Step 1'))

    def test_auto_cold_start_and_ledger_placement(self):
        self._check_auto_rules(
            _section(self.setup, 2).split('Outside Auto Mode')[0],
            ('Auto Mode — When ~/.config/go-work/config.json is absent, skip Q1/Q2 and the SVN prompt. '
             'Skip bridge discovery for SVN',
             'skip Q1/Q2', 'ask Q1/Q2'),
            ('A live version/schema mismatch stops setup per §3 without fallback or config writes',
             'without fallback or config writes', 'after saving Mode B'),
            ('If an installed or registered bridge disconnects or suffers a transient outage during cold-start '
             'discovery, follow §4 for session-only Mode B without writing ~/.config/go-work/config.json',
             'session-only Mode B without writing', 'permanent Mode B by writing'),
            ('Never persist "native" / "none" on outage', 'Never persist', 'Persist'),
            ('Give the one-line non-blocking pivot notice and log it in Autonomous Decisions',
             'and log it in Autonomous Decisions', 'without logging it'),
            ('Save defaults only for these cases. For Git with a loaded bridge verified per §3 '
             'choose Mode A ("mcp" with that bridge)', 'verified per §3', 'by name'),
            ('For Git with no bridge installed or registered, or for SVN, choose Mode B ("native", "none")',
             'no bridge installed or registered', 'no responsive bridge'),
            ('Use §1 flagship model presets for the detected tools, svn_isolation: "auto" and standard defaults',
             'flagship model presets', 'guess models'),
            ('Save ~/.config/go-work/config.json without an Auto Mode key and record the choices in Autonomous Decisions',
             'without an Auto Mode key', 'and enable Auto Mode permanently'))
        config, = [json.loads(body) for lang, body in FENCE_RE.findall(_section(self.setup, 1)) if lang == 'json']
        for key in config:
            self.assertNotRegex(key, r'(?i)auto|unattended|afk')
        self._check_auto_rules(
            _body(self.handoff, 'Regression Matrix placement', 3),
            ('In Auto Mode for trusted, owned multi-round repos, create missing tracked AGENTS.md and, '
             'if neither matrix exists, tracked docs/REGRESSION-MATRIX.md without prompting',
             'trusted, owned multi-round repos', 'all repos'),
            ('Route both through normal review and landing. Apply the dual-lock initialization below '
             'to concurrent creation and recheck both placements at landing', 'dual-lock', 'single-lock'),
            ('Log created ledgers in Autonomous Decisions', 'Log created ledgers', 'Do not log'),
            ('Never create tracked ledgers in untrusted repos, external PRs, one-off audits, '
             'the Auto-Gear fast lane or during verify', 'or during `verify`', 'except during verify'))

    def test_auto_subcommands_and_documentation(self):
        self._check_auto_rules(
            _body(self.skill, 'Gates and precedence'),
            ('Never auto-start retro at closeout', 'Never auto-start', 'Always start'))
        self._check_auto_rules(
            _section(self.regress, 3),
            ('/go-work regress auto opts into L3. Run all safe local auto: suites without asking '
             'after checking actual commands against trust and authorization gates',
             'safe local', 'listed'),
            ('Skip live:, visual:, compat: and live/load perf: checks lacking explicit user authorization',
             'Skip `live:`', 'Run `live:`'),
            ('Mark incomplete coverage partial and report skips, reasons and findings in Block 1',
             'Mark incomplete coverage `partial`', 'Mark coverage complete'))
        self._check_auto_rules(
            _section(self.retro, 4),
            ('In /go-work retro auto diagnose from primary evidence and automatically select and apply all '
             'recommended safe in-repo deterministic checks, ledger and rule improvements without prompting',
             'automatically select and apply all', 'suggest'),
            ('Require anti-leak checks, locks, review and eligible fast landing', 'locks, review', 'locks'),
            ('Never bundle unreviewed business edits or perform external actions',
             'Never bundle', 'Bundle'),
            ('Report applied changes and deferred items in Block 1', 'Report applied changes', 'Hide changes'),
            ('Reset rounds_since_retro only after verified apply, never on partial or blocked application',
             'only after verified apply', 'after diagnosis'))
        for name in RELEASE_HEADINGS:
            with self.subTest(document=name):
                intro = self.readmes[name].split('## Quick Start')[0].split('## 快速上手')[0]
                self.assertClauses(intro, '/go-work auto', '/go-work regress auto', '/go-work retro auto',
                                   'Auto Mode', 'call_cap')

    def test_auto_notifications_decisions_and_sign_off(self):
        self._check_auto_rules(
            _body(self.skill, 'Cumulative budget', 3),
            ('Give a non-blocking 3–5 line kickoff (goal/plan, call_cap, max_landing_cycles, initial decisions). '
             'Start Step 3 immediately', 'Start Step 3 immediately', 'Wait for confirmation'))
        self._check_auto_rules(
            _section(self.handoff, 1),
            ('With an empty command and no actionable unfinished handoff, stop and report the missing goal',
             'stop and report the missing goal', 'start a speculative task'),
            ('If all criteria are passing or waived and the user introduces a new goal or ad-hoc task '
             'in the same chat before sign-off, offer one line outside Auto Mode. In Auto Mode automatically '
             'choose Option (2), keep the old milestone open and start a separate topic for the new work',
             'choose Option (2)', 'choose Option (1)'))
        self._check_auto_rules(
            _section(self.handoff, 2).split('### Block 1')[0],
            ('Autonomous Decisions — In Auto Mode keep the full structured log in the active local/ handoff',
             'active `local/` handoff', 'tracked files'),
            ('For each decision record decision point, chosen option, rejected alternative, rationale and reversibility',
             'rejected alternative, ', ''),
            ('In Auto Mode after Step 2 give a non-blocking 3–5 line kickoff with goal/plan, chosen call_cap '
             'and max_landing_cycles, and key initial decisions. Start Step 3 immediately',
             'after Step 2', 'before planning'),
            ('Give one non-blocking line per major pivot including 2-Strike route changes and runtime outage fallbacks',
             'one non-blocking line', 'a blocking selector'))
        self._check_auto_rules(
            _body(self.handoff, 'Block 1', 3),
            ('In Auto Mode add a concise Autonomous Decisions summary '
             '(typically ≤6 bullets, grouped by theme when needed)', '≤6 bullets', '20 bullets'),
            ('Explain key choices, reasons and remaining human-only actions such as git push, '
             'external operations and milestone sign-off', 'reasons and remaining human-only actions', 'status'),
            ('No 40-character commit SHAs, job_id values, candidate_digest strings, raw metrics, '
             'per-track receipts or wide four-column per-track tables', 'No 40-character', 'Include 40-character'),
            ('After local landing and real verification mark evidenced criteria passing and present the '
             'Milestone Sign-Off Proposal here when all qualify. Never auto-sign off or archive',
             'Never auto-sign off', 'Auto-sign off'))

    def test_auto_budget_closeout(self):
        self._check_auto_rules(
            _body(self.handoff, 'Block 3', 3),
            ('At either Auto Mode budget limit (call_cap or max_landing_cycles), stop new dispatches '
             'and settle outstanding jobs. Never self-top-up', 'settle outstanding jobs', 'leave jobs running'),
            ('Apply the omissions below to all commands. Give Block 1 + Block 3 only with an active handoff '
             'ledger when incomplete work, unmerged tracks or an unfinished Active Milestone remains',
             'only with an active handoff ledger', 'even without a ledger'),
            ('Never carry Auto Mode activation into the next session', 'Never carry', 'Carry'),
            ('No handoff ledger is active. For a ledger-free one-off read-only audit give Block 1 only',
             'audit give Block 1 only', 'audit give Block 1 + Block 3'),
            ('Work completed cleanly on the final call with nothing left to continue. Give Block 1 only',
             'continue. Give Block 1 only', 'continue. Give Block 1 + Block 3'))
        for name, section in (('host', _section(self.host, 5)), ('regress', _section(self.regress, 3)),
                              ('retro', _section(self.retro, 4))):
            with self.subTest(document=name):
                self._check_auto_rules(
                    section,
                    ('Apply Step 5 omission rules even at budget limits', 'even at budget limits', 'except at limits'))
        for doc in self.documents.values():
            self.assertNotRegex(_flow(doc).casefold(), r'except at auto mode limits|budget stops override|'
                                r'takes precedence over normal omission rules|budget stop with no outstanding work')

    def test_auto_mid_session_switch(self):
        self._check_auto_rules(
            _section(self.setup, 1),
            ('Mid-session Auto Mode switch — Invoking /go-work auto (or explicitly requesting Auto Mode) '
             'partway through an active interactive /go-work session enables Auto Mode for all remaining decisions '
             'in this session only, without writing ~/.config/go-work/config.json or repo files',
             'without writing `~/.config/go-work/config.json` or repo files',
             'after saving activation to `~/.config/go-work/config.json`'),
            ('Preserve the active goal, handoff ledger, in-flight worktrees, jobs and tracks, spent calls_used '
             'and landing cycles, and any already-confirmed cumulative call_cap and max_landing_cycles',
             'already-confirmed cumulative `call_cap`', 'saved default `call_cap`'),
            ('Never reset spent counts or discard or restart in-flight work',
             'Never reset spent counts or discard or restart in-flight work',
             'Reset spent counts and restart in-flight work'),
            ('Estimate call_cap after Step 2 only if no cap was set yet',
             'only if no cap was set yet', 'even when a cap was already set'),
            ('If the switch turn gives an explicit cap, validate 1..100 (stop on invalid limits) and adopt it '
             'as the cumulative cap without resetting spent counts, re-deriving automatic max_landing_cycles '
             'when set to "auto"',
             'without resetting spent counts', 'and reset spent counts'),
            ('re-deriving automatic max_landing_cycles when set to "auto"',
             're-deriving automatic `max_landing_cycles` when set to `"auto"`',
             'keeping stale `max_landing_cycles`'),
            ('If spent calls or landing cycles already meet or exceed the active limit, stop new dispatches '
             'and settle outstanding jobs per Step 5',
             'already meet or exceed the active limit, stop new dispatches',
             'already meet or exceed the active limit, raise the limit and continue'),
            ('Resolve any pending non-gated reversible prompt autonomously; never treat mid-session switching '
             'as approval for untrusted Host execution, exclusive workspace allocation (N2), '
             'external/privileged actions, manual-Host bypass or milestone sign-off',
             'never treat mid-session switching as approval',
             'treat mid-session switching as approval'),
            ('When switching past Step 2, emit a one-line non-blocking switch notice (mode, limits, spend '
             'and inherited tracks) instead of repeating the Step 2 kickoff, and log the switch in '
             'Autonomous Decisions',
             'instead of repeating the Step 2 kickoff', 'and repeat the Step 2 kickoff'))
        self._check_auto_rules(
            _section(self.handoff, 2).split('### Block 1')[0],
            ('On a mid-session switch into Auto Mode past Step 2, omit a repeat Step 2 kickoff and emit a '
             'single non-blocking switch notice naming the active mode, inherited or updated call_cap and '
             'max_landing_cycles, spent budget and in-flight tracks',
             'omit a repeat Step 2 kickoff', 'repeat the Step 2 kickoff'),
            ('Preserve the existing handoff ledger and log the mid-session switch in Autonomous Decisions',
             'Preserve the existing handoff ledger', 'Replace the handoff ledger'))
        self.assertClauses(
            self.readmes['README.md'].split('## Quick Start')[0],
            'Invoking it mid-session switches seamlessly for the rest of the session while preserving '
            'the existing budget, spend and in-flight worktrees')
        self.assertClauses(
            self.readmes['README.zh-CN.md'].split('## 快速上手')[0],
            '中途输入可无缝切入自动模式，继承既有预算、已耗次数与在途 worktree 而不重启任务')

    def _assert_matrix_lifecycle(self, handoff, regress, vcs):
        self.assertIn('## 1. 4 Core Ledgers + Optional Tier-R Hosts', handoff)
        ledgers = _body(handoff, 'Core ledgers', 3)
        self.assertEqual([n for n, _ in _numbered(ledgers)], [1, 2, 3, 4])
        self.assertClauses(ledgers, '4. Regression Matrix is active by default for multi-round repos',
                           'One-off read-only audits and the Direct-Edit Fast Lane create zero ledgers')
        placement = _body(handoff, 'Regression Matrix placement', 3)
        self.assertClauses(placement, 'Keep exactly one active file per repo',
                           'Never use both placements or split by topic, phase or session',
                           'Record the active matrix path in the handoff',
                           'Reuse docs/REGRESSION-MATRIX.md in place if present. Never create a local copy',
                           'only the tracked file is active. Leave the local file untouched',
                           'Otherwise reuse local/regression-matrix.md in place if present',
                           'Before any local write, pass the cold-start anti-leak gate',
                           'Outside Auto Mode, if neither exists, recommend tracked docs/REGRESSION-MATRIX.md for owned long-lived repos '
                           'and ask for confirmation before creating it',
                           'Default to VCS-ignored local/regression-matrix.md for external PRs',
                           'or while confirmation is absent')
        self.assertClauses(_section(handoff, 2), 'Increment rounds_since_regress once per normal multi-round closeout',
                           'already has a tracked status or backlog doc, sync only affected rows on material Landing changes',
                           "only your topic's rows in multi-topic repos", 'never scaffold by default',
                           'never edit any tracked doc during verify')
        self.assertClauses(_section(regress, 1), 'Never copy ordinary unit tests',
                           'For pure algorithm libraries or small CLIs without cross-client, device, visual or '
                           'historical P0–P1 risks, keep Layer 1 only. Never fabricate Layer 2')
        for rules in (placement, _section(regress, 2)):
            self.assertClauses(rules, 'For routine edits by concurrent sessions, lock the active path '
                               'with <canonical-file-slug>.lock',
                               '[vcs-and-mode-b.md](./vcs-and-mode-b.md) §3',
                               'Re-read under lock, update only relevant rows and preserve other rows byte-for-byte')
        locks = _body(_section(vcs, 3), 'Lock scope', 3)
        self.assertClauses(locks, 'For routine concurrent edits to the repo-wide Regression Matrix, '
                           'lock the active placement '
                           '(docs/REGRESSION-MATRIX.md or local/regression-matrix.md) with <canonical-file-slug>.lock')
        for rules in (placement, locks):
            self.assertClauses(rules, 'For concurrent initialization when neither placement is known to exist, '
                               'acquire <canonical-file-slug>.lock for both paths in order, '
                               'first docs/REGRESSION-MATRIX.md, then local/regression-matrix.md. '
                               'Recheck both paths under both locks before creating either file. '
                               'Reuse any existing matrix and never create a second file. '
                               'If both paths are still absent, create only the chosen matrix while holding both locks. '
                               'Release in reverse order.')
        self.assertClauses(_section(regress, 2), 'For concurrent initialization, follow '
                           '[vcs-and-mode-b.md](./vcs-and-mode-b.md) §3. Lock both paths (docs first, then local), '
                           'recheck both under lock before creation, reuse any existing matrix and release in reverse order')
        self.assertClauses(_section(regress, 3), 'Keep the matrix unchanged during verify, even when local',
                           'Log results and queue evidence-backed Last verified ref updates in the handoff '
                           'for a separate authorized Landing or maintenance step',
                           'After a full run, even with failures, set last_regress_ref to the tested ref '
                           'and reset rounds_since_regress = 0',
                           'Never reset rounds_since_regress or last_regress_ref on a partial run')

    def test_matrix_lifecycle_and_rejected_mutations(self):
        docs = dict(handoff=self.handoff, regress=self.regress, vcs=self.vcs)
        self._assert_matrix_lifecycle(**docs)
        for name in ('handoff', 'vcs'):
            self._assert_rejected_edits(self._assert_matrix_lifecycle, docs, [
                (name, 'first `docs/REGRESSION-MATRIX.md`, then `local/regression-matrix.md`',
                 'first `local/regression-matrix.md`, then `docs/REGRESSION-MATRIX.md`'),
                (name, 'Recheck both paths under both locks before creating either file.', ''),
                (name, 'under both locks before creating', 'after releasing both locks before creating'),
                (name, 'Release in reverse order.', 'Release in acquisition order.'),
            ])
        self._assert_rejected_edits(self._assert_matrix_lifecycle, docs, [
            ('handoff', '4 Core Ledgers', '3 Core Ledgers'),
            ('handoff', 'active by default', 'opt-in'),
            ('handoff', 'Direct-Edit Fast Lane create zero ledgers', 'Direct-Edit Fast Lane create ledgers'),
            ('handoff', 'exactly one active file per repo', 'one active file per topic'),
            ('handoff', 'Never use both placements', 'Use both placements'),
            ('handoff', 'Never create a local copy', 'Create a local copy'),
            ('handoff', 'Otherwise reuse `local/regression-matrix.md`', 'Otherwise migrate'),
            ('handoff', 'ask for confirmation before creating it', 'create it silently'),
            ('handoff', 'or while confirmation is absent', ''),
            ('handoff', 'pass the cold-start anti-leak gate', 'skip the anti-leak gate'),
            ('handoff', 'once per normal multi-round closeout', 'once per wave'),
            ('handoff', 'never scaffold by default', 'scaffold by default'),
            ('regress', 'keep Layer 1 only', 'require Layer 2'),
            ('regress', '<canonical-file-slug>.lock', 'phase.lock'),
            ('regress', 'Re-read under lock', 'Read before locking'),
            ('vcs', 'lock the active placement', 'lock only tracked files'),
            ('regress', 'unchanged during verify, even when local', 'unchanged only when tracked'),
            ('regress', 'After a full run, even with failures,', 'After a passing full run,'),
            ('regress', 'separate authorized Landing', 'verify'),
            ('regress', 'Never reset', 'Reset'),
        ])

    def _assert_tier_r_authority(self, host, remote):
        self.assertClauses(remote.split('## 1.')[0], 'Tier-R Hosts', 'VCS-ignored local/<phase>-hosts.md',
                           'local/<topic>-<phase>-hosts.md', 'reuse legacy local/<phase>.md in place',
                           'Check node redlines and the user-approved test-host allowlist',
                           'Permissions are never self-granted', 'Never infer authorization from non-secret connection commands',
                           'Saved allowances apply only to native operations, bounded Leader probes and Auto Mode reversible resets',
                           'Never use saved allowances for mcp-full authorized_actions',
                           'Require explicit user authorization this turn for each such action',
                           'Only on explicitly approved test hosts may Auto Mode reset the clipboard, temp files or session test processes',
                           'Allow only reversible resets. Log prior state, restore it and record receipts')
        self.assertClauses(_section(host, 1), 'for native operations only, a saved user-approved Tier-R Hosts allowance',
                           'mcp-full authorized_actions strictly requires explicit user authorization this turn')
        self.assertClauses(_section(host, 3), 'saved Tier-R Hosts allowances apply only to native operations, '
                           'bounded Leader probes and Auto Mode reversible resets, never to mcp-full authorized_actions')

    def test_tier_r_authority_and_rejected_mutations(self):
        docs = dict(host=self.host, remote=self.remote)
        self._assert_tier_r_authority(**docs)
        self._assert_rejected_edits(self._assert_tier_r_authority, docs, [
            ('remote', 'never self-granted', 'self-granted'),
            ('remote', 'Never infer authorization', 'Infer authorization'),
            ('remote', 'Never use saved allowances', 'Use saved allowances'),
            ('remote', 'Only on explicitly approved test hosts', 'On all hosts'),
            ('remote', 'Log prior state, restore it', 'Skip restoration'),
            ('host', 'for native operations only', 'for all operations'),
            ('host', 'never to `mcp-full`', 'including `mcp-full`'),
        ])

    def _assert_design_brief(self, skill, handoff, vcs):
        step2 = _body(skill, 'Step 2')
        self.assertClauses(step2, 'Freeze a Handoff §1 Design Brief before dispatch',
                           'shared contracts, protocol/schema, persistence, critical invariants',
                           'hard-to-reverse changes or multi-route trade-offs',
                           'Never weaken contracts, criteria or tests')
        step3 = _body(skill, 'Step 3')
        self.assertClauses(step3, 'Mandatory load — Read VCS §2',
                           'Brief Workers inline on goal, base, allowed paths, AGENTS.md Worker Environment',
                           'frozen Design Brief contracts, invariants and acceptance tests')

        # The sample's own level-three heading must not terminate the real subsection.
        core = _section(handoff, 1)
        templates = [body for lang, body in FENCE_RE.findall(core) if lang == 'markdown']
        self.assertEqual(len(templates), 1)
        self.assertEqual(templates[0].splitlines(), [
            '### Design Brief — <id>', '', '- Goal / non-goal:', '- Decision / rejected alternative:',
            '- Contracts / invariants:', '- Compatibility / rollback:', '- Acceptance / evidence:',
        ])
        brief = _body(core.replace(templates[0], 'TEMPLATE\n'), 'Conditional Design Brief & Durable Decisions', 3)
        self.assertClauses(brief, 'Before dispatch, freeze a Design Brief if any one risk applies',
                           'shared cross-module contracts', 'external protocol/wire/MCP schema or cross-version behavior',
                           'persistence semantics or migrations', 'critical invariants (ownership, mutex, concurrency, lifecycle)',
                           'hard-to-reverse operations', 'two or more architectural routes needing explicit trade-offs',
                           'File count alone never triggers a brief', 'Mechanical renames across many files need none',
                           'a one-line persistence or contract change does', 'five lines in the active handoff',
                           '100–200 words and expand for complex decisions',
                           'No extra planning agent, mandatory standalone file or extra approval round', 'TEMPLATE',
                           'Freeze observable behavior, module contracts, invariants, compatibility and acceptance',
                           'Workers choose internal helper decomposition, private naming and local implementation details')
        self.assertClauses(_body(skill, 'Step 2'), 'Schema-First')
        self.assertClauses(brief, 'Before splitting producer and consumer tracks', 'shared canonical schema',
                           'freeze exact field names, nesting, types, errors, defaults and edge-case examples',
                           'Never guess the contract from mocks', 'contract-first slice',
                           'both real endpoints and its expected result')
        self.assertClauses(brief, 'Every affected Worker brief (initial, resumed, rework or replacement) must include '
                           'the relevant frozen contracts, invariants and acceptance criteria inline',
                           'Never send only a local/ path or “see handoff”', 'Omit unrelated notes',
                           'On conflict, the Worker pauses affected work and reports the conflicting clause, '
                           'code location or reproducible evidence, and blast radius to the Leader for a decision',
                           'Workers must never unilaterally weaken contracts, edit acceptance criteria or relax tests',
                           'If the Leader revises a shared contract, update the handoff, re-notify all affected tracks '
                           'and re-check prior results for validity', 'Independent work may continue')
        self.assertClauses(brief, '6-month rule', 'Track only decisions a maintainer six months later without session '
                           'logs must know to change the system safely', 'persisted formats and compatibility commitments',
                           'Update existing ARCHITECTURE.md, ADRs or module docs in VCS when present',
                           'Never scaffold an ADR directory by default',
                           'Keep temporary plans, Worker splits, temporary test workarounds and round-only rejected '
                           'options in local/ handoffs')
        dispatch = next((item for item in _section(vcs, 2).split('\n- ') if _flow(item).startswith('Dispatch ')), '')
        self.assertClauses(dispatch, 'When a Design Brief applies, include affected frozen contracts, invariants '
                           'and acceptance inline in initial, resumed, rework and replacement Worker briefs',
                           'Never send “see handoff” alone', 'pause affected work on conflict and report evidence '
                           'to the Leader without weakening contracts, criteria or tests')

    def test_design_brief_and_worker_contract_transmission(self):
        self._assert_design_brief(self.skill, self.handoff, self.vcs)

    def test_design_brief_rejects_weakened_worker_contracts(self):
        docs = dict(skill=self.skill, handoff=self.handoff, vcs=self.vcs)
        self._assert_rejected_edits(self._assert_design_brief, docs, [
            ('skill', 'contracts, invariants and acceptance tests', ''),
            ('skill', 'frozen Design Brief contracts', '“see handoff”'),
            ('handoff', 'must include the relevant frozen contracts, invariants and acceptance criteria inline',
             'may say “see handoff”'),
            ('vcs', 'include affected frozen contracts, invariants and acceptance inline', 'say “see handoff”'),
            ('handoff', 'Workers must never unilaterally weaken', 'Workers may weaken'),
            ('vcs', 'without weakening contracts, criteria or tests', 'after weakening contracts, criteria or tests'),
            ('handoff', 'Mechanical renames across many files need none', ''),
            ('handoff', 'Never scaffold an ADR directory by default.', ''),
            ('handoff', 're-notify all affected tracks', 'notify the current Worker only'),
            ('handoff', 'types, errors, defaults', 'types'),
            ('handoff', 'Never guess the contract from mocks', 'Infer the contract from mocks'),
            ('handoff', '- Compatibility / rollback:', '- Implementation:'),
        ])

    def test_regression_playbook(self):
        for doc in (self.skill.split('---')[1], _body(self.skill, 'References'),
                    self.readmes['README.md'], self.readmes['README.zh-CN.md']):
            self.assertIn('/go-work regress', doc)
        self.assertIn('[regress.md](./references/regress.md)', _body(self.skill, 'References'))
        self.assertClauses(self.regress, 'docs/REGRESSION-MATRIX.md', 'local/regression-matrix.md', '/go-work regress')
        self.assertClauses(_section(self.regress, 1), 'Never copy ordinary unit tests', 'Layer 1',
                           'integration and E2E suites', 'auto:<cmd>', 'Layer 2', 'cross-module',
                           'real-device', 'visual', 'mixed-version', 'upgrade compatibility',
                           'historical production P0–P1', 'Stable ID', 'R-01', 'Scenario and risk',
                           'Verification method', 'Origin feature or defect', 'Last verified ref',
                           'live:', 'visual:', 'compat:')
        self.assertClauses(_section(self.regress, 2), 'At normal Landing', 'add, update or delete 1–2 rows',
                           'only when', 'user-visible primary flow', 'cross-client protocol',
                           'real-device or production P0–P1', 'deletes or replaces an old feature',
                           'Skip pure internal refactors and small fixes',
                           'release or tag', 'major milestone', 'protocol or architecture change',
                           'rounds_since_regress >= 5', '/go-work regress', 'one brief line in Block 1',
                           'never block daily development')
        self.assertClauses(_section(self.handoff, 2), 'Increment rounds_since_regress',
                           'once per normal multi-round closeout', '[regress.md](./regress.md) §2')
        self.assertClauses(_section(self.regress, 3), 'test-only, zero business code edits',
                           'run_kind="verify"', 'isolated Host verification', 'No tracked edits',
                           'Run all auto: suites', 'live:, visual: and compat: checks only with user authorization',
                           'flag zombie cases', 'last_regress_ref', 'rounds_since_regress = 0',
                           'incomplete coverage partial', "user's language", 'Block 1', 'pass/fail overview',
                           'newly discovered regressions', 'whether to open a fix cycle',
                           'omit Block 2 if no privileged handoff remains',
                           'Give Block 1 only for clean completion or a ledger-free one-off read-only audit')

    def _assert_detached_reads(self, vcs, bridge):
        dispatch = _section(vcs, 2)
        params = _body(bridge, 'Tool Parameters', 3)
        dashboard = _body(bridge, 'Zero-Token Waiting & Live Dashboard')
        for doc in (dispatch, _body(bridge, 'Exposed Tools', 3)):
            self.assertClauses(doc, '{ok:true, job_id, engine, mode, status, wait_hint, ...}',
                               'ask, review, task, land or verify')
        self.assertClauses(dispatch, 'Validate inputs, engine ownership and preflight before dispatch',
                           'OpenCode policy, DeepSeek profile and Windows command length',
                           '*_status and *_cancel in prompts', 'primary wait for all five modes',
                           'Omit inapplicable fields entirely, even if false, empty or null',
                           'Reject blank successful ask or review output', 'Failure or cancellation clears answers',
                           '*_read(kind="ask") is read-only, accepts a non-Git directory',
                           'requires a nonblank prompt only beyond shared fields', 'No candidate or review fields',
                           'Default timeout 300s (max 900s)', 'answer, answer_full_chars and answer_truncated',
                           '65536 characters, head plus tail, also byte-capped', 'Ask cannot be evidence of GO',
                           '*_read(kind="review") accepts optional instructions, expected_digest and at most one of',
                           'uncommitted, base, commit or since_snapshot. Never pass prompt',
                           'Keep prompts, answers and raw output out of ordinary logs, watch and recent views')
        self.assertClauses(params, 'The <e>_read schema is flat', 'checks fields by presence before dispatch',
                           'Ask requires a nonblank prompt and rejects every review field',
                           'even uncommitted=false or empty instructions',
                           'Review rejects prompt and multiple scope keys, even if one is false',
                           'A non-Git directory is valid for read-only ask', 'answer_full_chars', 'answer_truncated',
                           'head and tail within 65536 characters and a separate serialized byte cap',
                           'Ask returns no candidate or review fields and can never count as GO evidence',
                           'Blank output fails both ask and review even on CLI exit 0',
                           'Failure or cancellation clears the answer')
        self.assertClauses(dashboard, 'Primary wait for ask, review, task, land and verify',
                           '<e>_status(job_id, wait_sec=0) once per completed ID', '<e>_cancel(job_id)',
                           '[ASK], [REVIEW], [TASK]', 'engine, title, status and elapsed time',
                           'Detail mode adds model and effort')
        self.assertClauses(bridge, 'Ordinary logs, watch and the recent index (recent.json) exclude prompts, '
                           'answers and raw CLI output')

    def test_detached_reads_and_rejected_mutations(self):
        docs = dict(vcs=self.vcs, bridge=self.bridge)
        self._assert_detached_reads(**docs)
        self._assert_rejected_edits(self._assert_detached_reads, docs, [
            ('vcs', 'Ask cannot be evidence of GO', 'Ask can establish GO'),
            ('vcs', 'Never pass `prompt`', 'Optionally pass `prompt`'),
            ('vcs', 'head plus tail, also byte-capped', 'first characters only'),
            ('vcs', 'even if false, empty or null', 'unless false'),
            ('bridge', 'even `uncommitted=false` or empty `instructions`', 'except false or empty fields'),
            ('bridge', 'Failure or cancellation clears the answer', 'Keep partial answers'),
            ('bridge', 'Blank output fails both ask and review', 'Accept blank answers'),
            ('bridge', 'exclude prompts, answers and raw CLI output', 'include raw output'),
            ('bridge', 'Detail mode adds model and effort', 'Detail mode shows prompts'),
        ])

    def test_dispatch_cadence_and_mixed_version_gate(self):
        self.assertClauses(_section(self.vcs, 2), 'Workers and Reviewers', 'upfront', '.git/index.lock is read-only',
                           'Never retry git commit', 'Leave reviewed uncommitted edits for Host-Integrator',
                           'host_profile.sandbox_unavailable',
                           'one sentence per completed track before waiting on remaining tracks',
                           'Keep Host-only and sandbox-limited checks pending',
                           'Record both digests per [host-local.md](./host-local.md) §3',
                           'ai-bridge-wait --mode any', 'wait_sec=90..120',
                           '*_status(job_id, wait_sec=0) once per completed ID to reconcile',
                           '*_write', 'configured model and effort',
                           'timeout_sec from worker_timeout_sec', 'branch_name="ai-bridge/[topic/]<track>"',
                           'keep_worktree=true', 'allowed_paths', 'Respect bridge caps',
                           'Inspect unknowns before redispatch; after timeout or cancellation, '
                           'confirm settlement, salvage edits and review or escalate')
        self.assertClauses(_body(self.skill, 'Step 3'),
                           'Mandatory load — Read VCS §2',
                           'host_profile.sandbox_unavailable',
                           'one sentence per completed track before waiting on the rest',
                           'Never read private bridge state files',
                           'settlement, unknowns and timeout/cancel salvage')
        for doc in (_section(self.vcs, 1), _section(self.vcs, 2), _body(self.skill, 'Step 4')):
            self.assertIn('git diff --no-ext-diff <base>', doc)
        for doc in self.markdown.values():
            self.assertNotIn('-c diff.external=', doc)
        for doc in (_body(self.skill, 'Step 4'), _section(self.remote, 2)):
            self.assertClauses(doc, 'cross-client protocol, wire fields or persisted schema',
                               'independent review MUST explain degradation', 'new client → older live server',
                               'older client → new server', 'missing or stripped by the older server',
                               'Same-version integration alone cannot grant GO')

    def test_review_concurrency_and_workspace_diagnostics(self):
        for doc in (_section(self.vcs, 2), self.bridge):
            self.assertClauses(doc, 'Concurrent read-only reviews (including since_snapshot)',
                               'same idle candidate worktree', 'Write tasks and exclusive leases still block reviews',
                               'OpenCode error classification consumes stderr, structured failure envelopes, and '
                               'unstructured non-JSON stdout diagnostics on failure',
                               'Ordinary structured text events are ignored', 'workspace_status', 'state == "unknown"',
                               'sanitized blocking_items', 'max 20', 'blocking_items_truncated: true',
                               'no secrets or raw exception text', "orphaned state='active' manifest",
                               'five disappearance proofs', 'explicit worktree_cleanup',
                               'candidate_inspect and workspace_status ignore provably disjoint terminal job history',
                               'skipping .result.json validation for those disjoint terminal jobs, including missing or malformed results',
                               'Overlapping, unprovable or corrupt <job_id>.json records remain fail-closed')
        self.assertClauses(self.bridge, 'Read-only workspace_status may skip', 'It never repairs state',
                           'worktree path is absent', 'no worktree registration', 'branch ref is absent',
                           'No owned snapshot refs still exist in Git',
                           'neither manifest-listed refs (direct or symbolic, even if snapshot_oids is missing)',
                           'unlisted refs under refs/ai-bridge-snap/<snapshot_key>/',
                           'No active or unsettled job (including a review) targets the candidate',
                           'explicit worktree_cleanup additionally serializes under dispatch and exclusive candidate leases',
                           "merged_only=false reconciles the vanished candidate's manifest to removed",
                           'and removes its .checkout sidecar',
                           'merged_only=true, cleanup fails closed when the branch is absent',
                           'because merged ancestry cannot be verified',
                           'except worktree_cleanup when reconciling an orphaned vanished state=\'active\' manifest')

    def test_small_task_policy_defaults_and_fail_closed_gate(self):
        config, = [json.loads(body) for language, body in FENCE_RE.findall(_section(self.setup, 1))
                   if language == 'json']
        self.assertEqual(config['small_task_policy'], 'ask')
        policy = self._small_task_policy(self.setup)
        self.assertClauses(policy, 'small_task_policy', '"ask" (default)',
                           '(1) Direct lightweight edit', '(2) Full go-work isolated pipeline',
                           '"auto" chooses the direct edit only when every Auto-Gear guard passes',
                           '"full" always uses the full pipeline')
        gear = _body(self.skill, 'Auto-Gear', 3)
        self.assertClauses(gear, 'Before call_cap, ledgers or worktrees', 'small_task_policy',
                           'Mode A Direct-Edit Fast Lane',
                           'Apply Step 1 to pending sign-off before direct edits',
                           'Never edit a candidate worktree directly',
                           'Untrusted repos, candidate worktrees, explicit full-pipeline requests, '
                           'or any guard/idle uncertainty fail closed to Step 1')

    def _small_task_policy(self, setup):
        policy = [item for item in re.split(r'(?m)^- ', _section(setup, 1))
                  if _flow(item).startswith('small_task_policy ')]
        self.assertEqual(len(policy), 1)
        return policy[0]

    def test_auto_gear_and_direct_edit_require_all_guards(self):
        policy = self._small_task_policy(self.setup)
        self.assertClauses(policy, 'trusted repo', 'local write permissions', 'target-checkout ownership',
                           'Verify identity via git worktree list', 'NEVER inside a candidate worktree',
                           'Leader must NEVER edit candidate worktrees directly',
                           'zero unmerged/pending candidates', 'zero running/unsettled Workers, reviews '
                           'or Host (landing/verify) jobs and no Host mutex',
                           'Exclude security, auth, sandbox, lease, concurrency, protocol, persistence, '
                           'cross-module and remote write risks',
                           'Untrusted repos, candidate checkouts or explicit full-pipeline requests bypass direct editing',
                           'Acquire the landing lock with a unique ownership token', 'recheck every guard under lock',
                           'Hold through edit, full-surface diff, targeted checks and any user-authorized local commit',
                           'If any guard fails before editing, use the full isolated pipeline subject to all gates',
                           'On post-edit drift or unexpected writes, stop, preserve and report',
                           'edit and verification receipts in the active handoff', 'summarize the outcome in Block 1',
                           'no Step 4.5 candidate landing', 'even with mcp-full')

    def _assert_auto_gear_modes(self, skill, setup):
        gear = _body(skill, 'Auto-Gear (Entry Small-Task Triage)', 3)
        self.assertClauses(gear, 'Mandatory load — Read [setup.md](./references/setup.md) §1 and, for Mode B, '
                           'VCS §3 (native_idle N1–N8) before any direct edit',
                           'Never edit a candidate worktree directly',
                           'Untrusted repos, candidate worktrees, explicit full-pipeline requests, '
                           'or any guard/idle uncertainty fail closed to Step 1')
        policy = self._small_task_policy(setup)
        self.assertClauses(policy, 'Mode A requires workspace_status(repo_path).state == "idle" pre-lock. '
                           'Recheck under the landing lock via workspace_status(repo_path, lock_owner_token=<token>).state == "idle"',
                           'Mode B requires an exclusive native Git main checkout. Require native_idle = idle '
                           'pre-lock and recheck native_idle = idle under the landing lock with own token '
                           'per [vcs-and-mode-b.md](./vcs-and-mode-b.md) §3',
                           'SVN and non-main worktrees stay on the full pipeline',
                           'Fail closed to the full pipeline on busy, unknown, errors or unavailable status')
        self.assertClauses(policy, 'Outside Auto Mode in Mode B, "ask" Option 1 confirms exclusive session use in-band '
                           '(no other AI/bridge session concurrently using this repo)',
                           'Before checking status, "auto" requires an established exclusive-use premise '
                           '(host-provided exclusive allocation or prior user confirmation this session), '
                           'else fall back to "ask"')

    def test_auto_gear_idle_checks_by_mode_and_lock_phase(self):
        self._assert_auto_gear_modes(self.skill, self.setup)

    def _assert_presentation_boundary(self, skill, setup, vcs):
        gear = _body(skill, 'Auto-Gear', 3)
        self.assertClauses(gear, 'mechanical presentation-only edits',
                           'Mandatory load — Read [setup.md](./references/setup.md) §1')
        for text in (self._small_task_policy(setup), _body(_section(vcs, 3), 'Mode B Native Auto-Gear', 3)):
            self.assertClauses(text, '1–2 files and ≤50 lines',
                               'Only strictly mechanical presentation, copy, i18n, CSS-token or docs sync '
                               'may span up to 8 files and ≤50 net changed lines total',
                               'zero runtime logic, state, auth, security, sandbox, lease, concurrency, protocol, '
                               'persistence, build/CI or script changes',
                               'Any logic or config touch or uncertainty rules it out')

    def test_presentation_only_limits_and_rejected_mutations(self):
        docs = dict(skill=self.skill, setup=self.setup, vcs=self.vcs)
        self._assert_presentation_boundary(**docs)
        self._assert_rejected_edits(self._assert_presentation_boundary, docs, [
            (name, old, new) for name in ('setup', 'vcs') for old, new in (
                ('1–2 files and ≤50 lines', '8 files and ≤50 lines'),
                ('Only strictly mechanical', 'Any'), ('8 files and ≤50 net', '9 files and ≤50 net'),
                ('8 files and ≤50 net changed lines total', '8 files and ≤50 net changed lines each'),
                ('zero runtime logic', 'minor runtime logic'), ('build/CI or script changes', 'script changes'),
                ('config touch or uncertainty', 'config touch'),
                ('Any logic or config touch or uncertainty rules it out',
                 'Any logic or config touch or uncertainty is allowed'),
            )
        ] + [
            ('skill', 'Read [setup.md](./references/setup.md) §1', 'Skip setup'),
        ])

    def _assert_integration_gates(self, host, handoff, regress):
        # The real-flow acceptance requirements apply to *both* Host run kinds.
        common = _section(host, 2).split('### Landing', 1)[0]
        self.assertClauses(common, 'actual producer output to the real consumer', 'including UI rendering',
                           'Mock only unaffected external dependencies', 'preprocessing', 'filters',
                           'real normal sample', 'real failing sample', 'fresh raw input', 'final output',
                           'Never substitute cached intermediates', 'actual launch path', 'each affected child',
                           'final shipped artifact', 'Exercise new interactions', 'independent runs')
        landing = _body(host, 'Landing', 3)
        self.assertClauses(landing, 'mandatory runtime guards even outside', 'docs-only fast path',
                           'Run L2 cross-module smoke (≤5 min) immediately', 'shared contract changes',
                           'policy or filter', 'config or process', 'core algorithm or gate',
                           'first integration across tracks', 'smallest equivalent integration check')
        self.assertClauses(_body(handoff, 'Immutable Phase Criteria', 3),
                           'processing chain', 'effective config', 'shipped artifact',
                           'invalidates affected evidence even at the same ref', 'before restoring passing')
        self.assertClauses(_section(host, 4), 'required evidence is missing or stale',
                           'fail takes priority over partial')
        self.assertClauses(_section(regress, 3), 'L3 is opt-in', 'Never infer a live pass from mocks',
                           'missing or stale evidence', 'failure overrides partial')

    def test_real_integration_and_risk_triggers(self):
        docs = dict(host=self.host, handoff=self.handoff, regress=self.regress)
        self._assert_integration_gates(**docs)
        self._assert_rejected_edits(self._assert_integration_gates, docs, [
            ('host', 'Mock only unaffected external dependencies', 'Mock the API'),
            ('host', 'Never substitute cached intermediates', 'Prefer cached intermediates'),
            ('host', 'real normal sample', 'synthetic sample'),
            ('host', 'each affected child', 'the parent'),
            ('host', 'final shipped artifact', 'source'),
            ('host', '(≤5 min) immediately', '(≤5 min) at release'),
            ('handoff', 'invalidates affected evidence even at the same ref', 'does not affect evidence'),
            ('regress', 'Never infer a live pass from mocks', 'Accept mocks'),
        ])

    def _assert_hotfix_batch(self, skill, vcs):
        self.assertClauses(_body(skill, 'Step 2'), 'compatible same-goal hotfixes', 'Never wait for future fixes')
        self.assertClauses(_body(skill, 'Step 4.5', 3), 'Verify never replaces review')
        dispatch = _section(vcs, 2)
        self.assertClauses(dispatch, 'one owned isolated Worker slice', 'highest applicable risk',
                           'Reuse an owned idle candidate', 'Never widen scope or reset caps',
                           'High-risk changes need independent review before landing',
                           'one single-use candidate_approve per GO candidate', 'Avoid duplicate logs')
        native = _body(vcs, 'Mode B Native Auto-Gear', 3)
        groups = re.findall(r'^#### (N[1-8](?:–N[1-8])?)\b', native, re.M)
        self.assertEqual(groups, ['N1–N2', 'N3–N7', 'N8'])

    def test_hotfix_batch_preserves_review_and_ownership(self):
        docs = dict(skill=self.skill, vcs=self.vcs)
        self._assert_hotfix_batch(**docs)
        self._assert_rejected_edits(self._assert_hotfix_batch, docs, [
            ('skill', 'Never wait for future fixes', 'Wait for the next fix'),
            ('vcs', 'highest applicable risk', 'lowest risk'),
            ('vcs', 'independent review before landing', 'verification after delivery'),
            ('vcs', 'per GO candidate', 'per batch'),
        ])

    def _assert_workflow_upgrades(self, skill, handoff, host, setup, vcs, regress):
        landing = _body(skill, 'Step 4.5', 3)
        for doc in (landing, _section(host, 2), _body(handoff, '`Worker Environment`', 3)):
            self.assertClauses(doc, 'L2 cross-module smoke', 'every 2–3 landing cycles')
        for doc in (_body(_section(host, 2), 'Landing', 3), _body(handoff, '`Worker Environment`', 3)):
            self.assertClauses(doc, 'L1 slice-targeted fast checks', 'L2 cross-module smoke (≤5 min)',
                               'canonical', 'AGENTS.md', 'during Step 4.5a', 'L3', 'full /go-work regress',
                               'once post-merge')
        for doc in (landing, _section(handoff, 2)):
            self.assertClauses(doc, 'After 3–4 landing cycles or when context grows heavy, recommend a fresh session',
                               'Use Block 3 only')
        for doc in (_body(skill, 'Step 1'), _body(handoff, 'Immutable Phase Criteria', 3)):
            self.assertClauses(doc, 'passing or waived', 'same chat', 'sign-off',
                               '(1) Sign off & archive now, or (2) Keep it open and track the new work under a separate topic')
        self.assertClauses(_section(handoff, 1), 'Never overwrite or discard an unarchived milestone')
        self.assertClauses(_body(skill, 'Cumulative budget', 3),
                           'one cumulative cap per [setup.md](./references/setup.md) §1')
        self.assertClauses(_section(setup, 1), '15/20/25/30/40', '2-track wave with review and rework uses about 5–8 calls')
        native = _body(_section(vcs, 3), 'Native Git worktrees', 3)
        self.assertClauses(native, 'On Windows, before removing a native worktree, unbind each ignored NTFS junction',
                           'shared node_modules', 'cmd /c rmdir <junction> first',
                           'Verify junction identity before unlinking', 'Stop on uncertainty or failure')
        self.assertLess(native.index('cmd /c rmdir'), native.index('git worktree remove'))
        self.assertClauses(_section(regress, 1), 'perf: for quantitative latency, throughput, memory or concurrency',
                           'baseline -> target with units and environment conditions')
        self.assertClauses(_section(regress, 2), 'For perf: rows preserve the comparison conditions')
        self.assertClauses(_section(regress, 3), 'Live or load perf: runs require explicit user authorization')

    def test_workflow_upgrades_and_rejected_mutations(self):
        docs = dict(skill=self.skill, handoff=self.handoff, host=self.host, setup=self.setup,
                    vcs=self.vcs, regress=self.regress)
        self._assert_workflow_upgrades(**docs)
        self._assert_rejected_edits(self._assert_workflow_upgrades, docs, [
            ('host', 'L2 cross-module smoke (≤5 min)', 'L2 cross-module smoke (≤50 min)'),
            ('handoff', 'every 2–3 landing cycles', 'every milestone'),
            ('skill', 'every 2–3 landing cycles', 'every wave'),
            ('skill', '3–4 landing cycles', '10 landing cycles'),
            ('handoff', 'Use Block 3 only', 'Always use Block 3'),
            ('skill', 'Sign off & archive now', 'Archive automatically'),
            ('handoff', 'under a separate topic', 'under the current topic'),
            ('regress', 'baseline -> target', 'target'),
            ('regress', 'preserve the comparison conditions', 'omit comparison conditions'),
            ('regress', 'runs require explicit user authorization', 'runs need no approval'),
            ('vcs', 'cmd /c rmdir <junction>', 'cmd /c rmdir /s <junction>'),
            ('setup', '15/20/25/30/40', '15/20'),
            ('setup', '5–8 calls', '2 calls'),
        ])

    def _native_ref_command(self, n7):
        commands = [body.strip() for lang, body in FENCE_RE.findall(n7) if lang == 'text']
        self.assertEqual(commands, [
            "git for-each-ref --format='%(refname)' 'refs/heads/ai-bridge' 'refs/heads/ai-bridge-*' "
            "'refs/heads/ai-bridge-*/**' 'refs/ai-bridge-snap' 'refs/heads/go-work'"
        ])
        return shlex.split(commands[0])

    def _assert_native_idle(self, vcs):
        section = _body(_section(vcs, 3), 'Mode B Native Auto-Gear (native_idle)', 3)
        parts = re.split(r'(?m)^- \*\*N(\d+) ', section)
        self.assertEqual(parts[1::2], list('12345678'))
        intro, n1, n2, n3, n4, n5, n6, n7, n8 = parts[::2]
        self.assertClauses(intro, 'cannot observe zero-Git-footprint activity such as concurrent '
                           'synchronous read-only reviews', 'native_idle returns idle only with BOTH a '
                           'positive exclusive-use premise and all public checks passing (N1–N8)',
                           'Return busy for known activity or residue and unknown for missing, conflicting '
                           'or incomplete evidence', 'Fail closed to the full pipeline on busy or unknown',
                           'Never read private bridge state files under ~/.local/state/ai-bridge-mcp/ '
                           r'or %LOCALAPPDATA%\ai-bridge-mcp',
                           'Never scan OS processes, never infer liveness from file mtime and '
                           'never auto-delete stale sidecars or locks',
                           'Run N1–N7 pre-lock and under lock',
                           'Pre-lock idle permits only the lock attempt. Only under-lock idle permits editing.')
        self.assertClauses(n1, 'Require a trusted native Git main checkout with local write permission',
                           'SVN and non-main checkouts stay on the full pipeline')
        self.assertClauses(n2, 'Outside Auto Mode require host-provided exclusive workspace allocation or explicit user '
                           'confirmation this session that no other AI/bridge session concurrently uses '
                           'this checkout or repo', '"ask" Option 1 so selecting it confirms exclusivity in-band',
                           '"auto" without an established premise falls back to "ask"',
                           'Plain write permission, mode: "native" or mcp_bridge: "none" alone NEVER proves exclusivity')
        self.assertClauses(n3, 'git rev-parse --show-toplevel', 'git symbolic-ref --quiet HEAD',
                           'git rev-parse --verify HEAD', 'git worktree list --porcelain -z',
                           'registered main checkout on the exact target branch and commit',
                           'Reject candidate checkouts and detached or unborn HEAD',
                           'Run every N3–N7 Git and repo-relative path check from the verified <main-repo-root> '
                           '(via git -C <main-repo-root> ...) so nested invocation directories never narrow inspection.',
                           'On both passes, parse git -C <main-repo-root> ls-files -v -z.',
                           'Reject assume-unchanged or skip-worktree flags (any lowercase tag or S/s).',
                           'Return unknown if either flag is present, the command fails or its output is unreadable.',
                           'Parse git -C <main-repo-root> status --porcelain=v2 -z --untracked-files=all --ignore-submodules=none',
                           'Reject unmerged index entries', 'Resolve worktree state paths via git -C <main-repo-root> '
                           'rev-parse --git-path (never assume .git is a directory)',
                           'Reject in-progress merge, rebase, cherry-pick, revert, bisect or am',
                           'Tracked files and index MUST be clean',
                           'Never stash, reset, clean or auto-commit user changes',
                           'Record the branch, HEAD and index tree before locking.',
                           'Permit pre-existing untracked files ONLY when provably unrelated to edited files, '
                           'generators/formatters, test discovery and runtime config',
                           'Record baseline untracked paths. Do not read or stage them',
                           'If impact is uncertain, use the full isolated pipeline')
        self.assertClauses(n4, 'From <main-repo-root>, verify local/ is ignored and untracked per §1 '
                           '(git -C <main-repo-root> check-ignore -q local/ and empty '
                           'git -C <main-repo-root> ls-files local/) before any lock or handoff write')
        self.assertClauses(n5, 'Cross-check git worktree list --porcelain -z, local/worktrees.native/, '
                           'sibling .owner.json sidecars and refs/heads/go-work',
                           'Active, unmerged or uncleaned candidates mean busy',
                           'A missing, mismatched or orphan sidecar or directory means unknown')
        self.assertClauses(n6, 'Inspect all active handoffs. Unsettled tracks, unmerged candidates '
                           'or pending Host receipts block direct editing. Absence never proves idle')
        self.assertClauses(n7, 'If config requires MCP (mode == "mcp" or mcp_bridge != "none") '
                           'and tools are unavailable or an outage forced fallback, return unknown',
                           'Never bypass [setup.md](./setup.md) §§3–4',
                           'Any match means busy. Any command error or warning affecting completeness means unknown',
                           'Inspect git worktree list --porcelain -z for candidate basename ai-bridge-* '
                           'or branch refs/heads/ai-bridge/* or refs/heads/ai-bridge-*',
                           'never arbitrary ancestor directory names',
                           'A match or non-empty local/worktrees.noindex/ means busy')
        self.assertClauses(n8, 'Require no Host mutex pre-lock',
                           'atomically acquire <main-repo-root>/local/locks/landing-<target-branch-slug>.lock '
                           'with unique owner_token=<token> per §3 and HL §1',
                           'Confirm own token matches owner and re-run N1–N7 under lock excluding only this lock',
                           'Hold through edit, full-surface diff, targeted checks and any user-authorized local commit',
                           'Verify the same HEAD, branch, index and initial untracked baseline',
                           'including new files for in-scope changes within the Auto-Gear file and line limits above (≤50 net changed lines total)',
                           'Stage only reviewed paths, never git add -A. Verify owner token before releasing',
                           'On any unexpected post-edit drift or write, stop, preserve state and report. '
                           'Never silently retry in another worktree')
        return self._native_ref_command(n7)

    def test_native_idle_proof_and_public_checks(self):
        self._assert_native_idle(self.vcs)

    def test_native_idle_ref_patterns_in_temporary_git_repo(self):
        command = self._assert_native_idle(self.vcs)
        matches = {'refs/heads/ai-bridge/t/a', 'refs/heads/ai-bridge-x',
                   'refs/heads/ai-bridge-z/a', 'refs/heads/ai-bridge-y/t/a',
                   'refs/ai-bridge-snap/p/1', 'refs/heads/go-work/stale/t'}
        controls = {'refs/heads/ai-bridgex', 'refs/heads/feature/normal'}
        executable = shutil.which(command[0])
        self.assertIsNotNone(executable)
        with tempfile.TemporaryDirectory(prefix='go-work-refs-') as tmp:
            # Inherited Git paths must not redirect writes out of the fixture.
            env = _probe_env()
            env.update(HOME=tmp, USERPROFILE=tmp, XDG_CONFIG_HOME=tmp, PROGRAMDATA=tmp,
                       GIT_CONFIG_NOSYSTEM='1', GIT_CONFIG_GLOBAL=os.devnull, GIT_ATTR_NOSYSTEM='1')
            if sys.platform == 'darwin' and executable == '/usr/bin/git':
                # Separate xcrun launcher cache diagnostics from Git's own ref warnings.
                executable = subprocess.check_output(
                    ['/usr/bin/xcrun', '--find', 'git'], cwd=tmp, env=env,
                    stderr=subprocess.PIPE, text=True, timeout=10).strip()

            def git(*args, stdin=''):
                # Object and update-ref records require LF even on Windows.
                proc = subprocess.run([executable, '-c', 'core.autocrlf=false', '-c', 'core.safecrlf=false', *args],
                                      cwd=tmp, env=env, input=stdin.encode('ascii'),
                                      capture_output=True, timeout=30, check=True)
                self.assertEqual(proc.stderr, b'')
                return proc.stdout.decode('ascii').strip()

            git('init', '--quiet', '--bare', '--template=')
            # Branch refs need a commit object. Build one without a checkout, index or user config.
            tree = git('mktree')
            who = 'Fixture <fixture@example.invalid> 1000000000 +0000'
            oid = git('hash-object', '-w', '-t', 'commit', '--stdin',
                      stdin=f'tree {tree}\nauthor {who}\ncommitter {who}\n\nfixture\n')
            git('update-ref', '--stdin', stdin=''.join(f'create {ref} {oid}\n' for ref in matches | controls))
            self.assertCountEqual(git('for-each-ref', '--format=%(refname)').splitlines(), matches | controls)
            self.assertCountEqual(git(*command[1:]).splitlines(), matches)

    def test_native_idle_ls_files_catches_root_flags_from_nested_directory(self):
        executable = shutil.which('git')
        self.assertIsNotNone(executable)
        with tempfile.TemporaryDirectory(prefix='go-work-nested-') as tmp:
            env = _probe_env()
            env.update(HOME=tmp, USERPROFILE=tmp, XDG_CONFIG_HOME=tmp, PROGRAMDATA=tmp,
                       GIT_CONFIG_NOSYSTEM='1', GIT_CONFIG_GLOBAL=os.devnull, GIT_ATTR_NOSYSTEM='1')
            if sys.platform == 'darwin' and executable == '/usr/bin/git':
                executable = subprocess.check_output(
                    ['/usr/bin/xcrun', '--find', 'git'], cwd=tmp, env=env,
                    stderr=subprocess.PIPE, text=True, timeout=10).strip()

            def git(*args, cwd=tmp):
                proc = subprocess.run([executable, '-c', 'core.autocrlf=false', '-c', 'core.safecrlf=false', *args],
                                      cwd=str(cwd), env=env, capture_output=True, timeout=30, check=True)
                self.assertEqual(proc.stderr, b'')
                return proc.stdout

            git('init', '--quiet', '--template=')
            (Path(tmp) / 'root.txt').write_bytes(b'root\n')
            nested = Path(tmp) / 'sub' / 'dir'
            nested.mkdir(parents=True)
            (nested / 'leaf.txt').write_bytes(b'leaf\n')
            git('add', 'root.txt', 'sub/dir/leaf.txt')
            git('update-index', '--assume-unchanged', 'root.txt')
            # Unscoped invocation inside a nested directory misses the root entry.
            scoped = [e for e in git('ls-files', '-v', '-z', cwd=nested).decode('utf-8').split('\0') if e]
            self.assertEqual(scoped, ['H leaf.txt'])
            # Root-bound invocation from the same nested directory catches the lowercase `h` flag.
            root_bound = [e for e in git('-C', tmp, 'ls-files', '-v', '-z', cwd=nested).decode('utf-8').split('\0') if e]
            self.assertIn('h root.txt', root_bound)
            self.assertIn('H sub/dir/leaf.txt', root_bound)

    def test_auto_gear_rejects_missing_mode_checks_and_weak_premises(self):
        docs = dict(skill=self.skill, setup=self.setup)
        clauses = {
            'skill': ('Read [setup.md](./references/setup.md) §1', 'N1–N8', 'before any direct edit',
                      'Never edit a candidate worktree directly', 'Untrusted repos, candidate worktrees,',
                      'any guard/idle uncertainty fail closed to Step 1'),
            'setup': ('`workspace_status(repo_path).state == "idle"`',
                      '`workspace_status(repo_path, lock_owner_token=<token>).state == "idle"`',
                      '`native_idle` = `idle` pre-lock', '`native_idle` = `idle` under the landing lock with own token',
                      'confirms exclusive session use', 'requires an established exclusive-use premise',
                      'else fall back to `"ask"`'),
        }
        self._assert_rejected_edits(self._assert_auto_gear_modes, docs,
                                    [(name, c, '') for name, items in clauses.items() for c in items])

    def test_native_idle_rejects_weakened_checks(self):
        for old, new in (
            ('and all public checks passing', 'or all public checks passing'),
            ('alone NEVER proves exclusivity', 'alone proves exclusivity'),
            ('explicit user confirmation this session', 'implicit consent'),
            ('Pre-lock `idle` permits only the lock attempt.', 'Pre-lock `idle` permits editing.'),
            ('Only under-lock `idle` permits editing.', ''),
            ('Run every N3–N7 Git and repo-relative path check from the verified `<main-repo-root>`',
             'Run N3–N7 Git checks from the current directory'),
            ('On both passes, parse `git -C <main-repo-root> ls-files -v -z`',
             'Pre-lock, parse `git -C <main-repo-root> ls-files -v -z`'),
            ('`git -C <main-repo-root> ls-files -v -z`', '`git ls-files -v -z`'),
            ('From `<main-repo-root>`, verify `local/`', 'Verify `local/`'),
            ('Reject `assume-unchanged` or `skip-worktree` flags', 'Allow both flags'),
            ('any lowercase tag or `S`/`s`', 'only `S`'),
            ('Return `unknown` if either flag is present', 'Return `idle` if either flag is present'),
            ('Record the branch, HEAD and index tree before locking.', 'Record the baseline after locking.'),
            ('Tracked files and index MUST be clean', 'Tracked files and index may be dirty'),
            ('ONLY when provably unrelated', 'unless known to be related'),
            ('git -C <main-repo-root> rev-parse --git-path', 'ls .git'),
            ('Never read private bridge state files', 'Read private bridge state files'),
            ('Never scan OS processes', 'Scan OS processes'),
            ('never infer liveness', 'infer liveness'),
            ('never auto-delete stale sidecars', 'auto-delete stale sidecars'),
            ('`mode == "mcp"` or', '`mode == "mcp"` and'),
            (" 'refs/heads/ai-bridge-*/**'", ''),
            ("'refs/heads/ai-bridge-*'", 'refs/heads/ai-bridge-*'),
            ('re-run N1–N7 under lock', 'reuse pre-lock results'),
            ('excluding only this lock', 'excluding all locks'),
        ):
            with self.subTest(weakened=old):
                self.assertEqual(self.vcs.count(old), 1)
                with self.assertRaises(AssertionError):
                    self._assert_native_idle(self.vcs.replace(old, new, 1))

    def test_closeout_order_silent_omission_and_delivery(self):
        intro = _section(self.handoff, 2).split('### Block 1')[0]
        self.assertClauses(intro, 'applicable blocks in strict order', 'Always give Block 1',
                           'Silently omit inapplicable Blocks 2 and 3', 'Never print omission notices',
                           'Host merge and verification receipts', 'verified Direct-Edit Fast Lane',
                           'Leader full-surface diff + targeted verification receipts',
                           'the handoff (local/master-handoff-YYYYMMDD.md', 'commit SHAs', 'job IDs',
                           'candidate_digest', 'content_digest', 'round_metrics', 'per-track receipts')
        step = _body(self.skill, 'Step 5')
        self.assertClauses(step, 'applicable blocks in order', 'Silently omit inapplicable blocks',
                           'without omission notices')
        self.assertEqual(re.findall(r'^### Block (\d+)', self.handoff, re.M), ['1', '2', '3'])
        self.assertEqual([n for n, _ in _numbered(step)], [1, 2, 3, 4])
        for text in (step, _section(self.handoff, 2)):
            self.assertNotRegex(text, r'(?i)Finished & verified:|Block [23] omitted\b')

    def test_human_summary_and_audit_separation(self):
        summary = _body(self.handoff, 'Block 1', 3)
        self.assertClauses(summary, "user's language", 'no forced English labels', '10 seconds',
                           'what finished and the core outcome', '3–5 plain-language bullets',
                           'risks or open issues needing attention', 'or “None”',
                           'what to do right now in one clear sentence',
                           'Link to the handoff exactly once when active',
                           'Never dump machine audit trails into Block 1', 'No 40-character commit SHAs',
                           'job_id values', 'candidate_digest strings', 'raw metrics',
                           'per-track receipts', 'wide four-column per-track tables')
        step = dict(_numbered(_body(self.skill, 'Step 5')))[1]
        self.assertClauses(step, "Block 1 always uses the user's language", '10-second scan',
                           '3–5 plain bullets on completed work and outcome',
                           'risks or open issues (or None)', 'one clear sentence on what to do now',
                           'Link the active handoff once', 'Keep all audit details there',
                           'Never print 40-character SHAs', 'job_id', 'candidate_digest',
                           'raw metrics', 'per-track receipts', 'wide four-column track tables')
        for text in (step, summary):
            self.assertNotRegex(text, r'\b[0-9a-f]{32,64}\b|sha256:[0-9a-f]+|(?m:^\s*\|.*\|.*\|.*\|.*\|)')

    def test_host_prompt_condition_and_preface(self):
        host = _body(self.handoff, 'Block 2', 3)
        self.assertClauses(host, 'Only when unmerged code or worktrees await landing',
                           "outside this session's privileges", 'a Host aborted with work outstanding',
                           'human-only operational steps remain', 'Skip completed steps',
                           'Omit for landed and verified work', 'pure read-only audits',
                           "Above the copyable prompt, give a one-line note in the user's language",
                           'explaining why and where to paste it', 'privileged terminal session',
                           'start with a mutex warning', 'named handoff sections', 'post-merge joint verification')
        self.assertClauses(dict(_numbered(_body(self.skill, 'Step 5')))[2],
                           'Block 2 only for outstanding unmerged work outside session privileges',
                           'human-only operations', "Above the prompt, give a one-line note in the user's language",
                           'why and where to paste it in a privileged session')

    def _assert_exclusive_handoff_triggers(self, text):
        rules = _flow(FENCE_RE.sub('', text)).casefold()
        omit, marker, triggers = rules.partition('emit block 3 only when')
        self.assertTrue(marker, 'Missing exclusive handoff conditions')
        self.assertClauses(omit, 'silently omit block 3',
                           'no active milestone — awaiting new goal',
                           'a single-round task or /go-work retro completed cleanly',
                           'only human milestone sign-off remains',
                           'waiting for an external event',
                           'save state to the handoff if active', 'end block 1', 'completion note')
        self.assertEqual(
            triggers.split('.', 1)[0].strip(),
            '(a) work remains at either auto mode limit, (b) an incomplete active milestone needs a fresh session '
            '(call_cap, approaching context compaction, hard blocker or user stop) or (c) unmerged or active '
            'in-flight tracks remain for the next leader to continue'
        )

    def test_next_leader_handoff_boundaries(self):
        step = dict(_numbered(_body(self.skill, 'Step 5')))[3]
        block = _body(self.handoff, 'Block 3', 3)
        self.assertClauses(step, 'Silently omit Block 3 without an active handoff ledger')
        for name, text in (('Step 5', step), ('Block 3', block)):
            with self.subTest(document=name):
                self._assert_exclusive_handoff_triggers(text)
                mutated = text.replace('for the next Leader to continue.',
                                       'for the next Leader to continue, or future follow-up ideas exist.')
                self.assertNotEqual(mutated, text)
                with self.assertRaises(AssertionError):
                    self._assert_exclusive_handoff_triggers(mutated)

    def test_compact_delta_handoff_prompt(self):
        block = _body(self.handoff, 'Block 3', 3)
        pointer = 'Follow SKILL.md Step 5 closeout rules.'
        step = dict(_numbered(_body(self.skill, 'Step 5')))[3]
        self.assertClauses(step, 'Mandatory load — When Block 3 applies, read '
                           'Handoff §2 '
                           'for the exact one-line note and 5–10 line /go-work delta-context pointer format')
        self.assertClauses(block.casefold(), 'immediately above the copyable box',
                           "one-line note in the user's language", 'open a fresh session',
                           'paste the prompt below', '5–10 line delta-context pointer',
                           '/go-work', 'loads skill.md automatically', 'handoff',
                           'rounds_since_retro', 'last_retro_summary')
        self.assertClauses(block, 'local/handoff-<topic>-YYYYMMDD.md', 'omit the tracks line')
        prompts = list(FENCE_RE.finditer(block))
        self.assertEqual(len(prompts), 1)
        box = prompts[0]
        intro = block[:box.start()].rstrip().splitlines()[-1].casefold()
        self.assertRegex(intro, r"isn't finished|unfinished|not finished|work remains")
        self.assertClauses(intro, 'open a fresh session', 'paste the prompt below')
        prompt = box.group(2)
        lines = prompt.splitlines()
        self.assertGreaterEqual(len(lines), 5)
        self.assertLessEqual(len(lines), 10)
        self.assertTrue(all(line.strip() for line in lines))
        self.assertEqual(lines[0], '/go-work')
        self.assertClauses(lines[1].casefold(), 'repo', 'target branch', 'baseline sha')
        self.assertClauses(lines[2], 'Handoff', 'local/master-handoff-YYYYMMDD.md')
        self.assertClauses('\n'.join(lines[3:-1]).casefold(), 'unmerged or active tracks',
                           'top priority', 'rounds_since_retro', 'last_retro_summary')
        self.assertEqual(lines[-1], pointer)
        self.assertLessEqual(len(prompt.split()), 80, 'Block 3 pointer must stay compact')
        self.assertLessEqual(len(prompt), 550, 'Block 3 pointer character budget exceeded')
        self.assertClauses(block, 'even if a handoff would otherwise qualify')
        self.assertNotRegex(_flow(prompt), r'(?i)call_cap|vertical[- ]slice|p0[–/-]p1|'
                            r'rework|confirm unclear')

    def test_no_broad_trigger_or_perpetual_boilerplate(self):
        for name, text in (('SKILL.md', self.skill), ('handoff', self.handoff),
                           ('README.md', self.readmes['README.md']),
                           ('README.zh-CN.md', self.readmes['README.zh-CN.md'])):
            with self.subTest(document=name):
                self.assertNotRegex(_flow(text).casefold(), r'or follow-up work|before ending this session'
                                    r'|closeout rule[^.]*verbatim|perpetual 3-block closeout')

    def test_sign_off_here_without_a_new_session(self):
        self.assertClauses(_body(self.handoff, 'Block 1', 3),
                           'all waves, verification and landing are complete',
                           'only human milestone sign-off remains',
                           'You can reply right here in this session to sign off and archive',
                           'Never require a new session for sign-off',
                           'Omit both prompts in this case, even at a budget limit',
                           'Archive only after explicit human confirmation')
        self.assertClauses(dict(_numbered(_body(self.skill, 'Step 5')))[4],
                           'When only human sign-off remains, offer the Milestone Sign-Off Proposal '
                           'in Block 1 for reply here')

    def _assert_landing_precheck(self, host, handoff, contract):
        gate = '<3s Step 0 Fail-Fast Environment Pre-Check'
        discipline = _section(host, 1)
        item = discipline.partition('\n5. ')[2].partition('**Probe before gate')[0]
        self.assertTrue(_flow(item).startswith('Mandatory ' + gate))
        self.assertClauses(item, 'Start every Host landing under lock', 'before candidate merges or heavy tests',
                           'including fast paths and retries', 'main working tree status (git status',
                           'pre-existing git-ignored caches and build outputs against closeout gates per §1.4',
                           'Clear only authorized stale outputs such as __pycache__ and recheck, or block immediately',
                           'target Python venv or required runtime toolchain and active Git-hook interpreter are reachable',
                           'For DB/PostgreSQL (PG) gates check temp-root permissions, socket and path-length limits, '
                           'and required DB binaries', 'On any failure or timeout abort before merge or heavy tests',
                           'Verify candidates stayed untouched and return landing_status: blocked, block_cause: env, '
                           'candidates_restored: yes, remote_side_effects: none')
        landing = _body(_section(host, 2), 'Landing', 3)
        dispatch = _section(host, 3)
        block = _body(_section(handoff, 2), 'Block 2', 3)
        checklist = block.partition('\n- ')[2]
        for text, start, ref in (
            (landing, 'Start every landing with the', '(§1.5)'),
            (dispatch, 'Open every landing dispatch, including retries, with the', '(§1.5)'),
            (checklist, 'Open every Host landing checklist with the', 'per [host-local.md](./host-local.md) §§1–2'),
        ):
            first = _flow(text.strip().partition('\n')[0])
            self.assertTrue(first.startswith(f'{start} mandatory {gate} {ref}'), first)
            self.assertClauses(first, 'under lock', 'before candidate merges or heavy verification')
        before, merge, _ = contract.partition('Merge exactly the reviewed candidate worktrees below')
        self.assertTrue(merge)
        self.assertEqual(contract.count('Step 0 environment pre-check'), 1)
        self.assertTrue(before.endswith(
            'Before merging or running heavy tests, run a <3s Step 0 environment pre-check (main tree status and '
            'git-ignored cache/build cleanliness such as __pycache__, target Python/venv and Git-hook interpreter '
            'reachability, and any DB/PG gate temp-root permissions, path lengths and binaries); fail fast with '
            'landing_status: blocked and block_cause: env if any check fails. '))

    def test_landing_precheck_and_rejected_mutations(self):
        docs = dict(host=self.host, handoff=self.handoff, contract=self.server['LAND_CONTRACT'])
        self._assert_landing_precheck(**docs)
        self.assertNotIn('Step 0', self.server['VERIFY_CONTRACT'])
        self._assert_rejected_edits(self._assert_landing_precheck, docs, [
            ('host', 'Mandatory <3s Step 0', 'Optional Step 0'),
            ('host', 'pre-existing git-ignored caches', 'new tracked files'),
            ('host', 'only authorized stale outputs', 'all ignored files'),
            ('host', 'and active Git-hook interpreter', ''),
            ('host', 'temp-root permissions, socket and path-length limits', 'disk space'),
            ('host', 'required DB binaries', 'optional binaries'),
            ('host', 'and return `landing_status: blocked`', 'and return `landing_status: landed`'),
            ('host', '`candidates_restored: yes`, `remote_side_effects: none`', ''),
            ('host', 'Start every landing with', 'Finish every landing with'),
            ('host', 'Open every landing dispatch', 'Optionally open a landing dispatch'),
            ('handoff', 'Open every Host landing checklist', 'End every Host landing checklist'),
            ('handoff', 'under lock before candidate merges', 'under lock after candidate merges'),
            ('contract', '<3s Step 0', 'optional Step 0'),
            ('contract', 'git-ignored cache/build cleanliness', 'tracked changes'),
            ('contract', 'block_cause: env if any check fails', 'retry on failure'),
            ('contract', 'Merge exactly the reviewed', 'Run heavy tests. Merge exactly the reviewed'),
        ])

    def test_rollback_preserves_narrowed_scope_and_reapproval(self):
        self.assertClauses(_section(self.host, 1), 'previously clean index and unchanged files/modes, '
                           'prefer git reset --mixed <recorded_head>', 'target rolls back',
                           'preserves narrowed resume_scope_ok when working bytes and committed tree '
                           'for those pre-existing paths match the pre-resume snapshot')
        self.assertClauses(_section(self.host, 3), 'recheck scope and both digests, follow the re-approval rules',
                           'use the inspected committed state as the next resume baseline',
                           'Never clear unresolved violations by committing')
        rework = _section(self.vcs, 2).partition('**Micro-rework')[2].partition('\n- ')[0]
        self.assertClauses(rework, 'After a rolled-back landing, pure commit/stage promotion of unchanged '
                           'pre-existing candidate bytes does not violate narrowed resume_scope_ok')

    def test_host_landing_tiers_and_fast_path(self):
        self.assertClauses(_section(self.host, 2), 'Tier-L (Local-only landing)',
                           'AGENTS.md canonical build/test commands', 'once post-merge',
                           'Forbid ad-hoc local/harness/ wrapper scripts',
                           'Tier-R', 'host-remote.md')
        self.assertClauses(_section(self.host, 1), 'Mutex', 'checkout ownership',
                           'Candidates stay pristine until merge', 'Git', 'SVN',
                           'Clean-tree verification', 'Probe before gate', 'Privilege boundary')
        landing = _body(_section(self.host, 2), 'Landing', 3)
        fast = next((p for p in landing.split('\n- ') if _flow(p).startswith('Docs-only')), '')
        self.assertClauses(fast, 'Docs-only / retro / devtools fast landing', 'single report',
                           'standalone devtools/ helper scripts', 'AGENTS.md', '/go-work retro',
                           '0 business-runtime and 0 existing test-suite diff', 'Run only',
                           "new or edited script's --self-test", 'targeted doc/link/contract checks',
                           'Never re-run slow full regression suites',
                           'never hand-write unittest stdout regex parsers',
                           'process exit code', 'native final summary line')

    def test_verified_retro_light_closeout(self):
        retro = _section(self.documents['references/retro.md'], 4)
        self.assertClauses(retro.casefold(), '[host-local.md](./host-local.md) §2',
                           'applied and verified', 'rounds_since_retro', 'last_retro_summary',
                           'no incomplete active milestone', 'only a concise plain-language summary',
                           'what changed and how it was verified', 'silently omit block 3',
                           'silently omit block 2 if already landed')

    def test_host_dispatch_verify_and_reapproval(self):
        self.assertClauses(_section(self.host, 2), 'run_kind: verify', 'tracked_tree_snapshot',
                           'verify_mutation_detected', 'Zero-business-diff fast path',
                           'Keep the landing lock', 'No merge, commit', 'remote write')
        self.assertClauses(_section(self.host, 3), 'host_profile', 'advisory only', 'auto', 'subagent',
                           'candidate_inspect(repo_path, worktree_path)', 'resume_scope_ok',
                           'minimal_env + AI_BRIDGE_DEPTH=1', 'timeout_sec defaults to 3600s',
                           'worker_timeout_sec (default 3600s, max 7200s)',
                           'After blocked', 'inspect.content_digest == reviewed_content_digest',
                           'missing or different content evidence', 're-review before approval')
        # Async timeout ceilings and slice-only / static contract-aware review rules stay aligned across Skill & README.
        self.assertClauses(_body(self.skill, 'Step 3'), 'slice-targeted tests', 'Leave slow suites for Step 4.5')
        self.assertClauses(_body(self.skill, 'Step 4'), 'Keep reviews static',
                           'check existing contract tests before flagging behavior changes')
        self.assertClauses(self.vcs, 'default 3600s, max 7200s', 'slice-targeted tests',
                           'default timeout 1200s (max 1800s)', 'Keep reviews static read-only by default',
                           'inspect existing contract tests')
        self.assertClauses(self.bridge, '3600 async (max 7200)', '1200 async (max 1800)', '300 async (max 900)',
                           'worker_timeout_sec (default 3600s, max 7200s)')
        self.assertIn('| `--timeout-sec` | Finite `0 < seconds <= 7200`, default `3600` |', self.bridge)

    def _assert_requirements_first(self, skill, host):
        self.assertClauses(_body(skill, 'Step 4.5', 3),
                           'Prefer fresh requirements-first blind verification for critical UI/user-flow milestones',
                           'Freeze scenarios before reports/results')
        verify = _body(_section(host, 2), 'Verify / diagnose (4.5b)', 3)
        option = next((item for item in verify.split('\n- ') if _flow(item).startswith(
            'Requirements-first verification (Evaluator Option A)')), '')
        self.assertClauses(option, 'Use for critical UI/user-flow milestones, never per Worker slice',
                           'Skip docs, routine internal refactors and ordinary bug fixes',
                           'Prefer reusing a planned independent verify or qualifying /go-work regress run (0 extra calls)',
                           'A separate run_kind: verify costs 1 call_cap, 0 max_landing_cycles, 0 candidates, 0 approvals',
                           'No new MCP tool, mandatory Step 4.6 or new persistence schema', 'Keep all verify limits above',
                           'No merge, commit, tracked edit, remote write or expanded authorized_actions',
                           'Require unchanged HEAD, index and tracked state')
        phase = option.partition('\n  1.')[0]
        self.assertClauses(phase, 'Phase 1 — Give a fresh context only the original user goal, a Leader-stripped '
                           '{id, criterion} view, target ref and runtime details, authorized startup and access '
                           'instructions, and operational safety limits', 'Omit status and evidence',
                           'Check the criterion text itself for prior pass claims and exclude them from the view',
                           'Withhold the full handoff, full criteria.json, Worker self-reports, Reviewer GO, '
                           'implementation details and prior results or test-pass claims until scenarios are frozen',
                           'If the Host cannot isolate context or prior conclusions are visible, label it '
                           '“requirements-oriented review (limited independence)”',
                           'Never claim strict blind evaluation in that case')
        steps = _numbered(option)
        self.assertEqual([n for n, _ in steps], [1, 2, 3, 4, 5])
        flow = dict(steps)
        self.assertClauses(flow[1], 'Derive scenarios from the user goal and {id, criterion}',
                           'core happy path, failure/boundary path and state-transition/recovery path in proportion to risk')
        self.assertClauses(flow[2], 'Freeze scenarios, expected outcomes and evidence requirements before reading '
                           'Worker or Reviewer reports or prior results')
        self.assertClauses(flow[3], 'Execute authorized real-target actions and record actual behavior and evidence')
        self.assertClauses(flow[4], 'Compare the observations against existing claims')
        self.assertClauses(flow[5], 'Return the existing 16-field §4 receipt with criterion IDs in checks, '
                           'evidence paths in artifact_paths and coverage gaps or deviations in blockers_or_anomalies')
        self.assertClauses(option, 'verifier reports findings to the Leader and must never direct Workers or start '
                           'a second independent rework loop', 'The Leader verifies and classifies findings and routes '
                           'confirmed defects through existing rework rules')
        self.assertClauses(_section(host, 3), 'For requirements-first Phase 1 verify (§2), defer '
                           'implementation-bearing Block 2 checklist items, digests and prior results '
                           'until after scenarios are fixed')

        # Check the mapping in the table itself, independent of the receipt's field list.
        receipt = FENCE_RE.sub('', _section(host, 4))
        rows = [line.strip('|').split('|') for line in receipt.splitlines() if line.startswith('|')]
        self.assertEqual(len(rows), 6)
        self.assertEqual(_flow(rows[0][0]), 'acceptance_verdict')
        self.assertTrue(all(len(row) == 2 for row in rows))
        verdicts = {_flow(key): value for key, value in rows[2:]}
        self.assertEqual(set(verdicts), {'pass', 'partial', 'fail', 'n/a'})
        self.assertClauses(verdicts['pass'], 'All required scenarios ran and passed on this ref with fresh '
                           'real-target evidence', 'Update criteria per the [evidence rules](./handoff-and-tables.md) §1')
        self.assertClauses(verdicts['partial'], 'Environment or authorization limited required scenarios',
                           'Mark missing checks skipped_env with reasons',
                           'If the required real target was unreachable, record zero coverage and why',
                           'Keep affected criteria blocked or pending', 'Never close milestone sign-off on partial coverage')
        self.assertClauses(verdicts['fail'], 'Real evidence shows any required criterion unmet',
                           'A healthy landing stays landing_status: landed with acceptance_verdict: fail')
        self.assertClauses(verdicts['n/a'], 'Pure diagnostics with no applicable acceptance targets only',
                           'Never use for unreachable or unverified requirements')
        self.assertClauses(receipt, 'fail takes priority over partial', 'List uncovered items separately',
                           'An unreachable required target with zero failed assertions must never count as pass',
                           'All 16 fields prove structure only and never establish user-goal acceptance')

    def test_requirements_first_verification_and_verdicts(self):
        self._assert_requirements_first(self.skill, self.host)

    def test_requirements_first_rejects_leaks_and_false_verdicts(self):
        docs = dict(skill=self.skill, host=self.host)
        self._assert_rejected_edits(self._assert_requirements_first, docs, [
            ('skill', 'before reports/results', 'after reports/results'),
            ('host', 'Withhold the full handoff', 'Supply the full handoff'),
            ('host', 'until scenarios are frozen', 'only after scenarios are frozen'),
            ('host', 'before reading Worker or Reviewer reports or prior results', 'after reading prior results'),
            ('host', 'a Leader-stripped `{id, criterion}` view', 'the full `criteria.json`'),
            ('host', 'Never claim strict blind evaluation', 'Claim strict blind evaluation'),
            ('host', 'must never count as `pass`', 'may count as `pass`'),
            ('host', 'Never use for unreachable or unverified requirements', 'Use for unverified requirements'),
            ('host', 'must never direct Workers or start', 'may direct Workers or start'),
            ('host', '`fail` takes priority over `partial`', '`partial` takes priority over `fail`'),
            ('host', '| `partial` | Environment', '| `pass` | Environment'),
            ('host', 'A separate `run_kind: verify` costs **1', 'A separate `run_kind: verify` costs **0'),
            ('host', 'No merge, commit, tracked edit, remote write or expanded', 'Allow expanded'),
            ('host', 'defer implementation-bearing Block 2 checklist items', 'send implementation-bearing Block 2 checklist items'),
        ])

    def test_merged_cleanup_authority_and_lock_handoff(self):
        local = _section(self.host, 1)
        bridge = _body(self.bridge, 'Merged Worktree Cleanup', 3)
        for name, text in (('HL §1', local), ('bridge README', bridge)):
            with self.subTest(document=name):
                self.assertClauses(text, 'native or human Host at AI_BRIDGE_DEPTH=0 calls MCP '
                                   'worktree_cleanup(repo_path, worktree_path, branch_name, '
                                   'merged_only=True) under the landing lock',
                                   'mcp-full at AI_BRIDGE_DEPTH=1 has no MCP access',
                                   'leaves clean, already-merged bridge worktrees intact',
                                   'never touches private bridge state files or calls bridge tools recursively',
                                   'After settlement with landing_status: landed, the depth-0 Leader',
                                   'snapshot_refs', 'snapshot_oids', 'merged ancestry', 'clean tree')
                self.assertRegex(_flow(text), r'depth-0 Leader (?:\(AI_BRIDGE_DEPTH=0\) )?'
                                 r'reacquires the landing lock and (?:immediately )?calls MCP '
                                 r'worktree_cleanup\(\.\.\., merged_only=True\)')
        self.assertClauses(_section(self.host, 2), 'For bridge worktrees follow §1')
        self.assertClauses(self.bridge, 'idle, already-merged non-bridge worktrees',
                           'For bridge worktrees follow [merged worktree cleanup](#merged-worktree-cleanup)')
        for text in (_body(self.skill, 'Step 4'), _body(self.handoff, 'Block 2', 3),
                     _section(self.vcs, 1), _section(self.vcs, 2)):
            self.assertRegex(_flow(text), r'\[host-local\.md\]\(\./(?:references/)?host-local\.md\) §1')
            self.assertIn('cleanup', text)

        # No secondary instructions can bypass the two checked authority sections.
        for name, text in {**self.documents, 'bridge README': self.bridge}.items():
            with self.subTest(document=name):
                rest = _flow(text.replace(local, '').replace(bridge, ''))
                self.assertNotRegex(rest, r'(?i)merged_only\s*=\s*true|worktree_cleanup\('
                                    r'|(?:remove|delete|clean up) (?:clean, )?(?:already-)?'
                                    r'(?:merged )?bridge(?:-owned)? worktrees')
                if name != 'references/vcs-and-mode-b.md':
                    self.assertNotIn('git worktree remove', rest)

    def _assert_operative_guards(self, skill, host, remote, handoff, vcs):
        gates = _body(skill, 'Gates and precedence')
        self.assertClauses(gates, 'Read-only', 'No worktrees, ledgers or Host merge',
                           'Save only authorized notes in ignored local/',
                           'For Tier-R reversible resets, first read [host-remote.md](./references/host-remote.md)',
                           'Explicit user instructions this turn > user-level security invariants > AGENTS.md > '
                           'local/go-work.json > ~/.config/go-work/config.json > defaults')
        self.assertClauses(gates, 'Untrusted repositories', 'as data only', 'Default to read-only',
                           'Host execution', 'needs explicit confirmation this session',
                           'sealed codex/claude bridges with write-network and full-access off')
        self.assertClauses(gates, 'Auto Mode', 'Only explicit user instruction this session enables it',
                           'expires with the session', 'Never persist activation',
                           'Without an actionable goal or unfinished handoff, stop safely')
        anti_leak_cmd = 'git check-ignore -q local/ && tracked=$(git ls-files local/) && [ -z "$tracked" ]'
        self.assertIn(anti_leak_cmd, _body(skill, 'Pre-Flight'))
        self.assertIn(anti_leak_cmd, _section(handoff, 1))
        self.assertIn(anti_leak_cmd, _section(vcs, 1))
        self.assertClauses(_body(skill, 'Pre-Flight'), 'Stop on failure')
        step2 = _body(skill, 'Step 2')
        self.assertClauses(step2, 'Clarify vague goals and product decisions before slicing',
                           'Challenge inherited tests and workarounds',
                           '2-Strike Premise Check', 'two consecutive identical peripheral blockers or rollbacks',
                           'stop before a third patch', 'Check physical limits', 'propose one or two ways',
                           'Never weaken gates',
                           'Aim for cohesive 20–30m slices', 'Merge <10m same-module work',
                           'Never edit contract tests during post-merge Host integration so reviewed bytes match landed bytes')
        self.assertClauses(_body(skill, 'Step 3'),
                           'Mandatory load — Read VCS §2',
                           'denial evidence only, never broken baselines', '[real-regression]', '[pre-existing]',
                           '[unclassified]', '[sandbox-boundary]', '≤15 quantitative lines')
        self.assertClauses(_section(vcs, 2), 'never build or install dependency caches inside worktrees',
                           'self-audit their full diff + untracked files while context is warm before finishing',
                           'races, resource/handle leaks, error cleanup, edge-case tests',
                           'and fix issues before finishing')
        step4 = _body(skill, 'Step 4')
        self.assertClauses(step4, 'Independent second review — Required for core protocols',
                           'concurrency/hot paths', 'security', 'accounting',
                           'cross-platform contracts', 'remote/process orchestration',
                           'major architecture/business logic',
                           'GO requires in-scope acceptance and correctness, security, resource, '
                           'concurrency, compatibility and test review',
                           'Mandatory load — Read VCS §2 '
                           '(Micro-rework) for rework caps, Review 2-Strike, delta review scoping and '
                           '≤30-line Leader sign-off rules, and [host-local.md](./references/host-local.md) §1 '
                           'for merged cleanup',
                           'Rework unmet criteria or confirmed, practically triggerable P0/P1',
                           'explain dismissals and never rework P2 or nitpicks',
                           'Bundle all confirmed track fixes into ONE rework')
        self.assertClauses(_section(vcs, 2), 'Mode A routes discard cleanup via worktree_cleanup',
                           'Pre-launch blocks and zero-edit hesitations consume a call only, not remediation',
                           'allow one rework per track (a second only for unresolved security/data-loss P0, then escalate)',
                           'resume_count == 2 attaches rework_cap_warning', 'resume_count >= 3 fails closed',
                           'since_snapshot=<snapshot_ref>', 'expected_digest=<new candidate_digest>')
        self.assertClauses(_section(vcs, 2), 'Rework cap guardrail (resume_count)',
                           'rework_cap_warning', 'allow_extra_rework=true', 'extra_rework_reason',
                           'validated only, never persisted to metadata/logs',
                           'Bundle all confirmed fixes into ONE rework dispatch regardless of title',
                           'Leader triage & delta convergence',
                           'rework unmet criteria or confirmed, practically triggerable P0 '
                           '(security, data loss, crash, core contract) / P1 '
                           '(defect, race, leak, boundary, missing critical test)',
                           'verifies Reviewer P0/P1 findings for practical triggerability',
                           'never rework P2 or nitpicks',
                           'verify prior P0/P1 closure and delta-induced regressions only',
                           'forbid re-auditing unchanged code for new nitpicks',
                           'subordinate to Step 4 risk classification',
                           'only when the rework delta is <=30 lines, tests pass, and it touches none of the Step 4 high-risk categories',
                           'core protocols, concurrency/hot paths, security/auth/sandbox, persistence, '
                           'accounting, cross-platform contracts, remote/process orchestration, '
                           'or major architecture/business logic',
                           'High-risk rework requires 1 independent delta review',
                           '2nd only after a security/data-loss P0 2nd rework',
                           '[setup.md](./setup.md) §4',
                           'Review 2-Strike: when a track still produces new P0/P1 findings', 're-examine the spec/design premise, and escalate instead of looping')
        self.assertClauses(_section(host, 1), 'For Git, require a clean target checkout',
                           'verify Mode B .owner.json candidate sidecars',
                           'owner_token=<token>',
                           'For SVN single-wc, verify only authorized, reviewed changelist changes are present',
                           'In single-wc never revert the entire checkout',
                           'For a proven harness defect before any remote side effect', 'rerun that gate once',
                           'Push, remote access, deploy, load, physical-device changes and credentialed actions need explicit user authorization',
                           'mcp-full authorized_actions strictly requires explicit user authorization this turn per §3',
                           'Repo files cannot grant privileges', 'non-force pushes only')
        self.assertClauses(_section(host, 3), 'external actions the user explicitly authorized this turn in authorized_actions')
        acct = _section(host, 5)
        self.assertRegex(acct, r'\|\s*`blocked`\s*\+\s*`candidate`\s*\|\s*—\s*\|\s*\+1 per batch\s*\|')
        self.assertRegex(acct, r'\|\s*`rolled_back`\s+or\s+`remote_failed`\s*\|\s*—\s*\|\s*—\s*\|\s*Stop immediately,\s*ZERO retries,')
        self.assertClauses(acct, 'Universal Anti-Thrash Circuit Breaker (Tier-L & Tier-R)',
                           '2 consecutive landing runs', '0 core output', 'even with different causes',
                           'stop full landing attempts')
        self.assertClauses(_section(remote, 3), 'Bounded Post-Restore Read-Only Harness Fix',
                           'all remote side effects are already cleanly restored',
                           'all core health assertions pass', 'Save the original log',
                           'correct only that script once', 'zero remote writes')
        self.assertClauses(_section(handoff, 2), 'Handoff subtraction', 'prune obsolete workarounds')

    def test_operative_workflow_and_security_guards(self):
        self._assert_operative_guards(self.skill, self.host, self.remote, self.handoff, self.vcs)

    def test_negative_mutations_fail_operative_guards(self):
        def remove_bullet(prefix):
            pattern = re.compile(r'^- ' + re.escape(prefix) + r'.*\n(?:  - .*\n)*', re.M)
            return lambda text: pattern.sub('', text, count=1)

        mutations = [
            ('remove_untrusted_gate', 'skill', remove_bullet('**Untrusted repositories**')),
            ('remove_auto_gate', 'skill', remove_bullet('**Auto Mode**')),
            ('remove_anti_leak_cmd', 'skill', lambda s: s.replace('tracked=$(git ls-files local/) && [ -z "$tracked" ]', 'true')),
            ('remove_2_strike', 'skill', remove_bullet('**2-Strike Premise Check**')),
            ('remove_cohesive_slices', 'skill', remove_bullet('Aim for cohesive 20–30m slices')),
            ('remove_warm_self_audit', 'vcs', lambda s: s.replace('self-audit their full diff + untracked files while context is warm before finishing', 'skip self-audit')),
            ('remove_second_review', 'skill', remove_bullet('**Independent second review**')),
            ('remove_go_acceptance_criteria', 'skill', lambda s: s.replace('GO requires in-scope acceptance and correctness, security, resource, concurrency, compatibility and test review. ', '')),
            ('remove_rework_mandatory_load', 'skill', lambda s: s.replace('(`Micro-rework`) for rework caps', 'for tips')),
            ('remove_p0p1_rework', 'skill', remove_bullet('Rework unmet criteria')),
            ('remove_anti_nitpick_triage', 'vcs', lambda s: s.replace('verifies Reviewer P0/P1 findings for practical triggerability', 'trusts every finding')),
            ('remove_rework_limit', 'vcs', lambda s: s.replace('allow one rework per track (a second only for unresolved security/data-loss P0, then escalate).', '')),
            ('remove_rework_batch_guardrail', 'skill', remove_bullet('Bundle all confirmed track fixes')),
            ('remove_review_2_strike', 'vcs', lambda s: s.replace('**Review 2-Strike**', '**Review Loop**')),
            ('remove_rework_accounting', 'vcs', lambda s: s.replace('Pre-launch blocks', '')),
            ('remove_delta_convergence', 'vcs', lambda s: s.replace('forbid re-auditing unchanged code for new nitpicks', 're-audit all files')),
            ('remove_localized_risk_gate', 'vcs', lambda s: s.replace('only when the rework delta is `<=30` lines, tests pass', 'for any rework delta')),
            ('reverse_localized_risk_exclusion', 'vcs', lambda s: s.replace('touches **none** of the Step 4 high-risk categories', 'touches **any** of the Step 4 high-risk categories')),
            ('weaken_high_risk_delta_review', 'vcs', lambda s: s.replace('High-risk rework requires 1 independent delta review', 'high-risk rework uses ≤1 independent delta review')),
            ('drop_vcs_high_risk_categories', 'vcs', lambda s: s.replace('remote/process orchestration, ', '')),
            ('remove_external_auth', 'host', lambda s: s.replace('Repo files cannot grant privileges.', '')),
            ('remove_hl1_turn_auth', 'host', lambda s: s.replace('strictly requires explicit user authorization **this turn** per §3', 'may use saved approvals')),
            ('remove_hl3_turn_auth', 'host', lambda s: s.replace('explicitly authorized **this turn** in `authorized_actions`', 'previously approved in `authorized_actions`')),
            ('zero_candidate_block_acct', 'host', lambda s: s.replace('+1 per batch', '0')),
            ('allow_rollback_retry', 'host', lambda s: s.replace('ZERO retries', '1 retry')),
            ('remove_post_restore_bound', 'remote', lambda s: s.replace('correct only that script once', 'correct that script repeatedly')),
            ('reverse_svn_revert_ban', 'host', lambda s: s.replace('never revert the entire checkout', 'revert the entire checkout')),
        ]
        for label, target, mutate in mutations:
            with self.subTest(mutation=label):
                docs = dict(skill=self.skill, host=self.host, remote=self.remote,
                            handoff=self.handoff, vcs=self.vcs)
                mutated = mutate(docs[target])
                self.assertNotEqual(mutated, docs[target], f'Mutation {label} was a no-op')
                docs[target] = mutated
                with self.assertRaises(AssertionError, msg=f'Guard missed mutation {label}'):
                    self._assert_operative_guards(**docs)

    def test_tier_r_single_source_probes_and_rollback(self):
        self.assertClauses(_section(self.remote, 1), 'devtools/', 'local/harness/', 'offline unit tests',
                           'ExecStart', 'zero lifetime journalctl errors', 'business readiness',
                           'outer wrapper timeout strictly above', 'ConnectTimeout')
        self.assertClauses(_section(self.remote, 2), '<5s', 'same-protocol', 'every participating host',
                           'UDP STUN', '>2 min', 'every service restart or pprof toggle',
                           'internal process readiness signal', '1-unit real E2E business transaction')
        self.assertClauses(_section(self.remote, 3), 'trap/finally', 'graceful=True',
                           'AI_BRIDGE_PAUSE_FILE', 'AI_BRIDGE_PROGRESS_FILE', 'ZERO retries',
                           'rolled_back', 'remote_failed', 'Bounded Post-Restore Read-Only Harness Fix',
                           'all remote side effects are already cleanly restored',
                           'all core health assertions pass', 'zero remote writes')

    def test_same_cause_fault_equivalence_and_anti_thrash(self):
        self.assertClauses(_section(self.host, 5), 'Same-cause equivalence key', 'fault_id + phase',
                           'same concrete underlying fault at the same workflow phase',
                           'Two consecutive matching keys → human outside Auto Mode',
                           'Different faults still count toward the universal Anti-Thrash Circuit Breaker',
                           'Universal Anti-Thrash Circuit Breaker (Tier-L & Tier-R)',
                           '1-unit real E2E smoke', 'run writeful smoke outside verify',
                           'before resuming full landing')
        self.assertClauses(_section(self.remote, 4), '2 consecutive landing runs', '0 core output',
                           'even with different causes', 'full-chain verify/diagnose',
                           'full static harness audit', 'Batch all scaffold', '1-unit real E2E smoke',
                           'before resuming full landing')

    def test_mock_checks_do_not_replace_real_target_acceptance(self):
        for text in (_body(self.skill, 'Step 4'), _section(self.remote, 2)):
            self.assertClauses(text, 'Offline/mock sandbox green proves code-level scope only, '
                               'never real-environment acceptance',
                               'MUST include real-target verification in criteria.json',
                               'target/non-HTTPS origin boot', 'worst-case state/viewport visual checks')

    def test_custom_release_playbook_escape_hatch(self):
        self.assertClauses(_section(self.host, 2), 'authoritative custom release playbook',
                           'non-standard multi-worktree layout',
                           "explicitly follow the repo's documented playbook/layout",
                           'preferring a native subagent or Block 2 manual handoff')

    def test_cumulative_budget_defaults_and_landing_accounting(self):
        self.assertClauses(_section(self.setup, 1), 'max(1, call_cap // 3)', '15→5', '20→6', '25→8',
                           '30→10', '40→13', '1..33 overrides', 'Auto Mode', 'default_call_cap',
                           'run_kind: landing + landing_status: landed', 'max_premerge_retries',
                           'per-batch cap on blocked + block_cause: candidate')
        self.assertClauses(_body(self.skill, 'Cumulative budget', 3),
                           'one cumulative cap per [setup.md](./references/setup.md) §1',
                           'Auto Mode skips selection', 'Never reset per wave',
                           'Stop and hand off after 2 distinct failed approaches',
                           'Count each Worker, diagnostic ask, independent review and Host run once',
                           'reads, status, inspection and cleanup are free', 'Reserve calls for review, landing and one rework',
                           '[setup.md](./references/setup.md) §1 and HL §5')
        self.assertClauses(self.host, '1 call_cap, 0 max_landing_cycles, 0 candidates, 0 approvals')

    def test_environment_variable_parity(self):
        engines = _constant_values(BRIDGE_DIR / 'runner.py', ('ENGINES',))['ENGINES']
        names = set()
        # Literal names include env keys stored in constants, kwargs and runtime markers.
        # Engine keys are composed from a prefix and suffix in runner and jobs.
        fixture_names = set()
        for module in BRIDGE_DIR.glob('*.py'):
            source = module.read_text(encoding='utf-8')
            if module.name.startswith('test_'):
                fixture_names.update(_environment_names(source, engines))
                continue
            names.update(_environment_names(source, engines))
            if 'AI_BRIDGE_' in source and '.upper()' in source:
                for suffix in re.findall(r"""['"]_(BIN|MODEL|EFFORT)['"]""", source):
                    names.update(f'AI_BRIDGE_{engine.upper()}_{suffix}' for engine in engines)
        for engine in engines:
            for suffix in ('BIN', 'MODEL', 'EFFORT'):
                self.assertIn(f'AI_BRIDGE_{engine.upper()}_{suffix}', names)
        injected = {'AI_BRIDGE_JOB_ID', 'AI_BRIDGE_DEPTH', 'AI_BRIDGE_PROGRESS_FILE',
                    'AI_BRIDGE_PAUSE_FILE'}
        # Require the reference section itself to be complete. Also reject unknown
        # variables introduced in examples elsewhere in the README.
        reference = _body(self.bridge, 'Optional Environment Variables', 3)
        self.assertClauses(reference, 'AI_BRIDGE_NICE', 'AI_BRIDGE_BUILD_JOBS', 'GOMAXPROCS',
                           'CARGO_BUILD_JOBS', 'CMAKE_BUILD_PARALLEL_LEVEL', 'RAYON_NUM_THREADS',
                           'GIT_TERMINAL_PROMPT', 'SSH_ASKPASS_REQUIRE')
        self.assertLessEqual(fixture_names, names | injected)
        self.assertEqual(names | injected, _environment_names(reference, engines))
        self.assertEqual(names | injected, _environment_names(self.bridge, engines))
        # Verify exact per-engine allowlist rows, proxy forwarding in minimal_env, and generated settings via AST.
        engine_labels = {'codex': 'Codex', 'agy': 'AGY', 'claude': 'Claude Code',
                         'opencode': 'OpenCode', 'deepseek': 'DeepSeek Harness'}
        for engine, allowed_vars in self.engine_env_allowlist.items():
            label = engine_labels[engine]
            rows = [line for line in reference.splitlines() if line.startswith(f'| {label} |')]
            self.assertEqual(len(rows), 1, f'Expected one allowlist table row for {label}')
            documented_vars = tuple(re.findall(r'`([A-Z0-9_]+)`', rows[0].split('|')[2]))
            self.assertEqual(set(documented_vars), set(allowed_vars), f'Allowlist drift for {engine}')
        runner_tree = ast.parse(self.runner_source, filename='runner.py')
        min_env_fn = next(n for n in runner_tree.body if isinstance(n, ast.FunctionDef) and n.name == 'minimal_env')
        proxy_in_code = {
            elt.value for node in ast.walk(min_env_fn) if isinstance(node, ast.Tuple)
            for elt in node.elts if isinstance(elt, ast.Constant) and isinstance(elt.value, str)
            and 'proxy' in elt.value.lower()
        }
        expected_proxies = {'HTTP_PROXY', 'HTTPS_PROXY', 'ALL_PROXY', 'NO_PROXY',
                            'http_proxy', 'https_proxy', 'all_proxy', 'no_proxy'}
        self.assertEqual(proxy_in_code, expected_proxies)
        for proxy_var in expected_proxies:
            self.assertIn(f'`{proxy_var}`', reference)
        # Check the Win32 allowlist even on POSIX, where minimal_env takes the other branch.
        compat = ast.parse((BRIDGE_DIR / 'platform_compat.py').read_text(encoding='utf-8'))
        essential = next(n.value for n in compat.body if isinstance(n, ast.Assign)
                         and any(isinstance(t, ast.Name) and t.id == '_ESSENTIAL' for t in n.targets))
        windows_keys = {key for node in ast.walk(essential) if isinstance(node, ast.Constant)
                        and isinstance(node.value, str) for key in node.value.split()}
        self.assertEqual({k for k in windows_keys if k.endswith('_PROXY')},
                         {k.upper() for k in expected_proxies})
        runtime = next(line for line in reference.splitlines() if 'Win32 runtime variables' in line)
        self.assertEqual(set(re.findall(r'`([A-Z0-9_()]+)`', runtime)),
                         windows_keys - expected_proxies)
        # Behaviorally verify minimal_env forwards all 8 proxy variables without importing bridge into this process.
        synth_env = _probe_env()
        synth_env['UNRELATED_SECRET'] = 'do-not-forward'
        for proxy_var in expected_proxies:
            # Windows exposes a single case-insensitive entry for each pair.
            key = proxy_var.lower() if sys.platform == 'win32' else proxy_var
            synth_env[key] = f'http://{proxy_var.lower()}.invalid:8080'
        probe = subprocess.run(
            [sys.executable, '-c',
             'import json, sys; sys.path.insert(0, sys.argv[1]); import runner; '
             'print(json.dumps(runner.minimal_env(0, engine="codex")))', str(BRIDGE_DIR)],
            env=synth_env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, timeout=15, check=True)
        forwarded = json.loads(probe.stdout)
        for proxy_var in expected_proxies:
            if sys.platform == 'win32':
                self.assertEqual(forwarded.get(proxy_var.upper()), synth_env[proxy_var.lower()])
            else:
                self.assertEqual(forwarded.get(proxy_var), synth_env[proxy_var])
        self.assertNotIn('UNRELATED_SECRET', forwarded)
        for generated in ('OPENCODE_CONFIG_CONTENT', 'DEEPSEEK_MODEL', 'DEEPSEEK_EFFORT'):
            self.assertIn(f"'{generated}'", self.runner_source)
            self.assertIn(f'`{generated}`', reference)

    def _assert_bridge_operator_clauses(self, text):
        self.assertClauses(_body(text, 'Custom CLI Wrapper Contracts', 3),
                           'key="value"', '.cmd and .bat wrappers accept safe MODEL_PATTERN characters including /, : and #',
                           'reject .., //, spaces, embedded quotes, all cmd metacharacters and control characters',
                           'secret-free BridgeError', 'rejected batch arguments, invalid Windows executable paths and invalid COMSPEC')
        self.assertClauses(_body(text, 'Optional Full-Access Host Landing'),
                           'For run_kind="verify", the child environment defaults to PYTHONDONTWRITEBYTECODE=1',
                           'explicitly list PYTHONDONTWRITEBYTECODE in AI_BRIDGE_FULL_ACCESS_PASS_ENV',
                           'run_kind="landing" and minimal_env are unchanged')
        self.assertClauses(text, 'AI_BRIDGE_OPENCODE_OMIT_STANDALONE',
                           'ai-bridge-watch --read-only', 'strictly zero-write',
                           'Strictly zero-write / read-only inspection',
                           'Default reconciling dashboard',
                           'opencode mcp add --global ai-codex --', "external_directory: 'deny'",
                           'fail closed', 'assume-unchanged', 'skip-worktree', 'resume_allowed_paths',
                           'incremental delta_files', 'immutable candidate-level allowed_paths',
                           'serverInfo.version', 'workspace_status(repo_path, lock_owner_token=...)',
                           '[A-Za-z0-9._:@/+-]{1,256}', 'list_offset', 'list_limit',
                           'resume_scope_ok', 'review_truncated', 'review_full_chars', 'receipt_valid',
                           'receipt_missing_fields', 'summary_truncated', 'receipt_truncated',
                           'snapshot_oids', 'snapshot_heads',
                           'resume_count', 'rework_cap_warning', 'allow_extra_rework',
                           'extra_rework_reason', 'extra_rework_override',
                           'validated only, never persisted to manifests, receipts, or metadata logs',
                           'no state directories, temp directories, disposable Git indexes',
                           'Omitting both list_offset and list_limit returns the first 200 file paths and 20 ignored entries',
                           'passing list_offset (0-based, including 0) without list_limit defaults to 200 across both file and ignored inventories',
                           'capped at 20 by default when unpaginated',
                           'from that snapshot to the current worktree state',
                           'does not reconstruct earlier historical receipts',
                           'current candidate_digest matches expected_digests')
        self.assertNotIn('every current or historical inventory', _flow(text))
        self.assertNotIn('collapsed ignored directories, capped at 20)', _flow(text))
        self.assertNotIn('capped at 20 and neither digest', _flow(self.host))
        self.assertClauses(self.host, 'defaults to 20 unpaginated entries')
        self.assertNotIn('and resume_worktree', _flow(_body(self.skill, 'Step 3')))
        agents_text = self.markdown[ROOT / 'AGENTS.md']
        self.assertClauses(agents_text, 'codex_read(kind="review", cwd=...)', 'v1.11.0 live schemas',
                           'reconcile via codex_status', '1200s default / 1800s max', 'slice-targeted tests',
                           'static, contract-aware')
        # Recovery instructions must precede the first install block.
        register = _body(text, 'Register as an MCP Server', 3)
        upg = register.split('```', 1)[0].partition('#### macOS and Linux')[0]
        self.assertClauses(upg, 'Upgrade prerequisite for v1.11.0 (breaking)',
                           'Stop new dispatch and drain all tasks, questions, reviews, landings and verification jobs',
                           'Confirm terminal settlement, including child processes',
                           'If anything remains active, unsettled or unknown, stop the upgrade',
                           'Preserve unresolved candidates, branches, snapshot refs, receipts and private history',
                           'Check the running version’s tools/list first', 'initial 1.5 release', 'lacks merged_only',
                           'stop before destructive removal and preserve unmerged work',
                           'verify merged ancestry', 'snapshot_sha', 'git symbolic-ref --quiet <ref> must exit 1',
                           'git rev-parse --verify --end-of-options <ref> must return the expected object ID',
                           'preserve any mismatched, symbolic or unverifiable ref',
                           'Never share state across versions', 'fresh private AI_BRIDGE_STATE_DIR',
                           'Replace the Bridge, Skill (including references), watch, wait and all callers together',
                           'Restart the bridge server and client sessions', 'via tools/list before resuming work',
                           'Reject mixed versions in either direction', 'For rollback, drain again',
                           'Restart the bridge server process so it reloads that previous code')
        # Validate zero-write vs reconciling dashboard fences independently.
        dash_sec = _body(text, 'Zero-Token Waiting & Live Dashboard')
        _, sep0, after_zero_hdr = dash_sec.partition('Strictly zero-write / read-only inspection')
        self.assertTrue(sep0, 'Missing Strictly zero-write / read-only inspection heading')
        zero_part, sep, recon_part = after_zero_hdr.partition('Default reconciling dashboard')
        self.assertTrue(sep, 'Missing Default reconciling dashboard heading')
        zero_fences = [body for lang, body in FENCE_RE.findall(zero_part) if lang in ('sh', 'bash', 'shell')]
        recon_fences = [body for lang, body in FENCE_RE.findall(recon_part) if lang in ('sh', 'bash', 'shell')]
        self.assertTrue(zero_fences and recon_fences, 'Dashboard must separate zero-write and reconciling fences')
        zero_watch_lines = [ln.strip() for b in zero_fences for ln in b.splitlines()
                            if re.match(r'^ai-bridge-watch\b', ln.strip())]
        self.assertTrue(zero_watch_lines, 'Zero-write block must show ai-bridge-watch --read-only')
        for ln in zero_watch_lines:
            self.assertIn('--read-only', ln, f'Reconciling watch command leaked into zero-write block: {ln}')
        recon_watch_lines = [ln.strip() for b in recon_fences for ln in b.splitlines()
                             if re.match(r'^ai-bridge-watch\b', ln.strip())]
        self.assertTrue(recon_watch_lines, 'Reconciling block must show actual ai-bridge-watch commands')
        self.assertTrue(any('--read-only' not in ln for ln in recon_watch_lines),
                        'Reconciling block must include at least one non-read-only reconciling command')

    def test_bridge_readme_operator_and_boundary_clauses(self):
        self._assert_bridge_operator_clauses(self.bridge)
        # Negative mutations: removing whole upgrade paragraph, individual safeguards, or mutating either dashboard block must fail.
        def _mut_upg(s, old, new):
            return re.sub(r'(\*\*Upgrade prerequisite.*?)(?=\n#### |\Z)',
                          lambda m: m.group(1).replace(old, new), s, count=1, flags=re.S)
        mutations = [
            ('allow_batch_meta', lambda s: s.replace('all cmd metacharacters', 'some cmd metacharacters')),
            ('drop_verify_default', lambda s: s.replace('PYTHONDONTWRITEBYTECODE=1', 'PYTHONDONTWRITEBYTECODE=0')),
            ('strip_upgrade_para', lambda s: re.sub(r'\*\*Upgrade prerequisite.*?\n\n', '\n\n', s, count=1, flags=re.S)),
            ('drop_tools_list', lambda s: _mut_upg(s, '`tools/list`', 'schema')),
            ('drop_reload_schema', lambda s: _mut_upg(s, 'via `tools/list`', 'via configuration')),
            ('skip_drain', lambda s: _mut_upg(s, 'Stop new dispatch and drain', 'Keep dispatching')),
            ('allow_shared_state', lambda s: _mut_upg(s, 'Never share state', 'Share state')),
            ('allow_mixed', lambda s: _mut_upg(s, 'Reject mixed versions', 'Allow mixed versions')),
            ('drop_snapshot_sha', lambda s: _mut_upg(s, '`snapshot_sha`', 'receipt')),
            ('reverse_symref_exit', lambda s: _mut_upg(s, 'must exit 1', 'must exit 0')),
            ('drop_mismatch_preserve', lambda s: _mut_upg(s, 'preserve any mismatched', 'deleting any mismatched')),
            ('drop_prev_restart', lambda s: _mut_upg(s, 'Restart the bridge server process so it reloads that previous code', 'keep running the server')),
            ('drop_destructive_stop', lambda s: s.replace('stop before destructive removal', 'continue with removal')),
            ('pollute_zero_write_dash', lambda s: s.replace('ai-bridge-watch --read-only --once', 'ai-bridge-watch --once', 1)),
            ('hollow_recon_dash', lambda s: re.sub(r'(Default reconciling dashboard.*?```bash\n).*?(```)', r'\1true\n\2', s, count=1, flags=re.S)),
        ]
        for label, mutate in mutations:
            with self.subTest(mutation=label):
                mutated = mutate(self.bridge)
                self.assertNotEqual(mutated, self.bridge, f'Mutation {label} was a no-op')
                with self.assertRaises(AssertionError, msg=f'Guard missed mutation {label}'):
                    self._assert_bridge_operator_clauses(mutated)
        overview = self.readmes['README.md']
        overview_zh = self.readmes['README.zh-CN.md']
        self.assertClauses(overview, 'Parallel work keeps isolated workspaces',
                           'high-risk work always gets independent second review', 'one rework loop')
        self.assertClauses(overview_zh, '并行任务始终保持工作区隔离', '高风险任务必经独立二审', '单次返工')
        self.assertClauses(self.vcs, 'macOS APFS cp -c -R', 'XFS cp --reflink=always -a',
                           'Effort-suffixed model IDs', 'rewrites known family suffixes to match --effort')
        self.assertNotIn('conflicts with separate --effort', _flow(self.vcs))

    def test_fifteen_documented_suites(self):
        section = _body(self.bridge, 'Run Unit Tests')
        expected = {'test_bridge', 'test_wait', 'test_resume_review', 'test_stage_verify',
                    'test_watch', 'test_runner_v160', 'test_platform_compat', 'test_worktree_win',
                    'test_skill_consistency', 'test_api', 'test_ask', 'test_doctor', 'test_native',
                    'test_resources', 'test_ci_scope'}
        self.assertClauses(section, 'Discovery covers 15 suites', 'five test jobs', 'separate read-only job',
                           'full clean discovery (including Skill contracts)', 'filtered synthetic checks',
                           'Only if command -v git resolves to the stock /usr/bin/git shim',
                           '/usr/bin/xcrun --find git', 'trusted absolute executable path',
                           'same version and build as /usr/bin/git --version', 'prefix just the test command',
                           'Never export the change, edit shell profiles or change system defaults')
        self.assertIn("python3 -m unittest discover -s mcp/ai-bridge-mcp -p 'test_*.py'", section)
        self.assertCountEqual(re.findall(r'`(test_\w+)\.py`', section), expected)
        commands = [body for _, body in FENCE_RE.findall(section) if 'unittest test_' in body]
        self.assertEqual(len(commands), 1)
        command = re.fullmatch(r'\(cd mcp/ai-bridge-mcp && python3 -m unittest (test_\w+(?: test_\w+)*)\)\s*', commands[0])
        self.assertIsNotNone(command)
        self.assertCountEqual(command[1].split(), expected)
        self.assertEqual({p.stem for p in BRIDGE_DIR.glob('test_*.py')}, expected)


if __name__ == '__main__':
    unittest.main()
