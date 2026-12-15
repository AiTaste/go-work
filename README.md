# go-work

> **Leader–Worker AI Engineering Workflow + `ai-bridge-mcp`**
> Multi-round, high-trust software engineering with cross-session handoff, built-in vertical slicing, parallel isolated execution (**Git & SVN**), Leader primary + risk-triggered second review, and a short closeout in your language.

[English](#quick-start) · [中文说明](#中文简介)

---

## What's Inside

1. **[`skills/go-work/`](skills/go-work/SKILL.md)** — Portable Agent Skill compatible with **Antigravity, Codex, Claude Code, Cursor, Windsurf, and GitHub Copilot**:
   - **Auto-adapts to your environment**: Mode A (read-only Leader + external MCP worker bridge) or Mode B (standalone native multi-agent / worktree mode).
     - **Mode A** also lets single-tool Git users enable their own bridge (Codex with `ai-codex` or Claude Code with `ai-claude`) for tamper detection (`candidate_digest`), automatic scope-violation detection (`allowed_paths`, blocking review and rejecting full-access approval/landing), incremental micro-rework (`resume_worktree` + `since_snapshot`) and the `ai-bridge-watch` live dashboard.
     - **Mode B** is the first choice for zero-install use, SVN repositories, IDEs without a headless CLI and heavy native host toolchains.
   - **Ask-once local config (`~/.config/go-work/config.json`)**: saves your preferred Leader/Worker models, timeout, default call cap, MCP bridge, and SVN strategy once—never asks again on future rounds (with optional per-project `local/go-work.json` override).
   - **[3 Core Ledgers + 3 Optional Plugins](skills/go-work/references/handoff-and-tables.md)**. Track durable rules and Worker Environment in `AGENTS.md`. Keep dispatches, reviews and next priorities in the ignored `local/master-handoff-YYYYMMDD.md` or `local/handoff-<topic>-YYYYMMDD.md`. Multi-round milestones require ignored `local/<phase>-criteria.json` with immutable criteria, fresh evidence and human sign-off.
   - **Reuse existing files in place**. Plugin A syncs `docs/CURRENT-STATUS.md` and `docs/TODO.md` only where present or requested. Plugin B uses `local/<phase>-hosts.md` or legacy `local/<phase>.md` for Tier-R topology and user-approved test hosts only. Plugin C tracks `docs/REGRESSION-MATRIX.md` on demand. Ordinary projects can close out locally without creating extra docs.
   - **Git & Large SVN Ready**: `git worktree` for Git; **ZFS `zfs snapshot` + `zfs clone`**, Btrfs subvolume snapshots, macOS APFS `cp -c -R`, XFS `cp --reflink=always -a`, single-WC + `svn changelist`, or sparse checkout for large SVN monorepos.
   - **Strict Engineering Governance**: built-in task decomposition, cumulative session call cap (asked once per session with Direct-Edit and AFK exceptions; cap, never a quota to burn), full-surface review (committed + staged + unstaged + untracked), Leader primary + risk-triggered independent second review (P0/P1 gate, default 1 rework loop with a narrow second rework only for unresolved security/data-loss P0), human milestone sign-off and periodic `/go-work retro` reminders.

2. **[`mcp/ai-bridge-mcp/`](mcp/ai-bridge-mcp/README.md)** — Zero-dependency Python 3.9+ stdio MCP bridge supporting **5 mainstream coding agent CLIs** (**Codex**, **Antigravity (`agy`)**, **Claude Code (`claude`)**, **OpenCode (`opencode`)**, and **DeepSeek Harness (`dsh`)**) with default top-tier model presets (`gpt-6.1-sol` `high`, `gemini-4-neon-high`, `claude-opus-5-5` `high`, `deepseek-flash-max`), detached async Git worktree workers, cross-model `*_review`, process-group cleanup, ownership manifests, and a live terminal dashboard (`watch.py`).

---

## v1.8.0 Highlights

- **Mode B native Auto-Gear** — For small edits in a native Git main checkout, `native_idle` requires confirmed exclusive use and public Git checks both before and under the landing lock. It never reads private MCP state.
- **Step 2 conditional Design Brief** — Freeze risky decisions before dispatch. Each affected Worker gets contracts, invariants and acceptance criteria inline, pauses conflicting work and reports evidence to the Leader.
- **Step 4.5b requirements-first verification** — For critical UI and user flows, a fresh verifier derives scenarios from the user goal and a blind `{id, criterion}` view before seeing prior results. Existing verify permissions and the 16-field receipt still apply.
- **Plan-1 Skill slimming** — A shorter `SKILL.md` points to detailed references and keeps Step 5 closeout guardrails intact.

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

`npx skills add` installs only the Skill. To pair Antigravity with Codex, first obtain the verified `v1.8.0` release commit SHA from a trusted source independent of the tag. Set `GO_WORK_SHA` in your shell (`$env:GO_WORK_SHA` in PowerShell) to those 40 lowercase hex digits. Run the block for your platform.

**macOS and Linux (POSIX)** — Put `~/.local/bin` on `PATH` and restart your AI session once after installation.

```bash
( set -euo pipefail
  EXPECTED_SHA="${GO_WORK_SHA:?Set GO_WORK_SHA to the verified v1.8.0 release commit SHA}"
  git clone --no-checkout --branch v1.8.0 --depth 1 https://github.com/AiTaste/go-work.git "$HOME/.local/share/go-work"
  test "$(git -C "$HOME/.local/share/go-work" rev-parse 'v1.8.0^{commit}')" = "$EXPECTED_SHA"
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
    if ($expectedSha -cnotmatch '\A[0-9a-f]{40}\z') { throw 'Set GO_WORK_SHA to the verified v1.8.0 release commit SHA' }
    if (-not $env:LOCALAPPDATA) { throw 'LOCALAPPDATA is required' }
    $repo = "$env:LOCALAPPDATA\go-work"
    git clone -c core.autocrlf=false --no-checkout --branch v1.8.0 --depth 1 https://github.com/AiTaste/go-work.git "$env:LOCALAPPDATA\go-work"
    if ($LASTEXITCODE -ne 0) { throw 'Clone failed' }
    $actualSha = git -C $repo rev-parse 'v1.8.0^{commit}'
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

### 3. Start Your First Session

Invoke `/go-work` in any Git or SVN repository. On the very first run, `go-work` creates `~/.config/go-work/config.json` with your chosen models/tools so every future session boots straight into execution.

---

## 中文简介

`go-work` 是一套经过高并发跨端项目实战打磨的 **Leader–Worker 长期工程协作 Skill**，并附带零依赖 Python 多工具跨模型 MCP 桥接服务 **`ai-bridge-mcp`**（原生适配 **Codex / Antigravity / Claude Code / OpenCode / DeepSeek Harness** 五大主流编程工具，内置默认旗舰模型：`gpt-6.1-sol (high)`、`gemini-4-neon-high`、`claude-opus-5-5 (high)`、`deepseek-flash-max`）：

- **双模式自动适配**。Mode A 由只读总控通过 MCP 桥接服务派单，Mode B 使用原生多代理和隔离工作区。
  - **Mode A** 也适合只用一种工具的 Git 用户，可启用自己的桥接服务（Codex 配 `ai-codex` 或 Claude Code 配 `ai-claude`），获得篡改检测（`candidate_digest`）、自动越界检测（`allowed_paths`，复审拦截且 full-access 审批合入硬拒绝）、增量小修（`resume_worktree` + `since_snapshot`）和 `ai-bridge-watch` 实时看板。
  - **Mode B** 是零安装即用、SVN 仓库、没有无头 CLI 的 IDE 和重型原生宿主工具链的首选。
- **一次配置、永久免重复提问**：首次运行用 2 个大白话问题把主力总控模型、施工模型、超时上限、默认调用预算和 SVN 隔离方式写入 `~/.config/go-work/config.json`（支持项目内 `local/go-work.json` 覆写）；Skill 本身严守供应链安全边界，绝不替用户下载外部代码或修改宿主 MCP 配置——如需跨工具协作，按上方命令在终端手动安装并校验 `v1.8.0` 提交 SHA、注册 MCP 与看板/等待命令，重启一次会话即可直接开工。
- **3 项核心记录 + 3 个可选插件**。多轮项目把长期规则、构建测试命令和施工环境写入版本库中的 `AGENTS.md`。派单、审查结论和下一步留在本地 `local/master-handoff-YYYYMMDD.md` 或分主题的 `local/handoff-<topic>-YYYYMMDD.md`。跨轮里程碑必须用 `local/<phase>-criteria.json` 固定验收标准，证据失效时撤回通过状态，最终由人签收。
- **原文件直接复用**。插件 A 只同步已有或用户明确要求的 `docs/CURRENT-STATUS.md`、`docs/TODO.md`。插件 B 仅供远端、多机、压测或真机项目使用，节点信息和用户批准的测试主机名单放在 `local/<phase>-hosts.md`，兼容已有的 `local/<phase>.md`。插件 C 按需启用入库的 `docs/REGRESSION-MATRIX.md`。普通项目只更新本地交接记录和适用的验收文件，无需创建空文档。
- **Git 与大型 SVN 仓库通吃**：Git 用 `git worktree`；大型 SVN 仓库原生支持 **ZFS `zfs snapshot + clone`（毫秒级零盘耗）**、Btrfs 快照、macOS APFS `cp -c -R`、XFS `cp --reflink=always -a`、单副本互斥目录 + `svn changelist` 及稀疏检出。

### v1.8.0 亮点

- **Mode B 原生 Auto-Gear**。在 Git 主工作区做小改动前，`native_idle` 要求先确认独占使用，并在获取落地锁前和持锁后两次检查 Git 公开信息，全程不读取 MCP 私有状态。
- **Step 2 按风险启用设计简报（Design Brief）**。派单前冻结关键决策，把相关契约、不变量和验收标准直接写进每份 Worker 任务说明。遇到冲突时暂停受影响的工作，向 Leader 提交证据。
- **Step 4.5b 需求优先验收**。关键界面和用户流程优先采用全新上下文盲评。验证者先根据用户目标和仅含 `{id, criterion}` 的视图确定场景，再查看已有结论。沿用现有 verify 权限和 16 字段回执。
- **Plan-1 精简 Skill**。`SKILL.md` 将细节移至参考文档，完整保留 Step 5 收尾规则。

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

先从独立可信来源核实 `v1.8.0` 发布提交的 40 位小写十六进制 SHA，再设置环境变量 `GO_WORK_SHA`。上方安装命令会在检出前核对标签指向的提交，校验失败即中止。

## License

MIT
