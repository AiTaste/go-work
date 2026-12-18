# go-work

> **Leader–Worker AI Engineering Workflow + `ai-bridge-mcp`**
> Multi-round, high-trust software engineering with cross-session handoff, built-in vertical slicing, parallel isolated execution (**Git & SVN**), Leader primary + risk-triggered second review, and a short closeout in your language.

[English](#quick-start) · [中文说明](#中文简介)

---

## What's Inside

1. **[`skills/go-work/`](skills/go-work/SKILL.md)** — Portable Agent Skill compatible with **Antigravity, Codex, Claude Code, Cursor, Windsurf, and GitHub Copilot**:
   - **Auto-adapts to your environment**: Mode A (read-only Leader + external MCP worker bridge) or Mode B (standalone native multi-agent / worktree mode).
     - **Mode A** also lets single-tool Git users enable their own bridge (Codex with `ai-codex` or Claude Code with `ai-claude`) for tamper detection (`candidate_digest`), automatic scope-violation detection (`allowed_paths`, blocking GO and rejecting full-access approval/landing), incremental micro-rework (`resume_worktree` + `since_snapshot`) and the `ai-bridge-watch` live dashboard. Scope failures still allow read-only review execution.
     - **Mode B** is the first choice for zero-install use, SVN repositories, IDEs without a headless CLI and heavy native host toolchains.
   - **Ask-once local config (`~/.config/go-work/config.json`)**: saves your preferred Leader/Worker models, timeout, default call cap, MCP bridge, and SVN strategy once—never asks again on future rounds (with optional per-project `local/go-work.json` override).
   - **[4 Core Ledgers + Optional Tier-R Hosts](skills/go-work/references/handoff-and-tables.md)**. Track durable rules and Worker Environment in `AGENTS.md`. Keep dispatches, reviews and next priorities in the ignored `local/master-handoff-YYYYMMDD.md` or `local/handoff-<topic>-YYYYMMDD.md`. Multi-round milestones require ignored `local/<phase>-criteria.json` with immutable criteria, fresh evidence and human sign-off.
   - **Regression Matrix**. Reuse one file per repo, either tracked `docs/REGRESSION-MATRIX.md` or ignored `local/regression-matrix.md`. Confirm tracked creation first. Default to local for external PRs or pending confirmation. Record the path in the handoff. One-off audits and direct edits create no ledgers.
   - **Tier-R Hosts**. Only remote, multi-host, load or device projects need ignored `local/<phase>-hosts.md` or legacy `local/<phase>.md`. Saved test-host permissions never authorize `mcp-full` actions.
   - **Git & Large SVN Ready**: `git worktree` for Git; **ZFS `zfs snapshot` + `zfs clone`**, Btrfs subvolume snapshots, macOS APFS `cp -c -R`, XFS `cp --reflink=always -a`, single-WC + `svn changelist`, or sparse checkout for large SVN monorepos.
   - **Strict Engineering Governance**: built-in task decomposition, cumulative session call cap (asked once per session with Direct-Edit and AFK exceptions; cap, never a quota to burn), full-surface review (committed + staged + unstaged + untracked), Leader primary + risk-triggered independent second review (P0/P1 gate, default 1 rework loop with a narrow second rework only for unresolved security/data-loss P0), human milestone sign-off and periodic `/go-work retro` reminders.

2. **[`mcp/ai-bridge-mcp/`](mcp/ai-bridge-mcp/README.md)** — Zero-dependency Python 3.9+ stdio MCP bridge supporting **5 mainstream coding agent CLIs** (**Codex**, **Antigravity (`agy`)**, **Claude Code (`claude`)**, **OpenCode (`opencode`)**, and **DeepSeek Harness (`dsh`)**) with default top-tier model presets (`gpt-6.1-sol` `high`, `gemini-4-neon-high`, `claude-opus-5-5` `high`, `deepseek-flash-max`), detached async Git worktree workers, cross-model `*_review`, process-group cleanup, ownership manifests, and a live terminal dashboard (`watch.py`).

---

## v1.10.0 Highlights

- **Schema-First**. Before parallel work, agree on exact fields, errors and examples. Connect the actual producer and consumer and inspect the rendered result. Mock only unaffected external dependencies.
- **Fresh evidence**. Replay raw inputs through the final output when algorithms or checks change. Test normal and failing samples. Check migrated settings in each affected child process, inspect the shipped artifact and exercise new UI flows. Missing required coverage means at most `partial`.
- **Batched fixes**. Group compatible fixes already known for one goal in one isolated slice. Keep the highest applicable review requirement, one approval per candidate for full-access landing and independent review for high-risk changes before merge.
- **Bridge preflight**. The new `required_actions` field separates needs from grants. Authenticated remote reads require both `remote-read` and `credentialed`. Async starts return a `wait_hint`. Operators can opt into `AI_BRIDGE_NICE` and `AI_BRIDGE_BUILD_JOBS` to reduce resource contention. See the [bridge guide](mcp/ai-bridge-mcp/README.md) for details.
- **Compact workflow**. `SKILL.md` stays around 12 KB. Mode B groups its eight checks into three steps.
- **4 Core Ledgers + Optional Tier-R Hosts**. Multi-round projects share one Regression Matrix per repo. Record `perf:` baselines with targets and test conditions. Verification leaves the matrix unchanged.
- **Integration checks**. Run L2 cross-module smoke immediately on risk triggers, including shared contracts and first integration across tracks. Large repos can also schedule routine L2 checks (≤5 minutes) every 2–3 landing cycles. After 3–4 cycles, consider a fresh session for unfinished work before context fills up.
- **Auto-Gear** keeps ordinary low-risk edits to 1–2 files and ≤50 lines. Mechanical presentation-only changes may touch up to 8 files and ≤50 net changed lines with no logic or configuration changes. All trust, ownership, idle and lock checks still apply.
- **Open milestones**. If a new goal arrives while sign-off is pending, sign off and archive here or keep the milestone open and start a separate topic.
- **Windows**. Unbind ignored NTFS junctions before native worktree removal. Rejected `.cmd` arguments, executable paths and `COMSPEC` settings get separate diagnostics without exposing values.
- **Python verification**. `run_kind=verify` defaults to `PYTHONDONTWRITEBYTECODE=1` to avoid bytecode drift.

### Workflow and platform notes

- **Mode B native Auto-Gear** — For small edits in a native Git main checkout, `native_idle` requires confirmed exclusive use and public Git checks both before and under the landing lock. It never reads private MCP state.
- **Step 2 conditional Design Brief** — Freeze risky decisions before dispatch. Each affected Worker gets contracts, invariants and acceptance criteria inline, pauses conflicting work and reports evidence to the Leader.
- **Step 4.5b requirements-first verification** — For critical UI and user flows, a fresh verifier derives scenarios from the user goal and a blind `{id, criterion}` view before seeing prior results. Existing verify permissions and the 16-field receipt still apply.
- **Windows Codex read-only sandbox & operator external worktree roots** — All non-`full_access` Windows Codex runs (`read-only` ask/review as well as `workspace-write`) now pass `-c windows.sandbox="unelevated"` so `--ignore-user-config` never silently blocks read-only shell commands while OS write restrictions stay enforced. Operators can also configure a dedicated external `AI_BRIDGE_WORKTREE_ROOT` outside `%LOCALAPPDATA%`/`%TEMP%` (validated for absolute path, no user symlinks/reparse points, non-repo boundaries, and no shared/system/temp roots; permissions/ACLs on the dedicated root are tightened to user-private) while keeping tool-level `worktree_root` arguments strictly confined.

- **Native Windows without WSL2** — The bridge uses only the Python 3.9+ standard library and calls Win32 through `ctypes`. `LockFileEx` supports shared, exclusive and nonblocking locks (SH/EX/NB). Job Objects manage CLI trees, `GetProcessTimes` guards against PID reuse, and Toolhelp32 checks process names.
- **Windows installation and isolation** — PowerShell verifies the release SHA before checkout and creates `.cmd` shims. Handle-pinned reads reject reparse points, including NTFS junctions. The BatBadBut-safe launcher validates `.cmd` and `.bat` wrapper arguments. CI covers Windows, macOS and Linux.
- **Cohesive 20–30m slices, 60m default timeout & warm-cache Worker self-audit** — Default `worker_timeout_sec`, `*_task_start` `timeout_sec`, and `ai-bridge-wait` `--timeout-sec` all align at **`3600s` (60 min, max `7200s`)** alongside `*_land_full_access` so slower models or backend load spikes do not prematurely cut off 20–30m slices (upgrading preserves existing `~/.config/go-work/config.json`; raise older saved `worker_timeout_sec` values such as `1680` or `2700` manually). Leaders batch small `<10m` same-module tasks into cohesive 20–30m slices, and Workers self-audit their full diff + untracked files while context is warm before finishing (catching races, handle leaks and error-cleanup bugs in Run 1). Pre-launch resume rollback is atomic under `hold_ancestor_leases` → `locked(job_id)` with unique per-attempt snapshot nonces so delayed stale status checks can never delete a newer retry snapshot.
- **Rework cap guardrail & review convergence** — `candidate_inspect`, `*_task_start`, `*_task_status` and `*_task` expose `resume_count`, attach `rework_cap_warning` on the 2nd rework (reserved for unresolved security/data-loss P0), and block 3rd+ reworks fail-closed unless `allow_extra_rework=true` with a non-empty `extra_rework_reason` (validated only, never logged). Leaders triage Reviewer P0/P1s for practical triggerability, bundle fixes into one rework, stop looping via Review 2-Strike, scope `since_snapshot` delta reviews to prior P0/P1 closure plus delta regressions, and may verify small non-high-risk localized reworks directly.
- **[`/go-work regress`](skills/go-work/references/regress.md)** runs integration suites and authorized device, visual and compatibility scenarios without editing business code. Maintain only affected scenarios during landing.
- **Mixed versions** — For protocol, wire field or persisted schema changes, check how new clients work with older live servers and older clients work with new servers. Parallel waves report each track as it finishes.
- **Small changes** — `small_task_policy` defaults to `"ask"`. In Mode A, direct edits require an idle `workspace_status`, an owned checkout and the landing lock. Busy or unknown status keeps the full workflow. Parallel work retains full isolation and high-risk work receives independent second review.
- **Review and landing** — The bridge reports rework scope, truncated reviews and incomplete Host receipts. [Local landing](skills/go-work/references/host-local.md) and [remote or device checks](skills/go-work/references/host-remote.md) have separate guides.
- **Closeout** — The local handoff holds the audit trail. A finished task or verified `/go-work retro` ends with a short summary. If only milestone sign-off remains, reply here to sign off and archive. A [5–10 line handoff](skills/go-work/references/handoff-and-tables.md#2-step-5-structured-closeout) appears only when an unfinished milestone needs a fresh session or the next Leader must continue active or unmerged tracks. The first line, `/go-work`, loads the workflow automatically.
- **Fast landing** — For docs, `AGENTS.md` and standalone `devtools/` helpers with no business runtime or existing test-suite changes, [local verification](skills/go-work/references/host-local.md#2-local-run-kinds) uses each changed script's `--self-test` and targeted doc, link and contract checks.

## Quick Start

### Prerequisites
- **Skill (`skills/go-work/`)**: Any modern coding agent (Antigravity, Codex, Claude Code, Cursor, OpenCode, Copilot) on Git or SVN.
- **Optional MCP bridge (`mcp/ai-bridge-mcp/`)**: macOS, Linux (POSIX), or native Windows (no WSL2), Python >= 3.9, and authenticated CLIs for your engines. On Windows, use Git for Windows and the `py -3` launcher. Git >= 2.30 recommended; Git >= 2.20 supported for core worktrees.

### 1. Install the `go-work` Skill

- **Universal (`skills.sh` — works with Codex, Claude Code, Cursor, Antigravity, Copilot, etc.)**:
  ```bash
  npx skills add AiTaste/go-work
  ```
- **Manual install**:
  - Antigravity: `mkdir -p ~/.gemini/config/skills && cp -R skills/go-work ~/.gemini/config/skills/go-work`
  - Codex: `mkdir -p ~/.codex/skills && cp -R skills/go-work ~/.codex/skills/go-work`
  - Claude Code: `mkdir -p ~/.claude/skills && cp -R skills/go-work ~/.claude/skills/go-work`
  - OpenCode: `mkdir -p ~/.config/opencode/skills && cp -R skills/go-work ~/.config/opencode/skills/go-work`
  - Shared agent skills: `mkdir -p ~/.agents/skills && cp -R skills/go-work ~/.agents/skills/go-work`

### 2. (Optional) Enable Cross-Model Pairing with `ai-bridge-mcp` + Live Dashboard

`npx skills add` installs only the Skill. Use these commands only once the `v1.10.0` tag is available. Set `GO_WORK_SHA` in your shell environment to the independently verified 40-character lowercase release commit SHA. To pair Antigravity with Codex, run the block for your platform below, which verifies the `v1.10.0` release commit against `GO_WORK_SHA` before checkout, registers `ai-codex`, and sets up the dashboard and wait commands.

**macOS and Linux (POSIX)** — Put `~/.local/bin` on `PATH` and restart your AI session once after installation.

```bash
( set -euo pipefail
  EXPECTED_SHA="${GO_WORK_SHA:?Set GO_WORK_SHA to the verified v1.10.0 release commit SHA}"
  git clone --no-checkout --branch v1.10.0 --depth 1 https://github.com/AiTaste/go-work.git "$HOME/.local/share/go-work"
  test "$(git -C "$HOME/.local/share/go-work" rev-parse 'v1.10.0^{commit}')" = "$EXPECTED_SHA"
  git -C "$HOME/.local/share/go-work" checkout --detach "$EXPECTED_SHA"
  agy mcp add ai-codex -- python3 "$HOME/.local/share/go-work/mcp/ai-bridge-mcp/server.py" --mode codex
  mkdir -p "$HOME/.local/bin"
  chmod +x "$HOME/.local/share/go-work/mcp/ai-bridge-mcp/watch.py" "$HOME/.local/share/go-work/mcp/ai-bridge-mcp/wait.py"
  ln -sf "$HOME/.local/share/go-work/mcp/ai-bridge-mcp/watch.py" "$HOME/.local/bin/ai-bridge-watch"
  ln -sf "$HOME/.local/share/go-work/mcp/ai-bridge-mcp/wait.py" "$HOME/.local/bin/ai-bridge-wait"
)
```

**Windows (PowerShell)**

```powershell
& {
    $ErrorActionPreference = 'Stop'
    $expectedSha = [string]$env:GO_WORK_SHA
    if ($expectedSha -cnotmatch '\A[0-9a-f]{40}\z') { throw 'Set GO_WORK_SHA to the verified v1.10.0 release commit SHA' }
    if (-not $env:LOCALAPPDATA) { throw 'LOCALAPPDATA is required' }
    $repo = "$env:LOCALAPPDATA\go-work"
    git clone -c core.autocrlf=false --no-checkout --branch v1.10.0 --depth 1 https://github.com/AiTaste/go-work.git "$env:LOCALAPPDATA\go-work"
    if ($LASTEXITCODE -ne 0) { throw 'Clone failed' }
    $actualSha = git -C $repo rev-parse 'v1.10.0^{commit}'
    if ($LASTEXITCODE -ne 0 -or $actualSha -cne $expectedSha) { throw 'Release SHA mismatch' }
    git -C $repo -c core.autocrlf=false checkout --detach $expectedSha
    if ($LASTEXITCODE -ne 0) { throw 'Checkout failed' }
    [void][IO.Directory]::CreateDirectory("$repo\.git\info")
    $exclude = "$repo\.git\info\exclude"
    foreach ($rule in '/bin/ai-bridge-wait.cmd', '/bin/ai-bridge-watch.cmd') {
        if (-not (Test-Path -LiteralPath $exclude) -or (Get-Content -LiteralPath $exclude) -cnotcontains $rule) {
            Add-Content -LiteralPath $exclude -Encoding Ascii -Value '', $rule
        }
    }
    $bin = "$env:LOCALAPPDATA\go-work\bin"
    [void][IO.Directory]::CreateDirectory($bin)
    Set-Content -LiteralPath "$bin\ai-bridge-wait.cmd" -Encoding Ascii -Value '@py -3 "%~dp0..\mcp\ai-bridge-mcp\wait.py" %*'
    Set-Content -LiteralPath "$bin\ai-bridge-watch.cmd" -Encoding Ascii -Value '@py -3 "%~dp0..\mcp\ai-bridge-mcp\watch.py" %*'
    agy mcp add ai-codex -- py -3 "$env:LOCALAPPDATA\go-work\mcp\ai-bridge-mcp\server.py" --mode codex
    if ($LASTEXITCODE -ne 0) { throw 'Registration failed' }
}
```

Add `"$env:LOCALAPPDATA\go-work\bin"` to your user `PATH` and restart your AI session once.

See [`mcp/ai-bridge-mcp/README.md`](mcp/ai-bridge-mcp/README.md) for all 5 engines, `AI_BRIDGE_CODEX_WRITE_NETWORK=1` (permits outbound traffic as well as loopback tests), and security boundaries.

For Mode A, follow the [bridge checklist](mcp/ai-bridge-mcp/README.md#exposed-tools-per-enabled-engine-e). Check `serverInfo.version >= 1.9.0` when exposed. Require all 9 tools (`<engine>_ask`, `<engine>_task_start`, `<engine>_task_status`, `<engine>_task_cancel`, `<engine>_review`, `<engine>_review_start`, `candidate_inspect`, `worktree_cleanup` and `workspace_status`) and confirm `worktree_cleanup.merged_only`, `workspace_status` and `<engine>_task_start.allow_extra_rework` in the schemas.

For the v1.10.0 full-access workflow, also check the loaded tool for both action arrays and the required action names. If a schema is missing, stop the affected operation. Never remove requirements to accommodate an older bridge.

### 3. Start Your First Session

Invoke `/go-work` in any Git or SVN repository. On the very first run, `go-work` creates `~/.config/go-work/config.json` with your chosen models/tools so every future session boots straight into execution.

---

## 中文简介

`go-work` 是一套经过高并发跨端项目实战打磨的 **Leader–Worker 长期工程协作 Skill**，并附带零依赖 Python 多工具跨模型 MCP 桥接服务 **`ai-bridge-mcp`**（原生适配 **Codex / Antigravity / Claude Code / OpenCode / DeepSeek Harness** 五大主流编程工具，内置默认旗舰模型：`gpt-6.1-sol (high)`、`gemini-4-neon-high`、`claude-opus-5-5 (high)`、`deepseek-flash-max`）：

- **双模式自动适配**。Mode A 由只读总控通过 MCP 桥接服务派单，Mode B 使用原生多代理和隔离工作区。
  - **Mode A** 也适合只用一种工具的 Git 用户，可启用自己的桥接服务（Codex 配 `ai-codex` 或 Claude Code 配 `ai-claude`），获得篡改检测（`candidate_digest`）、自动越界检测（`allowed_paths`，越界阻止 GO 且 full-access 审批合入硬拒绝）、增量小修（`resume_worktree` + `since_snapshot`）和 `ai-bridge-watch` 实时看板。仍可执行只读复审。
  - **Mode B** 是零安装即用、SVN 仓库、没有无头 CLI 的 IDE 和重型原生宿主工具链的首选。
- **一次配置、永久免重复提问**：首次运行用 2 个大白话问题把主力总控模型、施工模型、超时上限、默认调用预算和 SVN 隔离方式写入 `~/.config/go-work/config.json`（支持项目内 `local/go-work.json` 覆写）；Skill 本身严守供应链安全边界，绝不替用户下载外部代码或修改宿主 MCP 配置——如需跨工具协作，按上方命令在终端手动安装并校验 `v1.10.0` 提交 SHA、注册 MCP 与看板/等待命令，重启一次会话即可直接开工。
- **4 项核心记录 + 可选的 Tier-R Hosts**。多轮项目把长期规则、构建测试命令和施工环境写入版本库中的 `AGENTS.md`。派单、审查结论和下一步留在本地 `local/master-handoff-YYYYMMDD.md` 或分主题的 `local/handoff-<topic>-YYYYMMDD.md`。跨轮里程碑必须用 `local/<phase>-criteria.json` 固定验收标准，证据失效时撤回通过状态，最终由人签收。
- **回归矩阵**。每个仓库只复用一份 `docs/REGRESSION-MATRIX.md` 或被忽略的 `local/regression-matrix.md`，并在交接记录中注明路径。新建入库文件先征得用户确认，外部 PR 或尚未确认时默认用本地文件。一次性只读审计和直接小改无需建档。
- **Tier-R Hosts**。仅远端、多机、压测或真机项目使用本地 `local/<phase>-hosts.md`，兼容已有的 `local/<phase>.md`。已保存的测试主机授权不能用于 `mcp-full`。
- **Git 与大型 SVN 仓库通吃**：Git 用 `git worktree`；大型 SVN 仓库原生支持 **ZFS `zfs snapshot + clone`（毫秒级零盘耗）**、Btrfs 快照、macOS APFS `cp -c -R`、XFS `cp --reflink=always -a`、单副本互斥目录 + `svn changelist` 及稀疏检出。

### v1.10.0 亮点

- **先定契约（Schema-First）**。并行开发前先约定字段、错误和示例。验收要接通真实的生产端与消费端，检查实际渲染结果。仅允许模拟未受改动影响的外部依赖。
- **重新验证真实链路**。算法或校验条件变化后，用正常和异常原始样本复跑，检查最终输出或拒绝行为。迁移配置要检查各子进程的实际取值，发布要核对最终产物，新入口要实际操作。缺少必验场景时最多只能判 `partial`。
- **小修合批**。同目标、范围兼容的已知修补可放进一个隔离切片，按最高风险审查。高风险改动合入前要独立复审，使用全权限合入时每个候选仍须单独审批。
- **桥接预检**。`required_actions` 单列所需操作。需要认证的远程读取须分别获得 `remote-read` 和 `credentialed` 授权。异步任务返回 `wait_hint`。可按需设置 `AI_BRIDGE_NICE` 和 `AI_BRIDGE_BUILD_JOBS` 减轻资源争用。详见[桥接指南](mcp/ai-bridge-mcp/README.md)。
- **精简流程**。`SKILL.md` 保持约 12 KB。Mode B 将原有八项检查分成三步。
- **4 项核心记录**。每个仓库共用一份回归矩阵，`perf:` 记录性能基线、目标和测试条件。验证期间矩阵保持不变。
- **集成验证**。遇到共享契约变化、跨轨首次集成等风险时，立即运行 L2 跨模块冒烟测试。大仓库还可每 2–3 个合入周期运行一次 5 分钟内完成的常规 L2。经过 3–4 个周期后，建议将未完成的任务交接到新会话。
- **Auto-Gear**。普通低风险小改限 1–2 个文件、50 行。纯展示层机械同步可放宽至 8 个文件，净改动仍不超过 50 行，不能涉及逻辑或配置，信任、归属、空闲和锁检查照常执行。
- **待签收的里程碑**。同一会话收到新目标时，可立即签收归档，也可保留原里程碑并分主题跟进。
- **Windows**。清理原生工作树前先解绑被忽略的 NTFS 联接点。`.cmd` 参数、可执行文件路径和 `COMSPEC` 错误分类提示，不泄露原值。
- **Python 验证**。`run_kind=verify` 默认设置 `PYTHONDONTWRITEBYTECODE=1`，避免产生字节码文件。

### 工作流程与平台说明

- **Mode B 原生 Auto-Gear**。在 Git 主工作区做小改动前，`native_idle` 要求先确认独占使用，并在获取落地锁前和持锁后两次检查 Git 公开信息，全程不读取 MCP 私有状态。
- **Step 2 按风险启用设计简报（Design Brief）**。派单前冻结关键决策，把相关契约、不变量和验收标准直接写进每份 Worker 任务说明。遇到冲突时暂停受影响的工作，向 Leader 提交证据。
- **Step 4.5b 需求优先验收**。关键界面和用户流程优先采用全新上下文盲评。验证者先根据用户目标和仅含 `{id, criterion}` 的视图确定场景，再查看已有结论。沿用现有 verify 权限和 16 字段回执。
- **Windows 只读 Codex 沙箱与外部操作者工作树根目录**。Windows 上所有非 `full_access` 的 Codex 调用（含只读 `ask` / `review` 与 `workspace-write`）统一透传 `-c windows.sandbox="unelevated"`，解决 `--ignore-user-config` 下只读命令被策略拦截的问题同时保持 OS 写拒绝；同时支持在注册桥接时设置受检外部 `AI_BRIDGE_WORKTREE_ROOT`（置于 `%LOCALAPPDATA%`/`%TEMP%` 之外，严控绝对路径、重解析点、非 Git 仓与用户私有归属），避免未忽略 `local/` 的仓库回退到 `%TEMP%` 撞上 Codex 沙箱写限。

- **原生支持 Windows，无需 WSL2**。桥接服务只用 Python 3.9+ 标准库，通过 `ctypes` 调用 Win32。`LockFileEx` 提供共享、独占和非阻塞锁，Job Objects 管理进程树，`GetProcessTimes` 防止 PID 复用误判，Toolhelp32 核对进程名。
- **安装与只读保护**。PowerShell 先校验发布提交 SHA 再检出，并生成 `.cmd` 启动脚本。只读操作绑定文件句柄，拒绝 NTFS 联接点等重解析点。`.cmd` 和 `.bat` 包装脚本的参数经过检查，防范 BatBadBut。CI 覆盖 Windows、macOS 和 Linux。
- **20–30 分钟内聚大轨、默认 60 分钟超时与热缓存自审**。默认 `worker_timeout_sec`、`*_task_start` 超时与 `ai-bridge-wait` 超时全部对齐至 **`3600s`（60 分钟，上限 `7200s`）**，避免慢模型或负载波动过早打断 20–30 分钟大轨（升级不会覆盖已有的 `~/.config/go-work/config.json`，老机器请手动将旧的 `1680` / `2700` 调至 `3600`）；同模块 `<10m` 零碎任务合并进 20–30 分钟垂直切片；Worker 交活前趁上下文缓存热着先自审完整 diff（竞态、句柄泄漏、异常清理、边界测试）并当场修掉；预启动快照回滚改为持锁原子重校验 + 每次快照唯一 `nonce`，杜绝迟到旧请求误删新重试快照。
- **返工次数硬护栏与复审收敛**。桥接层在 `candidate_inspect`、`*_task_start`、`*_task_status` 和 `*_task` 公开 `resume_count`，第 2 次返工附带 `rework_cap_warning`（仅限未闭合的安全/丢数据 P0），第 3 次起默认硬拦截，除非显式传 `allow_extra_rework=true` 与非空 `extra_rework_reason`（仅校验不落盘）。总控理性核实复审 P0/P1 可触发性、合并单次返工、触发 Review 2-Strike 强制止损并收敛增量复审范围；非高风险局部小修可由总控直审放行。
- **按需全量回归**。`/go-work regress` 运行集成套件及获授权的真机、视觉和兼容性场景，默认不改业务代码。平时合入仅维护受影响的场景。
- **新旧版本互通**。协议、传输字段或持久化结构变动时，独立审查须覆盖新客户端连旧服、旧客户端连新服两种情况。多线并行时每完成一路就报告进度。
- **小改动先检查工作区**。默认先询问。只有工作区空闲、确认目标检出归属并持有落地锁，才可直接修改。忙碌或状态未知时走完整流程。并行任务保留完整隔离，高风险任务执行独立二审。
- **复审和合入**。桥接服务会标明返工是否越界、审查结果是否截断、宿主回执是否缺项。本地合入与远端或真机验收分开说明。
- **收尾用你的语言**。审计明细留在本地交接记录。任务完成或 `/go-work retro` 验证通过后，只看简短总结。只剩里程碑签收时，在当前会话回复即可签收归档。只有未完成的里程碑必须换会话，或下一任总控要继续处理进行中或未合入的任务时，才会给出 5–10 行接力提示。首行 `/go-work` 自动加载工作流程。
- **快速合入**。仅修改文档、`AGENTS.md` 或 `devtools/` 下的独立辅助脚本，且业务运行代码和已有测试套件均无改动时，只运行新增或修改脚本的 `--self-test`，并检查受影响的文档、链接和契约。

请在 `v1.10.0` 标签发布后再使用上方命令。安装前将环境变量 `GO_WORK_SHA` 设为独立核验过的 `v1.10.0` 发布提交 SHA（40 位小写十六进制）。校验失败会在检出前中止。

## License

MIT
