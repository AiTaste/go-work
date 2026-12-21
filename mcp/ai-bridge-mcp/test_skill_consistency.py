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
BASH_ENV_PIN = '${GO_WORK_SHA:?Set GO_WORK_SHA to the verified v1.16.0 release commit SHA}'
POWERSHELL_ENV_PIN = '[string]$env:GO_WORK_SHA'
RELEASE_HEADINGS = {
    'README.md': "What's New in `v1.16.0`",
    'README.zh-CN.md': '`v1.16.0` 核心更新',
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


def _anchors(text):
    # GitHub-style ATX headings, including Unicode text and duplicate suffixes.
    anchors = set()
    for title in re.findall(r'^#{1,6}[ \t]+(.+)$', FENCE_RE.sub('', text), re.MULTILINE):
        title = LINK_RE.sub('', title)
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
        self.assertLessEqual((SKILL_DIR / 'SKILL.md').stat().st_size, 24000)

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
                      models=runner.DEFAULT_MODELS, tools=server.tools_for('all'))))
"""
        with tempfile.TemporaryDirectory() as tmp:
            env = _probe_env()
            env.update(AI_BRIDGE_STATE_DIR=str(Path(tmp) / 'state'), HOME=tmp, USERPROFILE=tmp)
            probe = subprocess.run([sys.executable, '-I', '-B', '-c', code, str(BRIDGE_DIR)],
                                   cwd=tmp, env=env, capture_output=True, timeout=15)
            self.assertEqual(probe.returncode, 0, probe.stderr)
            runtime = json.loads(probe.stdout)
        self.assertEqual(runtime['info']['version'], '1.16.0')
        for name, heading in RELEASE_HEADINGS.items():
            self.assertIn('## ' + heading, self.readmes[name].splitlines())
        self.assertIn('## v1.16.0 — 2026-12-21', self.changelog.splitlines())
        self.assertIn("## What's New in `v1.16.0`", self.bridge.splitlines())
        for doc in (self.skill, self.setup):
            self.assertIn('v1.16.0', doc)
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
                    self.assertLessEqual(required | optional, schema['properties'].keys())
                else:
                    engine, action = name.split('_', 1)
                    self._assert_ordinary_schema(engine, action, tool)
                    if action in ('read', 'write'):
                        self.assertEqual(tool['inputSchema']['properties']['model']['default'], models[engine])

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
        check = f'''test "$(git -C {repo} rev-parse 'v1.16.0^{{commit}}')" = "$EXPECTED_SHA"'''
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
                            self.assertRegex(line, r'--no-checkout\b.*--branch v1\.16\.0\b')
                            self.assertTrue(line.endswith(repo))
                            self.assertLess(i, commands.index(check))
                        if ' fetch ' in line:
                            actions.append('fetch')
                            is_upgrade = True
                            self.assertIn(f'dirty="$(git -C {repo} status --short)"', commands[:i])
                            self.assertIn('test -z "$dirty"', commands[:i])
                            self.assertLess(commands.index(f'dirty="$(git -C {repo} status --short)"'),
                                            commands.index('test -z "$dirty"'))
                            self.assertTrue(line.endswith('origin tag v1.16.0'))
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
                    self.assertIn("throw 'Set GO_WORK_SHA to the verified v1.16.0 release commit SHA'", body)
                ordered = [
                    assignments[0],
                    r"if ($expectedSha -cnotmatch '\A[0-9a-f]{40}\z') { throw ",
                    r'$repo = "$env:LOCALAPPDATA\go-work"',
                ]
                if upgrade:
                    ordered += ['$dirty = git -C $repo status --short',
                                'if ($LASTEXITCODE -ne 0 -or $dirty) { throw ',
                                'git -C $repo fetch --tags --depth 1 origin tag v1.16.0']
                else:
                    ordered.append('git clone -c core.autocrlf=false --no-checkout --branch v1.16.0 --depth 1 '
                                   r'https://github.com/AiTaste/go-work.git "$env:LOCALAPPDATA\go-work"')
                ordered += [
                    'if ($LASTEXITCODE -ne 0) { throw ',
                    "$actualSha = git -C $repo rev-parse 'v1.16.0^{commit}'",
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
            '    *"rev-parse v1.16.0^{commit}"*) printf "%s\\n" "${STUB_REV_SHA:-}" ; return 0 ;;\n'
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
