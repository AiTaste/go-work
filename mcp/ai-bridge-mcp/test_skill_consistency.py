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
BASH_ENV_PIN = '${GO_WORK_SHA:?Set GO_WORK_SHA to the verified v1.14.0 release commit SHA}'
POWERSHELL_ENV_PIN = '[string]$env:GO_WORK_SHA'
RELEASE_HEADINGS = {
    'README.md': "What's New in `v1.14.0`",
    'README.zh-CN.md': '`v1.14.0` 核心更新',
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


    def test_flagship_models_match_engine_rows_and_readme(self):
        self.assertClauses(self.setup, 'Strong-Model Requirement & Weak-Model Warning',
                           'Do not flag `deepseek-flash-max` at `high` effort')
        self.assertIn('warn on weak/low-effort Leader or review models', self.skill)
        self.assertEqual(set(self.models), {'codex', 'agy', 'claude', 'opencode', 'deepseek'})
        self.assertEqual(self.models['codex'], 'gpt-6.1-sol')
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


    def test_release_and_mode_a_capabilities(self):
        for contract in ('LAND_CONTRACT', 'VERIFY_CONTRACT'):
            self.assertClauses(self.server[contract], 'owned disposable temp-directory fixtures',
                               'explicit user prohibitions')
        self.assertClauses(self.server['LAND_CONTRACT'], 'local bare Git repos targeting only temp paths',
                           'ephemeral loopback endpoints in a clean child environment',
                           'No real repository remotes, network URLs or credentials', 'Close all fixtures and sockets')
        self.assertClauses(self.server['VERIFY_CONTRACT'], 'outside the target repository',
                           'Leave the repository, HEAD, index and tracked files unchanged',
                           'isolate fixtures from remotes, network URLs and credentials')
        for text in (*self.readmes.values(), self.changelog, self.skill, self.setup):
            self.assertRegex(text, r'\bv1\.14\.0\b')
        self.assertClauses(self.bridge, 'serverInfo.version >= 1.11.0', 'Tool Parameters & v1.14.0 Micro-Rework')
        for overview_name, heading in RELEASE_HEADINGS.items():
            self.assertIn('## ' + heading, self.readmes[overview_name].splitlines())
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
        self.assertRegex(server_info[0], r"'version'\s*:\s*'1\.14\.0'")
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
        check = f'''test "$(git -C {repo} rev-parse 'v1.14.0^{{commit}}')" = "$EXPECTED_SHA"'''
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
                            self.assertRegex(line, r'--no-checkout\b.*--branch v1\.14\.0\b')
                            self.assertTrue(line.endswith(repo))
                            self.assertLess(i, commands.index(check))
                        if ' fetch ' in line:
                            actions.append('fetch')
                            is_upgrade = True
                            self.assertIn(f'dirty="$(git -C {repo} status --short)"', commands[:i])
                            self.assertIn('test -z "$dirty"', commands[:i])
                            self.assertLess(commands.index(f'dirty="$(git -C {repo} status --short)"'),
                                            commands.index('test -z "$dirty"'))
                            self.assertTrue(line.endswith('origin tag v1.14.0'))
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
                    self.assertIn("throw 'Set GO_WORK_SHA to the verified v1.14.0 release commit SHA'", body)
                ordered = [
                    assignments[0],
                    r"if ($expectedSha -cnotmatch '\A[0-9a-f]{40}\z') { throw ",
                    r'$repo = "$env:LOCALAPPDATA\go-work"',
                ]
                if upgrade:
                    ordered += ['$dirty = git -C $repo status --short',
                                'if ($LASTEXITCODE -ne 0 -or $dirty) { throw ',
                                'git -C $repo fetch --tags --depth 1 origin tag v1.14.0']
                else:
                    ordered.append('git clone -c core.autocrlf=false --no-checkout --branch v1.14.0 --depth 1 '
                                   r'https://github.com/AiTaste/go-work.git "$env:LOCALAPPDATA\go-work"')
                ordered += [
                    'if ($LASTEXITCODE -ne 0) { throw ',
                    "$actualSha = git -C $repo rev-parse 'v1.14.0^{commit}'",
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
                self.assertNotRegex(body, r'<[a-zA-Z0-9_.-]+>',
                                    f'{doc_label} block must not contain angle-bracket redirection placeholders')
                if not any(re.match(r'\s*git\s+.*\b(?:clone|fetch)\b', ln) for ln in body.splitlines()):
                    copyable_shell_blocks.append((doc_label, body))
        self.assertGreaterEqual(len(copyable_shell_blocks), 20)
        return copyable_shell_blocks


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
            '    *"rev-parse v1.14.0^{commit}"*) printf "%s\\n" "${STUB_REV_SHA:-}" ; return 0 ;;\n'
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


if __name__ == '__main__':
    unittest.main()
