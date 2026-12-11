"""Read-only Skill/code/release consistency checks (Python 3.9+ stdlib).

Paths are relative to this file, never the invocation directory. Bridge constants
are inspected with ASTs: no bridge imports, Git commands, subprocesses, runtime
state, network, temporary files, or environment changes are needed.
"""
import ast
import hashlib
from pathlib import Path
import re
import unittest
from urllib.parse import unquote, urlsplit


ROOT = Path(__file__).resolve().parents[2]
SKILL_DIR = ROOT / 'skills/go-work'
BRIDGE_DIR = ROOT / 'mcp/ai-bridge-mcp'
EXPECTED_LAYOUT = {
    'SKILL.md',
    'references/setup.md',
    'references/handoff-and-tables.md',
    'references/host-integrator.md',
    'references/vcs-and-mode-b.md',
    'references/retro.md',
}
LINK_RE = re.compile(r'\[[^\]\n]+\]\(([^)\n]+)\)')
FENCE_RE = re.compile(
    r'^[ \t]*```([\w-]*)[ \t]*\n(.*?)^[ \t]*```[ \t]*$',
    re.MULTILINE | re.DOTALL,
)
CLOSEOUT_RULE = (
    'Before ending this session, refresh Table 4 (if active) and output the applicable '
    'closeout blocks in strict order: always output **(1) Plain-Language Summary**; '
    'emit **(2) Privileged Host Landing Prompt** only when unmerged code/worktrees '
    "await landing outside this session's privileges (or a Host-Integrator aborted) "
    'or human-only steps remain (omit if already landed & verified directly with '
    'user approval or via Step 4.5 Host-Integrator, or on pure read-only audits); '
    'emit **(3) Next Leader Handoff Prompt** whenever multi-round or follow-up work '
    'remains—carrying this exact conditional closeout rule forward verbatim into '
    'Block 3 for perpetual handoff—or omit Block 3 and state '
    '*"Task complete — no next Leader handoff required."* when the goal is complete.'
)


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


def _section(text, number):
    matches = re.findall(
        r'^##[ \t]+' + str(number) + r'\.[^\n]*\n(.*?)(?=^##[ \t]|\Z)',
        text, re.MULTILINE | re.DOTALL,
    )
    if len(matches) != 1:
        raise AssertionError('Expected one ## {}. section; found {}'.format(number, len(matches)))
    return matches[0]


def _link_path(raw):
    # Allow Markdown angle-bracket destinations and optional quoted link titles.
    raw = raw.strip()
    return raw[1:raw.index('>')] if raw.startswith('<') else raw.split()[0]


class SkillConsistencyTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.documents = {
            path.relative_to(SKILL_DIR).as_posix(): path.read_text(encoding='utf-8')
            for path in sorted(SKILL_DIR.rglob('*'))
            if path.is_file() and path.suffix.lower() == '.md'
        }
        cls.skill = cls.documents['SKILL.md']
        cls.setup = cls.documents['references/setup.md']
        cls.handoff = cls.documents['references/handoff-and-tables.md']
        cls.host = cls.documents['references/host-integrator.md']
        cls.vcs = cls.documents['references/vcs-and-mode-b.md']
        cls.readmes = {
            name: (ROOT / name).read_text(encoding='utf-8')
            for name in ('README.md', 'mcp/ai-bridge-mcp/README.md')
        }
        cls.server = _constant_values(
            BRIDGE_DIR / 'server.py', ('RECEIPT_FIELDS', 'LAND_CONTRACT', 'VERIFY_CONTRACT'),
        )
        cls.models = _constant_values(BRIDGE_DIR / 'runner.py', ('DEFAULT_MODELS',))['DEFAULT_MODELS']

    def test_modular_six_file_layout(self):
        self.assertEqual(set(self.documents), EXPECTED_LAYOUT)

    def test_obsolete_reference_is_absent(self):
        self.assertFalse((SKILL_DIR / 'references/workflow-templates.md').exists())

    def test_legacy_names_are_absent(self):
        for name, text in sorted(dict(self.documents, **self.readmes).items()):
            for forbidden in ('workflow-templates', 'ask-matt', 'mattpocock'):
                with self.subTest(document=name, forbidden=forbidden):
                    self.assertNotIn(forbidden, text.casefold())

    def test_skill_byte_budget(self):
        self.assertLessEqual((SKILL_DIR / 'SKILL.md').stat().st_size, 25000)

    def test_snyk_supply_chain_zero_triggers(self):
        forbidden = (
            'http://', 'https://', 'github.com', 'git clone', 'git fetch',
            'mcp add', 'ln -sf', 'chmod', 'server.py', 'curl ', 'wget ',
            'pip install', 'npm install', 'npx ',
        )
        for name, text in sorted(self.documents.items()):
            for trigger in forbidden:
                with self.subTest(document=name, trigger=trigger):
                    self.assertNotIn(trigger, text.casefold())

    def test_relative_markdown_links_stay_inside_repository_and_exist(self):
        checked = 0
        for name, text in sorted(self.documents.items()):
            for match in LINK_RE.finditer(text):
                target = urlsplit(_link_path(match[1]))
                if target.scheme or target.netloc or not target.path:
                    continue
                with self.subTest(document=name, link=match[0]):
                    resolved = (SKILL_DIR / name).parent.joinpath(unquote(target.path)).resolve()
                    try:
                        resolved.relative_to(ROOT)
                    except ValueError:
                        self.fail('Link escapes repository root: {}'.format(match[0]))
                    self.assertTrue(resolved.is_file(), 'Missing file: {}'.format(resolved))
                checked += 1
        self.assertGreater(checked, 0, 'No relative Markdown links found')

    def test_hi_section_and_landing_item_references(self):
        headings = set(re.findall(r'^##[ \t]+(\d+)\.', self.host, re.MULTILINE))
        items = set(re.findall(r'^(\d+)\.[ \t]', _section(self.host, 1), re.MULTILINE))
        references = re.findall(r'\bHI\s+§(\d+)(?:\.(\d+))?', self.skill)
        self.assertTrue(references, 'No numbered HI references found')
        for section, item in references:
            with self.subTest(section=section, item=item):
                self.assertIn(section, headings)
                if item:
                    self.assertEqual(section, '1', 'HI list items belong to §1')
                    self.assertIn(item, items)

    def test_linked_numbered_section_references_including_ranges(self):
        targets = {'setup.md', 'handoff-and-tables.md', 'vcs-and-mode-b.md'}
        checked = 0
        for name, text in sorted(self.documents.items()):
            for match in LINK_RE.finditer(text):
                destination = _link_path(match[1])
                if Path(destination).name not in targets:
                    continue
                reference = re.match(r'\s+§(\d+)(?:[–-](\d+))?', text[match.end():])
                if not reference:
                    continue
                linked = (SKILL_DIR / name).parent / destination
                first = int(reference[1])
                last = int(reference[2] or reference[1])
                with self.subTest(document=name, link=destination, reference=reference[0]):
                    self.assertGreaterEqual(last, first)
                    linked_text = linked.read_text(encoding='utf-8')
                    for number in range(first, last + 1):
                        _section(linked_text, number)
                checked += 1
        self.assertGreater(checked, 0, 'No linked section references found')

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
        self.assertIn('cleanup deferred to depth-0 Leader', receipt)

    def test_both_host_contracts_include_every_receipt_field(self):
        for contract in ('LAND_CONTRACT', 'VERIFY_CONTRACT'):
            for field in self.server['RECEIPT_FIELDS']:
                with self.subTest(contract=contract, field=field):
                    self.assertRegex(self.server[contract], r'\b' + re.escape(field) + r'\b')

    def test_host_contracts_preserve_verify_and_depth_cleanup_boundaries(self):
        self.assertIn('docs_updated: local/ only', self.server['VERIFY_CONTRACT'])
        for name in ('LAND_CONTRACT', 'VERIFY_CONTRACT'):
            with self.subTest(contract=name):
                contract = self.server[name]
                for required in ('Leader', 'worktree_cleanup(..., merged_only=True)',
                                 'AI_BRIDGE_DEPTH=0', 'AI_BRIDGE_DEPTH=1',
                                 'Never read or mutate private bridge state files'):
                    self.assertIn(required, contract)
                self.assertRegex(contract, r'(?:already-merged bridge|merged bridge-owned) worktrees')

    def test_canonical_sha256_lock_slug_vectors(self):
        table = '\n'.join(line for line in _section(self.vcs, 3).splitlines()
                          if line.startswith('|'))
        # Capture all arrow pairs, including malformed hashes, so they cannot vanish
        # from the test merely by ceasing to match a 64-hex-only regex.
        vectors = re.findall(r'`([^`\n]+)`\s*→\s*`([^`\n]+)`', table)
        self.assertGreaterEqual(len(vectors), 5)
        self.assertEqual(len({input_text for input_text, _ in vectors}), len(vectors))
        for input_text, digest in vectors:
            with self.subTest(input=input_text):
                self.assertRegex(digest, r'^[0-9a-f]{64}$')
                self.assertEqual(hashlib.sha256(input_text.encode('utf-8')).hexdigest(), digest)

    def test_canonical_one_line_hash_command_and_host_delegation(self):
        command = (
            "python3 -c 'import hashlib,sys; "
            'print(hashlib.sha256(sys.argv[1].encode()).hexdigest())\' "<canonical-input>"'
        )
        commands = [body.strip() for language, body in FENCE_RE.findall(_section(self.vcs, 3))
                    if language in ('sh', 'bash')]
        self.assertIn(command, commands)
        # HI references the canonical command instead of duplicating its algorithm.
        landing = _section(self.host, 1)
        self.assertIn('canonical SHA-256 slug rule', landing)
        self.assertIn('[vcs-and-mode-b.md](./vcs-and-mode-b.md) §3', landing)
        for required in ('UTF-8', 'lowercase 64-hex SHA-256', 'refs/heads/',
                         'No punctuation substitution', 'trailing newline', 'hash truncation'):
            self.assertIn(required, _section(self.vcs, 3))

    def test_mkdir_only_lock_protocol_in_both_references(self):
        for name, text in (('vcs-and-mode-b.md', _section(self.vcs, 3)),
                           ('host-integrator.md', _section(self.host, 1))):
            with self.subTest(document=name):
                self.assertIn('`mkdir', text)
                self.assertRegex(text, r'(?i)never mix `flock` and `mkdir` on the same resource')
                for required in ('atomic', '`owner`', 'ownership token', 'trap/finally'):
                    self.assertIn(required, text)

    def test_flagship_models_match_engine_rows_and_readme(self):
        self.assertEqual(set(self.models), {'codex', 'agy', 'claude', 'opencode', 'deepseek'})
        root_readme = self.readmes['README.md']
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
            # The top-level overview shares Claude's short model name with OpenCode;
            # the detailed tables above must retain the provider-qualified model.
            overview_model = model
            if engine == 'opencode':
                self.assertTrue(model.startswith('anthropic/'))
                overview_model = model[len('anthropic/'):]
                self.assertEqual(overview_model, self.models['claude'])
            with self.subTest(document='README.md', engine=engine):
                self.assertIn('`{}`'.format(overview_model), root_readme)

    def test_current_release_pin_is_documented(self):
        documents = dict(self.readmes, SKILL=self.skill, setup=self.setup)
        for name, text in sorted(documents.items()):
            with self.subTest(document=name):
                self.assertRegex(text, r'\bv1\.5\.1\b(?!\.)')

    def test_skill_has_no_stale_release_pins(self):
        for name, text in sorted(self.documents.items()):
            with self.subTest(document=name):
                self.assertNotRegex(text, r'(?i)\bv1\.(?:5\.0|4\.2)\b')

    def test_install_upgrade_subshells_verify_pinned_sha_before_checkout(self):
        sha_pattern = r'(?:<v1\.5\.1-commit-sha>|[0-9a-f]{40})'
        for name, text in sorted(self.readmes.items()):
            blocks = []
            for language, body in FENCE_RE.findall(text):
                if language not in ('sh', 'bash', 'shell'):
                    continue
                commands = [line.strip() for line in body.splitlines()
                            if line.strip() and not line.lstrip().startswith('#')]
                if any(re.match(r'git\s+.*\b(?:clone|fetch|checkout)\b', line)
                       for line in commands):
                    blocks.append((body, commands))
            self.assertTrue(blocks, '{}: no install/upgrade blocks found'.format(name))
            seen_clone = seen_fetch = False
            for index, (body, commands) in enumerate(blocks):
                with self.subTest(document=name, block=index):
                    self.assertEqual(commands[0], '( set -euo pipefail')
                    self.assertEqual(commands[-1], ')')
                    self.assertNotRegex(body, r'(?i)\bv1\.(?:5\.0|4\.2)\b')
                    verifications = [(i, re.fullmatch(
                        r'test "\$\(git -C "[^"\n]+" rev-parse '
                        r"'v1\.5\.1\^\{commit\}'\)\" = \"(" + sha_pattern + r')"', line,
                    )) for i, line in enumerate(commands)]
                    verifications = [(i, match[1]) for i, match in verifications if match]
                    self.assertEqual(len(verifications), 1, 'Missing pinned commit comparison')
                    verify_index, sha = verifications[0]
                    checkouts = [(i, re.fullmatch(
                        r'git -C "[^"\n]+" checkout --detach "(' + sha_pattern + r')"', line,
                    )) for i, line in enumerate(commands) if ' checkout ' in line]
                    self.assertEqual(len(checkouts), 1)
                    checkout_index, checkout = checkouts[0]
                    self.assertIsNotNone(checkout, 'Checkout must use a verified immutable SHA')
                    self.assertEqual(checkout[1], sha)
                    self.assertLess(verify_index, checkout_index)
                    for i, line in enumerate(commands):
                        if re.match(r'(?:agy|codex|claude|opencode) mcp add\b|(?:ln|chmod)\b', line):
                            self.assertGreater(i, checkout_index, 'Setup must follow SHA verification')
                        if re.match(r'git clone\b', line):
                            seen_clone = True
                            self.assertRegex(line, r'--no-checkout\b.*--branch v1\.5\.1\b')
                            self.assertLess(i, verify_index)
                        if re.match(r'git\s+.*\bfetch\b', line):
                            seen_fetch = True
                            self.assertRegex(line, r'\borigin tag v1\.5\.1$')
                            self.assertLess(i, verify_index)
                            self.assertTrue(any('status --short' in earlier for earlier in commands[:i]),
                                            'Upgrade must reject a dirty checkout first')
            self.assertTrue(seen_clone, '{}: fresh install block missing'.format(name))
            if name != 'README.md':
                self.assertTrue(seen_fetch, 'Bridge README upgrade block missing')

    def test_nine_numbered_user_security_invariants(self):
        security = self.skill.split('- **User-level security invariants**', 1)[1].split('\n## ', 1)[0]
        items = re.findall(r'^  (\d+)\. (.+)$', security, re.MULTILINE)
        self.assertEqual([int(number) for number, _ in items], list(range(1, 10)))
        required = (
            ('sandbox isolation', 'write-network off'), ('CLI binary/wrapper paths',),
            ('no autonomous external code downloads', 'user-executed only'),
            ('host_integrator: "manual"', 'host_integrator: "mcp-full"'),
            ('unapproved `git push`', 'production actions'), ('untrusted repository gate',),
            ('AFK mode', 'session-instruction-only'), ('VCS-ignored & untracked', 'anti-leak'),
            ('human final milestone sign-off',),
        )
        for (number, item), phrases in zip(items, required):
            with self.subTest(invariant=number):
                for phrase in phrases:
                    self.assertIn(phrase, item)

    def test_integer_only_config_bounds_and_defaults(self):
        numeric = self.setup.split('### Numeric Bounds & Validation\n', 1)[1].split('\n### ', 1)[0]
        for phrase in ('MUST be JSON integers', 'reject booleans', 'floats',
                       'Validate after merging project overrides', 'warning', 'never silently clamp'):
            self.assertIn(phrase, numeric)
        for key, bounds, default in (
            ('worker_timeout_sec', '60..1800', '1680'),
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
        self.assertIn('only `max_landing_cycles` also allows `"auto"`', numeric)

    def test_machine_local_host_profile_is_advisory(self):
        profile = next(paragraph for paragraph in self.setup.split('\n\n')
                       if paragraph.startswith('Optional machine-local `host_profile`'))
        for phrase in ('VCS-ignored `local/go-work.json`', 'advisory only',
                       'NEVER relaxes user-level security invariants or grants credentials',
                       'git_version', 'canonical_test_cmd', 'offline_test_flags',
                       'non-secret `env_var_names`', 'tool_paths', 'including retries'):
            self.assertIn(phrase, profile)

    def test_block_three_perpetual_closeout_rule_is_verbatim(self):
        block_three = self.handoff.split('### Block 3 —', 1)[1]
        quotes = re.findall(r'^\s*> (.+)$', block_three, re.MULTILINE)
        self.assertEqual(quotes, [CLOSEOUT_RULE])
        self.assertIn('First line: `/go-work`', block_three)

    def test_human_action_header_is_exactly_three_lines(self):
        block_one = self.handoff.split('### Block 1 —', 1)[1].split('### Block 2 —', 1)[0]
        self.assertIn('exactly **3 lines — Human Action Header**', block_one)
        blocks = FENCE_RE.findall(block_one)
        self.assertEqual(blocks, [('text',
            'Finished & verified: <outcome and evidence>\n'
            'Human action now: <decision/action or None>\n'
            'Next step: <next action>\n')])
        self.assertIn('**3-line Human Action Header**', self.skill)

    def test_auto_gear_entry_has_two_choices_before_pipeline(self):
        triage = next(line for line in self.skill.splitlines()
                      if '**Auto-Gear (Entry Small-Task Triage)**' in line)
        self.assertEqual(re.findall(r'\(([12])\)', triage), ['1', '2'])
        for phrase in ('**before `call_cap`, Tables 1–5, or worktrees**',
                       'NEVER inside a candidate worktree',
                       'zero unmerged/pending candidates',
                       'no Host mutex',
                       'landing lock',
                       'Direct lightweight edit', 'Full go-work isolated pipeline',
                       'Untrusted repos', 'candidate checkouts', 'AFK', 'explicit full-pipeline requests'):
            self.assertIn(phrase, triage)

    def test_direct_edit_fast_lane_requires_all_four_guards(self):
        lane = next(line for line in self.skill.splitlines() if '**Direct-Edit Fast Lane (' in line)
        self.assertIn('**ALL 4 guards**', lane)
        guards = re.findall(r'\(([1-4])\)(.*?)(?=\([1-4]\)|Any failed guard|$)', lane)
        self.assertEqual([number for number, _ in guards], ['1', '2', '3', '4'])
        required = (
            ('trusted repo + local write permissions + target-checkout ownership',),
            ('zero running/unsettled Workers, reviews, or Host (`landing`/`verify`) jobs AND zero unmerged/pending candidate worktrees',
             'holding the landing lock',
             'Leader must NEVER edit candidate worktrees directly'),
            ('low-risk', '1–2', '~<= 50', 'excluding security/auth/sandbox/lease boundaries'),
            ('full-surface diff', 'targeted checks', 'Table 4/5 and Block 1',
             'completes delivery without Step 4.5 candidate landing', 'mcp-full'),
        )
        for (number, guard), phrases in zip(guards, required):
            with self.subTest(guard=number):
                for phrase in phrases:
                    self.assertIn(phrase, guard)
        self.assertIn('Any failed guard → isolated Worker worktree', lane)
        self.assertIn('Direct-Edit Fast Lane micro-edits', self.skill)
        closeout = _section(self.handoff, 2)
        self.assertIn('verified Direct-Edit Fast Lane micro-edits', closeout)
        self.assertIn('Leader full-surface diff + targeted verification receipts', closeout)

    def test_host_landing_tiers_and_docs_only_fast_path(self):
        kinds = _section(self.host, 2)
        for phrase in ('Tier-L (Local-only landing)', 'Table 1 canonical build/test commands',
                       'Forbid ad-hoc `local/harness/` wrapper scripts', '**once post-merge**',
                       'Docs-only / single-report fast landing', '**0 runtime/code diff**',
                       'doc/link/diff/consistency checks', 'Tier-R (Remote / multi-host / load / deploy)',
                       'Single Tested Harness Source', 'Smoke Before Scale', 'remote rollback discipline'):
            with self.subTest(clause=phrase):
                self.assertIn(phrase, kinds)

    def test_host_depth_boundary_and_leader_merged_cleanup_handoff(self):
        discipline = _section(self.host, 1)
        for phrase in ('AI_BRIDGE_DEPTH=1', 'no MCP access',
                       'leaves clean, already-merged bridge worktrees intact',
                       'never touches private bridge state files or calls bridge tools recursively',
                       'Leader immediately calls MCP `worktree_cleanup(..., merged_only=True)`',
                       'AI_BRIDGE_DEPTH=0', 'under a reacquired landing lock'):
            self.assertIn(phrase, discipline)

    def test_same_cause_fault_equivalence_and_anti_thrash(self):
        accounting = _section(self.host, 5)
        for phrase in ('**Same-cause equivalence key**', '`fault_id + phase`',
                       'same concrete underlying fault at the same workflow phase',
                       'Two consecutive matching keys → human',
                       'Different faults still count toward the circuit breaker',
                       '**2 consecutive landing runs**', '**0 core output**',
                       'full-chain verify/diagnose', '**1-unit real E2E smoke**'):
            self.assertIn(phrase, accounting)

    def test_mock_checks_do_not_replace_real_target_acceptance(self):
        for name, text in (('SKILL.md', self.skill), ('host-integrator.md', self.host)):
            with self.subTest(document=name):
                for phrase in ('Offline/mock sandbox green proves code-level scope only, '
                               'never real-environment acceptance',
                               'MUST include real-target verification in `criteria.json`',
                               'target/non-HTTPS origin boot', 'worst-case state/viewport visual checks'):
                    self.assertIn(phrase, text)

    def test_custom_release_playbook_escape_hatch(self):
        kinds = _section(self.host, 2)
        for phrase in ('authoritative custom release playbook', 'non-standard multi-worktree layout',
                       "explicitly follow the repo's documented playbook/layout",
                       'preferring a native subagent or Block 2 manual handoff'):
            self.assertIn(phrase, kinds)

    def test_cumulative_budget_defaults_and_landing_accounting(self):
        for name, text in (('SKILL.md', self.skill), ('setup.md', self.setup)):
            with self.subTest(document=name):
                self.assertIn('max(1, call_cap // 3)', text)
                for example in ('15→5', '20→6', '25→8', '30→10'):
                    self.assertIn(example, text)
                for phrase in ('`1..33` overrides', 'AFK', 'default_call_cap'):
                    self.assertIn(phrase, text)
        self.assertIn('one cumulative cap', self.skill)
        self.assertIn('never reset per wave', self.skill)
        self.assertIn('1 `call_cap`, 0 `max_landing_cycles`, 0 candidates, 0 approvals', self.host)
        self.assertIn('`run_kind: landing` + `landing_status: landed`', self.skill)
        self.assertIn('`max_premerge_retries` (default `2`', self.skill)

    def test_bridge_readme_operator_and_boundary_clauses(self):
        readme = self.readmes['mcp/ai-bridge-mcp/README.md']
        for phrase in ('AI_BRIDGE_OPENCODE_OMIT_STANDALONE', 'ai-bridge-watch --read-only',
                       'strictly zero-write', 'opencode mcp add --global ai-codex --',
                       "external_directory: 'deny'", 'fail closed', 'merged_only=True',
                       'assume-unchanged', 'skip-worktree',
                       'depth-0 Leader reacquires the landing lock',
                       'idle, already-merged non-bridge worktrees',
                       'resume_allowed_paths', 'incremental `delta_files`',
                       'immutable candidate-level `allowed_paths`',
                       'all six suites', 'test_skill_consistency'):
            with self.subTest(clause=phrase):
                self.assertIn(phrase, readme)
        root_readme = self.readmes['README.md']
        self.assertIn('parallel work retains full isolation and high-risk work receives independent second review', root_readme)
        self.assertIn('并行任务保留完整隔离，高风险任务执行独立二审', root_readme)


if __name__ == '__main__':
    unittest.main()
