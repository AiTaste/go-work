# go-work

**把你的 AI 编程工具变成一支有纪律的工程团队——Git Worktree / 大型 SVN 隔离并行开发、跨模型独立代码审查、跨会话无缝交接。**

[English](README.md) · 简体中文

[![Release](https://img.shields.io/badge/release-v1.16.0-blue)](CHANGELOG.md)
[![License: MIT](https://img.shields.io/badge/license-MIT-green)](LICENSE)
[![Platforms](https://img.shields.io/badge/platforms-macOS%20%7C%20Linux%20%7C%20Windows-lightgrey)](mcp/ai-bridge-mcp/README.md)
[![Python](https://img.shields.io/badge/MCP%20bridge-Python%203.9%2B%20%7C%20zero--deps-informational)](mcp/ai-bridge-mcp/README.md)
[![VCS](https://img.shields.io/badge/VCS-Git%20%26%20SVN-orange)](skills/go-work/references/vcs-and-mode-b.md)

`go-work` 是一套跨平台、可移植的 **Agent Skill**，并附带零依赖 Python **MCP 桥接服务（`ai-bridge-mcp`）**，原生支持 **Claude Code、Codex、Antigravity、Cursor、Windsurf、OpenCode 和 GitHub Copilot**。

它专为多轮复杂需求、跨模块重构和高风险工程任务打造——解决单会话上下文爆炸、改乱主分支、模型“既当运动员又当裁判”的痛点；日常随手小改无需启用。

---

## 为什么需要 `go-work`？

| 普通 AI 编程会话的常见痛点 | `go-work` 如何解决 |
|---|---|
| **长任务上下文爆炸、换会话失忆** —— 需求做两天上下文就满，新开窗口忘了架构决策，也分不清哪些真测过、哪些没测。 | **跨会话交接 + 不可篡改的验收标准** —— 长期规范沉淀在 `AGENTS.md`，派单与审查摘要留在被忽略的 `local/` 交接文档，里程碑验收绑定新鲜证据并由人工签收。 |
| **同一模型自写自审、盲区放行** —— 让写代码的同一个模型自查，极易漏掉并发竞态、安全漏洞或被偷偷削弱的测试。 | **总控规划审查 + 跨模型独立二审** —— 你的主力 AI 负责拆解与主审，隔离 Worker 负责编码；高风险改动强制触发独立二审（支持 Claude/Gemini 审 Codex，或反向配对）。 |
| **并行改代码撞车、乱改无关文件** —— 多任务同时跑把主分支搞脏，或者顺手改动了任务范围外的核心代码。 | **Git Worktree 与大型 SVN 隔离策略** —— Git 并行开发在独立 worktree 中进行（SVN 支持 CoW 克隆、稀疏检出或单副本互斥目录 + `svn changelist`）；Git 桥接模式提供 `allowed_paths` 越界检测（越界阻止 GO/审批）、`candidate_digest` 篡改校验与串行合入锁。 |
| **Mock 跑绿 ≠ 真实可用** —— 沙箱里单元测试全绿，但合入后联调报错、配置未透传、真机或浏览器打不开。 | **分层真实验收** —— Worker 只跑切片快测，合入后由 Host 跑真实联调与集成验收、检查新旧版本互通，并支持按需运行 `/go-work regress`。 |
| **等后台 Agent 狂烧 Token、像黑盒** —— 反复轮询后台任务白白消耗额度，也不知道到底卡在哪一步。 | **零 Token 唤醒 + 实时终端看板** —— `ai-bridge-wait` 在后台零模型调用唤醒，`ai-bridge-watch` 提供 `top` 风格的实时任务状态看板。 |

---

## 工作流程一览

```mermaid
flowchart LR
    U["你"] --> L["Leader 总控<br/>澄清目标 · 垂直切片 · 冻结契约"]
    L --> W1["Worker 1<br/>独立 Worktree / SVN"]
    L --> W2["Worker 2<br/>独立 Worktree / SVN"]
    W1 --> R["Leader 主审 +<br/>跨模型独立二审"]
    W2 --> R
    R -->|"发现 P0/P1<br/>（受控返工）"| W1
    R -->|"通过 GO"| H["Host 集成落地<br/>合入与真实环境验收"]
    H --> C["10 秒人话总结<br/>+ 交接 / 签收"]
    C --> U
```

三条命令覆盖完整研发闭环：

- **`/go-work`** —— 启动或接续多轮开发任务（遇到低风险微小改动会自动提示走轻量快车道）。
- **`/go-work regress`** —— 按需运行仓库级场景回归矩阵（`auto:` / `live:` / `visual:` / `compat:` / `perf:`），默认不改业务代码。
- **`/go-work retro`** —— 基于真实回执做工程复盘，把高频踩坑沉淀为确定性脚本或精简规则。

**自动模式（Auto Mode）** 仅在当前会话显式启用。首次运行会自动检测并保存默认配置，后续会话不会因此开启自动模式。

- `/go-work auto` 在规划拆分后动态估算累计调用上限 `call_cap`，优先采用你本轮指定的上限。中途输入可无缝切入自动模式，继承既有预算、已耗次数与在途 worktree 而不重启任务。执行中自主做出可逆决策，启动、切换和转向时简短通知，无需等待回复。调用次数或用户明确指定的合入次数触顶即交接，不自行加额。
- `/go-work regress auto` 运行全部安全的本地自动化套件，报告跳过的检查和覆盖缺口。
- `/go-work retro auto` 根据实际证据应用并验证安全的仓库内改进。常规收尾不会自动触发复盘。

收尾摘要会说明关键决策、理由和待办事项。仓库信任、沙箱隔离、独立复审和手动合入约束不变。推送、部署和里程碑签收仍由你负责。

---

## 快速上手（30 秒开跑）

> **桥接升级须知**　`v1.11.0` 引入了四接口变更。替换 Skill 前，请先按[升级步骤](mcp/ai-bridge-mcp/README.md#register-as-an-mcp-server)处理旧任务。

### 1. 安装 `go-work` Skill（零依赖、装完即用）

- **通用一键安装（`skills.sh`，支持 Claude Code、Codex、Antigravity、Cursor、Windsurf、Copilot、OpenCode）**：
  ```bash
  npx skills add AiTaste/go-work
  ```

<details>
<summary>手动复制安装路径（不使用 npx）</summary>

- **Antigravity**：`mkdir -p ~/.gemini/config/skills && cp -R skills/go-work ~/.gemini/config/skills/go-work`
- **Codex**：`mkdir -p ~/.codex/skills && cp -R skills/go-work ~/.codex/skills/go-work`
- **Claude Code**：`mkdir -p ~/.claude/skills && cp -R skills/go-work ~/.claude/skills/go-work`
- **OpenCode**：`mkdir -p ~/.config/opencode/skills && cp -R skills/go-work ~/.config/opencode/skills/go-work`
- **通用共享目录**：`mkdir -p ~/.agents/skills && cp -R skills/go-work ~/.agents/skills/go-work`

</details>

### 2. 在任意 Git 或 SVN 仓库中输入 `/go-work`

首次运行时，它会用**最多 2 个大白话问题**（SVN 仓库会额外确认隔离策略）保存你的默认偏好到 `~/.config/go-work/config.json`（支持用被忽略的 `local/go-work.json` 按项目覆盖），此后会话跳过新手引导并沿用已保存偏好。

### 3. （可选）开启跨模型协作、沙箱 Git Worktree 与实时看板（`ai-bridge-mcp`）

`npx skills add` 仅安装 Skill。如果你想实现跨模型配对（例如 Antigravity + Codex、Claude Code + Codex），或单工具 Git 用户想获得篡改检测、越界检测与实时看板，请按下方命令安装 `ai-bridge-mcp`。Tier 1 引擎（`codex`、`claude`）默认运行在封闭 OS 沙箱内；Tier 1.5 与 Tier 2 的隔离边界见下方引擎表。

- **环境要求**：macOS、Linux（POSIX）或**原生 Windows（无需 WSL2）**；Python >= 3.9（零第三方依赖）；已登录的对应引擎 CLI；推荐 Git >= 2.30，核心 worktree 支持 Git >= 2.20（Windows 请使用 Git for Windows 与 `py -3`）。

**升级前**，停止派发，等待所有任务及子进程结束，用旧版核对结果并处理待合并的候选改动。状态不明时暂停升级。确认完成后，停止旧服务、客户端和辅助工具，保留旧安装、工作树、快照、回执和私有状态。状态格式不同的版本不得共享状态。

从 v1.11.0–v1.15.0 升级到 v1.16.0 时沿用 `v1.11` 状态目录。仅跨状态格式升级时才需使用新目录。

**校验发布提交**　先从独立可信来源核验 `v1.16.0` 发布提交的完整 SHA，并设置 `GO_WORK_SHA`（PowerShell 用 `$env:GO_WORK_SHA`）。按平台选择全新安装或下方的升级脚本，只运行其中一个。全新安装还会注册 `ai-codex` 并安装 `ai-bridge-watch` 和 `ai-bridge-wait`。

**全新安装 · macOS / Linux（Bash / zsh）** —— 将 `~/.local/bin` 加入 `PATH`，安装后重启一次 AI 会话：

```bash
( set -euo pipefail
  EXPECTED_SHA="${GO_WORK_SHA:?Set GO_WORK_SHA to the verified v1.16.0 release commit SHA}"
  test "${#EXPECTED_SHA}" -eq 40
  test -z "${EXPECTED_SHA//[0123456789abcdef]/}"
  git clone --no-checkout --branch v1.16.0 --depth 1 https://github.com/AiTaste/go-work.git "$HOME/.local/share/go-work"
  test "$(git -C "$HOME/.local/share/go-work" rev-parse 'v1.16.0^{commit}')" = "$EXPECTED_SHA"
  git -C "$HOME/.local/share/go-work" checkout --detach "$EXPECTED_SHA"
  agy mcp add ai-codex -- python3 "$HOME/.local/share/go-work/mcp/ai-bridge-mcp/server.py" --mode codex
  mkdir -p "$HOME/.local/bin"
  chmod +x "$HOME/.local/share/go-work/mcp/ai-bridge-mcp/watch.py" "$HOME/.local/share/go-work/mcp/ai-bridge-mcp/wait.py"
  ln -sf "$HOME/.local/share/go-work/mcp/ai-bridge-mcp/watch.py" "$HOME/.local/bin/ai-bridge-watch"
  ln -sf "$HOME/.local/share/go-work/mcp/ai-bridge-mcp/wait.py" "$HOME/.local/bin/ai-bridge-wait"
)
```

<details>
<summary><strong>全新安装 · Windows（PowerShell）</strong> —— 点击展开 SHA 校验安装与启动脚本</summary>

将 `"$env:LOCALAPPDATA\go-work\bin"` 加入用户 `PATH`，安装后重启一次 AI 会话：

```powershell
& {
    $ErrorActionPreference = 'Stop'
    $expectedSha = [string]$env:GO_WORK_SHA
    if ($expectedSha -cnotmatch '\A[0-9a-f]{40}\z') { throw 'Set GO_WORK_SHA to the verified v1.16.0 release commit SHA' }
    if (-not $env:LOCALAPPDATA) { throw 'LOCALAPPDATA is required' }
    $repo = "$env:LOCALAPPDATA\go-work"
    git clone -c core.autocrlf=false --no-checkout --branch v1.16.0 --depth 1 https://github.com/AiTaste/go-work.git "$env:LOCALAPPDATA\go-work"
    if ($LASTEXITCODE -ne 0) { throw 'Clone failed' }
    $actualSha = git -C $repo rev-parse 'v1.16.0^{commit}'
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

</details>

<details>
<summary><strong>升级已有安装（仅限干净的工作区）</strong></summary>

**macOS / Linux (Bash / zsh)**

```bash
( set -euo pipefail
  EXPECTED_SHA="${GO_WORK_SHA:?Set GO_WORK_SHA to the verified v1.16.0 release commit SHA}"
  test "${#EXPECTED_SHA}" -eq 40
  test -z "${EXPECTED_SHA//[0123456789abcdef]/}"
  dirty="$(git -C "$HOME/.local/share/go-work" status --short)"
  test -z "$dirty"
  git -C "$HOME/.local/share/go-work" fetch --tags --depth 1 origin tag v1.16.0
  test "$(git -C "$HOME/.local/share/go-work" rev-parse 'v1.16.0^{commit}')" = "$EXPECTED_SHA"
  git -C "$HOME/.local/share/go-work" checkout --detach "$EXPECTED_SHA"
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
    if ($expectedSha -cnotmatch '\A[0-9a-f]{40}\z') { throw 'Set GO_WORK_SHA to the verified v1.16.0 release commit SHA' }
    if (-not $env:LOCALAPPDATA) { throw 'LOCALAPPDATA is required' }
    $repo = "$env:LOCALAPPDATA\go-work"
    if (-not (Test-Path -LiteralPath "$repo\.git" -PathType Container)) { throw 'Missing go-work checkout' }
    $dirty = git -C $repo status --short
    if ($LASTEXITCODE -ne 0 -or $dirty) { throw 'A clean checkout is required' }
    git -C $repo fetch --tags --depth 1 origin tag v1.16.0
    if ($LASTEXITCODE -ne 0) { throw 'Fetch failed' }
    $actualSha = git -C $repo rev-parse 'v1.16.0^{commit}'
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
}
```

升级脚本只更新检出目录和两个辅助命令。请同步更新同一版本的 Skill（含参考文档）、所有调用方和提示词，核对注册路径与权限。从 v1.11 以前的版本升级时，为服务和辅助工具统一设置全新的私有 `AI_BRIDGE_STATE_DIR`。重启桥接服务和客户端会话，用 `tools/list` 核对实际接口后再派发。回滚前也要先排空任务，再恢复配套版本及其原有状态并重启。

</details>

> 如果你使用 **Claude Code**、**Codex CLI** 或 **OpenCode** 作为主力总控（或单工具 Git 用户配合 `--mode codex` / `--mode claude`），请按你的宿主 CLI 和目标 Worker 引擎调整 `mcp add` 命令与 `--mode <engine>` 参数——详见 [mcp/ai-bridge-mcp/README.md](mcp/ai-bridge-mcp/README.md#quick-setup)（同时包含升级脚本、全部 5 大引擎配置、Mode A [工具与 Schema 校验清单](mcp/ai-bridge-mcp/README.md#exposed-tools-per-enabled-engine-e)、可选 Codex 写任务联网开关 `AI_BRIDGE_CODEX_WRITE_NETWORK=1`——用于本地回环测试，注意同时会放开沙箱内出网流量——以及可选全权限宿主落地）。

---

## 两种模式，一套工作流

`mode` 为 `"auto"` 时会自动按环境适配（也支持手动固定为 `"mcp"` 或 `"native"`）：

| | 原生模式（Mode B） | MCP 桥接模式（Mode A · `ai-bridge-mcp`） |
|---|---|---|
| **安装成本** | 零安装 —— 只需 Skill | 本地零依赖 Python stdio MCP 服务 |
| **适用场景** | 零安装即用、**SVN 仓库**、没有无头 CLI 的 IDE（Cursor、Windsurf、Copilot）、重型原生构建工具链（Xcode、.NET/WPF） | **跨模型协作**（如 Claude/Antigravity + Codex），或**单工具 Git 用户**（Codex 配 `ai-codex`、Claude Code 配 `ai-claude`）想要桥接级篡改与越界检测 |
| **隔离机制** | 原生 Git worktree + 归属 sidecar；大型 SVN 支持 ZFS/Btrfs 快照、APFS/XFS 写时复制克隆、单副本互斥目录 + `svn changelist` 或稀疏检出 | 后台独立 Git worktree、进程组 / Windows Job Object 清理、Tier 1/1.5 OS 沙箱（Tier 2 默认 fail-closed）、`allowed_paths` 越界检测阻止 GO 与全权限审批合入（仍允许只读诊断复审） |
| **校验与体验** | 原生子代理 / 顺序复审、公开 Git `native_idle` 检查、共享合入锁 | `candidate_digest` 篡改检测、增量微返工（`resume_worktree` + `since_snapshot`）、零 Token `ai-bridge-wait`、`ai-bridge-watch` 实时看板 |

---

## 支持的工具、引擎与平台

### Skill 宿主兼容
原生支持 **Claude Code、Codex、Antigravity（`agy`）、Cursor、Windsurf、OpenCode、GitHub Copilot**，通吃 **Git 与大型 SVN 仓库**。

### `ai-bridge-mcp` 内置 5 大 CLI 引擎与默认旗舰模型

| 引擎（`--mode`） | CLI 命令 | 默认模型 | 隔离等级 |
|---|---|---|---|
| **Codex (`codex`)** | `codex` | `gpt-6.1-sol`（`high`） | Tier 1 —— OS 沙箱 + 封闭配置/规则（默认断网） |
| **Claude Code (`claude`)** | `claude` | `claude-opus-5-5`（`high`） | Tier 1 —— OS Shell 沙箱 + 禁用外部 Hooks/MCP 继承 |
| **Antigravity (`agy`)** | `agy` | `gemini-4-neon-high`（`high`） | Tier 1.5 —— OS 沙箱（仅限受信任仓库，工作区 Hooks 未封口） |
| **OpenCode (`opencode`)** | `opencode` | `anthropic/claude-opus-5-5`（`high`） | Tier 2 —— 默认 fail-closed；只读为应用层策略，写任务需显式开启**无 OS 内核文件系统沙箱**权限 |
| **DeepSeek Harness (`deepseek`)** | `dsh` | `deepseek-flash-max`（`high`） | Tier 2 —— 默认 fail-closed；隔离能力取决于操作者显式配置的已验证只读/写 Profile |

---

## 核心工程护栏

- **4 项核心记录 + 可选 Tier-R Hosts**：按任务复杂度记录。长期规则记在 `AGENTS.md`，派单与审查轨迹记在本地忽略的 `local/` 交接文档，里程碑验收固定在 `local/<phase>-criteria.json`，全仓共用一份回归矩阵（`docs/REGRESSION-MATRIX.md` 或 `local/regression-matrix.md`）；仅远端/多机/真机项目才启用 Tier-R Hosts。
- **按风险自动切档**　根据行为影响、可逆性、契约、安全边界和测试覆盖判断。低风险改动通过空闲与锁检查后可直接编辑。并行任务保持隔离，中高风险任务及其返工均需独立评审。
- **返工与预算**　合并处理已确认的缺陷。仅在预算充足且取得实质进展时继续。外部操作失败并回滚或未恢复时立即停止，不重试。
- **供应链与工作区安全**：纯 Python 标准库零三方依赖，Skill 绝不替你下载外部代码、装包或改写 MCP 配置；陌生仓库默认只读，写 `local/` 前强制反泄漏校验，所有特权宿主/远端操作均需当轮人工明确授权。
- **简明收尾**　说明结果、风险与下一步，按需附上 SHA、指标或表格。

---

## `v1.16.0` 核心更新

- **宿主回执与评审**　回执支持有限的 YAML 和 Markdown 写法。评审期间任一摘要发生变化，评审即失效。可选的 `invalidated_review` 仅供诊断，不能作为 GO 证据。
- **本地验证与落地**　统一临时测试环境、临时回环端点和明确指定的本地应用、IPC、PTY/UI 测试规则。创建或恢复工作树前先校验输出限制，取消任务时返回恢复后的状态。
- **预算与调度**　按复杂度估算调用次数，`soft_target` 和验证修复预留额度均计入同一个硬上限 `call_cap`。逐条说明 `depends_on` 依赖，任务结束后及时安排就绪批次落地。满足隔离条件时，可从已验证的不可变引用打包，与无关任务并行。
- **评审与验证**　初审和增量评审可选用不同的旗舰模型。资源允许时，第二阶段默认并行运行已隔离的测试分片。评审需确认防御性改动保留正常前台交互。Block 1 分列本地测试、契约校验和真实外部协议验证结果。自动模式下的远端只读探测须在本轮获得明确授权。
- **交接与热修复**　归档历史证据，活跃交接内容控制在约 20 KB。紧急隔离热修复一次通过只需三次调用，依次由 Worker、独立评审和宿主完成。

- **模型选择**　主控和独立评审应使用旗舰推理模型，推理强度设为 `high` 或 `xhigh`。[配置指南](skills/go-work/references/setup.md#strong-model-requirement--weak-model-warning)说明了使用弱模型或低推理强度时的警告和处理方式。

桥接四接口和 `v1.11` 状态目录保持不变。

每个启用的引擎只提供四个常规工具。用 `<engine>_read` 提问或审查，用 `<engine>_write` 在隔离的 Git 工作树中改代码。所有模型调用都在后台运行。拿到 `job_id` 后按 `wait_hint` 运行 `ai-bridge-wait`，再用原引擎的 `<engine>_status` 获取结果，或用 `<engine>_cancel` 提前取消。未安装等待工具时，直接用 `<engine>_status(wait_sec=...)` 等待。

- **提问与审查**　`kind="ask"` 只读，非 Git 目录也可用。成功后检查 `answer`、原始字符数 `answer_full_chars` 和截断标志 `answer_truncated`。回答不能作为 GO 证据。审查 Git 改动请用 `kind="review"`。
- **进度与隐私**　`ai-bridge-watch` 用 `[ASK]`、`[REVIEW]`、`[TASK]` 区分提问、审查和写任务。常规日志、看板和最近任务列表均不显示提示词、回答或原始输出。

<details>
<summary>Mode A 接口核对清单</summary>

若能读取版本号，四工具接口下限为 `serverInfo.version >= 1.11.0`。宿主隐藏版本号时，只能核对实时接口。以下能力均须明确核实版本。

- `serverInfo.version >= 1.14.0` 支持在嵌套工作树仍有任务运行时并发落地。须先通过 A-01 检查，确认各工作区和可变产物相互隔离，否则串行落地。滚动并发建议将 `AI_BRIDGE_WORKTREE_ROOT` 设为已验证的仓库外目录。
- `serverInfo.version >= 1.15.0` 支持审批预留、结构化回执、独立的 RPC 并发池及按仓库隔离。无法确认时，按启动前已消费审批处理，并要求严格的 16 字段无围栏回执。
- `serverInfo.version >= 1.16.0` 支持有限的 YAML/Markdown 宿主回执语法、仅供诊断的 `invalidated_review`，并统一本地验证和落地的宿主规则。

无论能否读取版本号，都要通过 `tools/list` 核对四个常规工具和三个共享工具 `workspace_status`、`candidate_inspect`、`worktree_cleanup`。新客户端配旧服务或旧客户端配新服务都必须在派发前停止。禁止使用别名、删减字段或静默回退。

- `<engine>_read` 必填 `kind` 和 `cwd`。服务按字段是否出现校验，唯一例外是显式传入无影响的默认值 `uncommitted=false`。`ask` 只接受非空 `prompt` 和通用选项。`review` 禁用 `prompt`，可传 `instructions`、`expected_digest`，并从 `uncommitted=true`、`base`、`commit`、`since_snapshot` 中至多选一项。
- `<engine>_write` 必填 `prompt` 和 `repo_path`。可选 `base_ref`、`branch_name`、`worktree_root`、`keep_worktree`、`allowed_paths`、`resume_worktree`、`expected_digest`、`allow_extra_rework`、`extra_rework_reason`。读写通用选项为 `model`、`effort`（Codex 用 `reasoning_effort`）、`title`、`timeout_sec`。
- `<engine>_status` 和 `<engine>_cancel` 均必填 `job_id`。查询可传 `wait_sec`，取消可传 `graceful` 和 `drain_sec`。

</details>

完整版本演进记录见 **[CHANGELOG.md](CHANGELOG.md)**。

---

## 文档导航

| 文档 | 内容说明 |
|---|---|
| [skills/go-work/SKILL.md](skills/go-work/SKILL.md) | 约 16 KB 核心工作流规范 |
| [mcp/ai-bridge-mcp/README.md](mcp/ai-bridge-mcp/README.md) | MCP 桥接完整手册：5 引擎配置、工具参数、环境变量、安全边界与测试 |
| [skills/go-work/references/setup.md](skills/go-work/references/setup.md) | 首次引导、配置 Schema、Mode A 能力检查与运行故障兜底 |
| [skills/go-work/references/handoff-and-tables.md](skills/go-work/references/handoff-and-tables.md) | 4 项核心记录、条件式 Design Brief、评审严重性分级（Review Severity Rubric）、不可篡改验收标准与 Step 5 收尾 |
| [skills/go-work/references/vcs-and-mode-b.md](skills/go-work/references/vcs-and-mode-b.md) | Git/SVN 隔离矩阵、Mode A 微返工速查与 Mode B `native_idle` 守卫 |
| [skills/go-work/references/host-local.md](skills/go-work/references/host-local.md) · [host-remote.md](skills/go-work/references/host-remote.md) | 本地 Host 落地与 Step 0 环境预检、需求优先盲评与可选 Tier-R 远端/真机验收 |
| [skills/go-work/references/host-windows.md](skills/go-work/references/host-windows.md) | 仅限 Windows 主机，涵盖 PowerShell、目录联接、缓存与诊断 |
| [skills/go-work/references/regress.md](skills/go-work/references/regress.md) · [retro.md](skills/go-work/references/retro.md) | `/go-work regress` 回归矩阵与 `/go-work retro` 工程复盘手册 |
| [CHANGELOG.md](CHANGELOG.md) | 版本变更日志 |

---

## 开源协议

[MIT](LICENSE)
