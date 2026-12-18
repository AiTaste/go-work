# go-work

**把你的 AI 编程工具变成一支有纪律的工程团队——Git Worktree / 大型 SVN 隔离并行开发、跨模型独立代码审查、跨会话无缝交接。**

[English](README.md) · 简体中文

[![Release](https://img.shields.io/badge/release-v1.10.0-blue)](CHANGELOG.md)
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

---

## 快速上手（30 秒开跑）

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

下方命令会在检出前先校验 `v1.10.0` 发布提交 SHA（`10907207bdf07d2ce923ba4cad66dde64d7d6bea`），校验通过后再注册 `ai-codex` 并安装 `ai-bridge-watch` / `ai-bridge-wait`。

**macOS / Linux（Bash / zsh）** —— 将 `~/.local/bin` 加入 `PATH`，安装后重启一次 AI 会话：

```bash
( set -euo pipefail
  EXPECTED_SHA="10907207bdf07d2ce923ba4cad66dde64d7d6bea"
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

<details>
<summary><strong>Windows（PowerShell）</strong> —— 点击展开 SHA 校验安装与启动脚本</summary>

将 `"$env:LOCALAPPDATA\go-work\bin"` 加入用户 `PATH`，安装后重启一次 AI 会话：

```powershell
& {
    $ErrorActionPreference = 'Stop'
    $expectedSha = '10907207bdf07d2ce923ba4cad66dde64d7d6bea'
    if ($expectedSha -cnotmatch '\A[0-9a-f]{40}\z') { throw 'Invalid pinned v1.10.0 release commit SHA' }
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

- **4 项核心记录 + 可选 Tier-R Hosts**：长期规则记在 `AGENTS.md`，派单与审查轨迹记在本地忽略的 `local/` 交接文档，里程碑验收固定在 `local/<phase>-criteria.json`，全仓共用一份回归矩阵（`docs/REGRESSION-MATRIX.md` 或 `local/regression-matrix.md`）；仅远端/多机/真机项目才启用 Tier-R Hosts。
- **按风险自动切档（Auto-Gear）**：低风险小改动（1–2 文件、≤50 行）或纯展示/文案机械同步，在通过空闲与落地锁检查后可直接轻量修改；并行任务始终保持工作区隔离（Git worktree 或 SVN 隔离策略），高风险任务必经独立二审。
- **防死循环与受控返工**：确认的 P0/P1 合并进单次返工（仅未闭环的安全/丢数据 P0 允许第 2 次），配合 Review 2-Strike 与前提质疑机制及时止损，不陷入无休止打补丁。
- **供应链与工作区安全**：纯 Python 标准库零三方依赖，Skill 绝不替你下载外部代码、装包或改写 MCP 配置；陌生仓库默认只读，写 `local/` 前强制反泄漏校验，所有特权宿主/远端操作均需当轮人工明确授权。
- **10 秒看懂的人话收尾**：聊天窗不刷 40 位 SHA、原始日志或宽表；每轮只给 3–5 条结论、风险和下一步行动，仅在确实需要换新会话接续时才输出 5–10 行 `/go-work` 接力提示。

---

## `v1.10.0` 核心更新

- **先定契约与新鲜证据门禁** —— 并行开发前先冻结 Schema 与示例，验收接通真实生产/消费链路并用原始正常/异常样本复跑，同目标兼容小修支持合批切片。
- **桥接动作预检与资源节流** —— 拆分 `required_actions` 与 `authorized_actions`（细化 `remote-read` 与 `credentialed`），异步启动返回 `wait_hint`，支持按需开启 `AI_BRIDGE_NICE` / `AI_BRIDGE_BUILD_JOBS`。
- **同仓历史隔离与 POSIX 启动清理** —— 只读 `candidate_inspect` 忽略同仓无关已结案兄弟任务损坏，POSIX 启动失败清理期间保留活跃子进程注册状态。

完整版本演进记录见 **[CHANGELOG.md](CHANGELOG.md)**。

---

## 文档导航

| 文档 | 内容说明 |
|---|---|
| [skills/go-work/SKILL.md](skills/go-work/SKILL.md) | 约 12 KB 核心工作流规范 |
| [mcp/ai-bridge-mcp/README.md](mcp/ai-bridge-mcp/README.md) | MCP 桥接完整手册：5 引擎配置、工具参数、环境变量、安全边界与测试 |
| [skills/go-work/references/setup.md](skills/go-work/references/setup.md) | 首次引导、配置 Schema、Mode A 能力检查与运行故障兜底 |
| [skills/go-work/references/handoff-and-tables.md](skills/go-work/references/handoff-and-tables.md) | 4 项核心记录、条件式 Design Brief、不可篡改验收标准与 Step 5 收尾 |
| [skills/go-work/references/vcs-and-mode-b.md](skills/go-work/references/vcs-and-mode-b.md) | Git/SVN 隔离矩阵、Mode A 微返工速查与 Mode B `native_idle` 守卫 |
| [skills/go-work/references/host-local.md](skills/go-work/references/host-local.md) · [host-remote.md](skills/go-work/references/host-remote.md) | 本地 Host 落地、需求优先盲评与可选 Tier-R 远端/真机验收 |
| [skills/go-work/references/regress.md](skills/go-work/references/regress.md) · [retro.md](skills/go-work/references/retro.md) | `/go-work regress` 回归矩阵与 `/go-work retro` 工程复盘手册 |
| [CHANGELOG.md](CHANGELOG.md) | 版本变更日志 |

---

## 开源协议

[MIT](LICENSE)
