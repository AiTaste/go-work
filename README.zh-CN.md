# go-work

**小改快如直修，大改严防自审。**

把你的 AI 编程工具变成一支有纪律的并行工程团队——Git Worktree / 大型 SVN 隔离并行、Leader Patch Lease 极速微返工、跨模型旗舰独立复审、合入托管自动清理与跨会话无缝续干。

[English](README.md) · 简体中文 · [快速上手](#快速上手) · [🔥 满血配置](#满血配置受信任本地仓库推荐) · [v2.2.0 核心更新](#v220-核心更新)

[![Release](https://img.shields.io/badge/release-v2.2.0-blue)](CHANGELOG.md)
[![License: MIT](https://img.shields.io/badge/license-MIT-green)](LICENSE)
[![Platforms](https://img.shields.io/badge/platforms-macOS%20%7C%20Linux%20%7C%20Windows-lightgrey)](mcp/ai-bridge-mcp/README.md)
[![Python](https://img.shields.io/badge/MCP%20bridge-Python%203.9%2B%20%7C%20zero--deps-informational)](mcp/ai-bridge-mcp/README.md)
[![VCS](https://img.shields.io/badge/VCS-Git%20%26%20SVN-orange)](skills/go-work/references/vcs-svn.md)

`go-work` 是一套可移植的 **Agent Skill**，并附带零依赖 Python **MCP 桥接服务（`ai-bridge-mcp`）**，支持 **Claude Code、Codex、Antigravity、Cursor、Windsurf、OpenCode 和 GitHub Copilot**，原生覆盖 **macOS、Linux 与 Windows（免 WSL2）**。

---

## 三档用法一览：从 10 秒零安装到满血并行团队

| 配置档位 | 适用场景 | 解锁能力 |
|---|---|---|
| **零安装 Skill** · Mode B | 零依赖即装即用、**SVN 仓库**、纯 IDE 宿主（Cursor / Windsurf / Copilot）、重型原生工具链 | 原生 Git worktree 或 SVN CoW/稀疏检出/changelist 隔离、独立复审流程、滚动 DAG 规划、跨会话交接与不可篡改 `criteria.json` |
| **标准桥接** · Mode A | Git 跨模型协作（如 Claude Code / Antigravity + Codex）或单工具想要防篡改护栏 | OS 沙箱隔离 Worker、`allowed_paths` 越界与 `candidate_digest` 防篡改校验、**Leader Patch Lease**、初审/增量复审、零 Token `ai-bridge-wait`、`ai-bridge-watch` 实时终端看板 |
| **🔥 满血配置** · Mode A 推荐组合 | **受信任的本地 Git 仓库** —— 最高并发、最少打断 | 包含标准桥接全部能力，**额外解锁**全权限托管落地与需求优先盲测（`mcp-full`）、合入一步自动清理（`auto_cleanup_merged`）、仓外隔离工作树、16 路高并发槽位与 `AI_BRIDGE_REWORK_CAP=3` 防死循环保险丝 —— 直达 [满血配置](#满血配置受信任本地仓库推荐) |

---

## `v2.2.0` 核心更新

在 POSIX 和 Windows 上，AGY 与 OpenCode 的读、写及全权限调用都通过 `stdin` 接收提示词。AGY 必须使用 `--no-server` 和双向 `stream-json`。桥接服务直接为 Claude、AGY 和 OpenCode 提供审查差异，无需开放 Shell。必要证据不全或序列化输入超过 512 KiB 时，审查直接失败，CLI 不会启动。

| CLI | Worker | Primary 与 Delta 审查 | 里程碑终审 | Ask | 落地与盲验 |
|---|---|---|---|---|---|
| `codex` | 系统沙箱 | 原生只读审查 | 原生审查 | 只读 | 需授权 |
| `claude` | Shell 沙箱 | 桥接证据 | 桥接证据 | Read、Glob、Grep | 需授权 |
| `agy` | 沙箱及进度目录 | 桥接证据 | 桥接证据 | 仅在 Git 仓库内做限量静态搜索 | 需授权 |
| `opencode` | Tier 2，需显式启用，无沙箱 | 桥接证据，需启用 | 桥接证据，需启用 | 应用策略，需启用 | 需授权 |

对不受信任的仓库及外部 PR，仅使用已封闭配置的 `codex` 或 `claude` 只读模式。AGY 无法禁用工作区和用户 hooks。OpenCode 可能继承 agent 和 MCP 配置，`opencode_write` 不开放 `progress_dir`。落地与盲验仅限受信任仓库，须明确授权全权限运行。独立审查仍要求旗舰模型及 high/xhigh 推理强度。`deepseek` 不在本次四款 CLI 的全角色支持范围内。

**升级至 v2.2.0** — 对由 `claude`、`agy` 或 `opencode` 审查的待批候选，请在升级前完成审批并落地，或在升级后重新执行完整的 `primary` 审查。这三个引擎在绑定 `GO` 或 `dismissed_contrived` 审批、回溯至 Primary 的审查链时，都要求 `review_evidence_mode='materialized_v1'`。所有旧回执仍可读取，旧 `NO-GO` 仍阻止审批，Codex 绑定规则不变。切换前先停止派发、排空任务并结清待完成释放。**若从 `v2.1.4` 之前直接升级且已开启 `AI_BRIDGE_ALLOW_FULL_ACCESS=1`，`--mode both` 会新增暴露 `agy_land_full_access`，`--mode all` 还会额外暴露 `opencode_land_full_access` —— 重启前请重新核对 `--mode` 与 Host 引擎配置。**

> [!IMPORTANT]
> **从 v1.17.x（`state/v1.11`）升级？** 先停止派发，用旧版 `v1.11` 桥接排空所有在途任务、结清租约与待释放锁并处理完未合并候选，再切换到 `v2.2.0`。严禁在同一仓库并行运行 v1.11 和 v2。详见[完整升级流程](mcp/ai-bridge-mcp/README.md#register-as-an-mcp-server)与 [CHANGELOG](CHANGELOG.md)。

---

## 工作流程一览

```mermaid
flowchart LR
    U["你"] --> L["Leader 总控<br/>澄清目标 · 冻结契约 · 滚动 DAG"]
    L -->|"低风险直改<br/>（带守卫快车道）"| F["轻量直改<br/>空闲与锁检查 · 定向快测"]
    F --> C["简明人话总结<br/>+ 交接 / 签收"]
    L -->|"隔离 Worktree /<br/>Leader Patch Lease"| W["隔离 Worker 或封存补丁<br/>范围与摘要强校验"]
    W --> R["跨模型旗舰独立复审<br/>初审 (xhigh/high) · 增量 (high)"]
    R -->|"确认 P0/P1<br/>（受控微返工）"| W
    R -->|"机器绑定 GO"| H["Host 集成落地<br/>双速真实验证 · 托管自动清理"]
    H --> C
    C --> U
```

三条命令覆盖完整研发闭环：

- **`/go-work`** —— 规划、切片、审查并落地多轮任务（低风险改动自动提示走快车道，紧急单点中高风险缺陷支持 3 次调用的隔离热修复通道）。
- **`/go-work regress`** —— 按需运行仓库级场景回归矩阵（`auto:` / `live:` / `visual:` / `compat:` / `perf:`），默认不改业务代码。
- **`/go-work retro`** —— 基于真实回执做工程复盘，把高频踩坑沉淀为确定性脚本、检查项和精简的 `AGENTS.md` 规则。

**无人值守自动模式（仅当次会话生效）** —— 在命令后显式加上 `auto`（`/go-work auto`、`/go-work regress auto`、`/go-work retro auto`）即可持续自主推进（绝不持久化到配置或交接）。自动估算或遵循你指定的硬 `call_cap`，自主处理可逆决策，且**默认纯本地运行**——推送、部署和最终里程碑签收始终留给你亲自确认。

---

## 快速上手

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

手动升级时，请用已核实的发布版本整体替换 Skill 目录，避免旧文件残留或目录嵌套成 `go-work/go-work/`。核对下方 11 个文件及其链接，保留 `~/.config/go-work/`，并单独保存旧版桥接状态。

</details>

### 2. 在任意 Git 或 SVN 仓库中输入 `/go-work`

首次运行时，它用**最多 2 个大白话问题**（SVN 仓库额外确认隔离策略）把默认偏好保存到 `~/.config/go-work/config.json`（也可用被忽略的 `local/go-work.json` 按项目覆盖）。

### 3. 安装 `ai-bridge-mcp`（标准桥接 · 跨模型协作与实时看板）

`npx skills add` 仅安装 Skill。安装 `ai-bridge-mcp` 后即可解锁沙箱 Git worktree、Leader Patch Lease、跨模型独立复审与 `ai-bridge-watch` 实时看板。

- **环境要求**：macOS、Linux（POSIX）或原生 Windows（免 WSL2）；Python >= 3.9（零第三方依赖）；已登录目标引擎 CLI；推荐 Git >= 2.30（核心 worktree 支持 >= 2.20；Windows 使用 Git for Windows 与 `py -3`）。
- **不是用 Antigravity（`agy`）？** 把下方脚本里的 `agy mcp add ...` 一行替换为紧随其后折叠块里的对应宿主命令（否则 `set -e` 会在创建 `watch`/`wait` 链接前中断）。想一步到位直接上满血？装完这里再按下方[满血配置](#满血配置受信任本地仓库推荐)注册，或直接替换其中的注册命令。

请通过独立可信来源核实 `v2.2.0` 的 40 位提交 SHA，在 Bash/zsh 中将其导出为 `GO_WORK_SHA`，或在 PowerShell 中设置 `$env:GO_WORK_SHA`。脚本会在检出前核对标签指向的提交。

**全新安装 · macOS / Linux（Bash / zsh）** —— 将 `~/.local/bin` 加入 `PATH`，安装完成后重启 AI 会话。

```bash
( set -euo pipefail
  EXPECTED_SHA="${GO_WORK_SHA:?Set GO_WORK_SHA to the verified v2.2.0 release commit SHA}"
  test "${#EXPECTED_SHA}" -eq 40
  test -z "${EXPECTED_SHA//[0123456789abcdef]/}"
  git clone --no-checkout --branch v2.2.0 --depth 1 https://github.com/AiTaste/go-work.git "$HOME/.local/share/go-work"
  test "$(git -C "$HOME/.local/share/go-work" rev-parse 'v2.2.0^{commit}')" = "$EXPECTED_SHA"
  git -C "$HOME/.local/share/go-work" checkout --detach "$EXPECTED_SHA"
  agy mcp add ai-codex -- python3 "$HOME/.local/share/go-work/mcp/ai-bridge-mcp/server.py" --mode codex
  mkdir -p "$HOME/.local/bin"
  chmod +x "$HOME/.local/share/go-work/mcp/ai-bridge-mcp/watch.py" "$HOME/.local/share/go-work/mcp/ai-bridge-mcp/wait.py"
  ln -sf "$HOME/.local/share/go-work/mcp/ai-bridge-mcp/watch.py" "$HOME/.local/bin/ai-bridge-watch"
  ln -sf "$HOME/.local/share/go-work/mcp/ai-bridge-mcp/wait.py" "$HOME/.local/bin/ai-bridge-wait"
)
```

<details>
<summary><strong>使用 Claude Code、Codex CLI 或 OpenCode 注册</strong>（替换上面的 <code>agy mcp add</code> 一行）</summary>

Claude Code（用户级注册，搭配 Codex）：

```bash
claude mcp add --scope user ai-codex -- python3 "$HOME/.local/share/go-work/mcp/ai-bridge-mcp/server.py" --mode codex
```

Codex CLI（搭配 Antigravity，或改成 `--mode codex` 用于单工具 Git 护栏）：

```bash
codex mcp add ai-agy -- python3 "$HOME/.local/share/go-work/mcp/ai-bridge-mcp/server.py" --mode agy
```

OpenCode（全局注册，搭配 Codex）：

```bash
opencode mcp add --global ai-codex -- python3 "$HOME/.local/share/go-work/mcp/ai-bridge-mcp/server.py" --mode codex
```

全部 5 大引擎配置与自定义 stdio 参数详见 [`mcp/ai-bridge-mcp/README.md`](mcp/ai-bridge-mcp/README.md#quick-setup)。

</details>

<details>
<summary><strong>全新安装 · Windows（PowerShell）</strong> —— 点击展开 SHA 校验安装与启动脚本</summary>

请将 `$env:GO_WORK_SHA` 设为已核实的 `v2.2.0` 提交 SHA。将 `"$env:LOCALAPPDATA\go-work\bin"` 加入用户 `PATH`，安装后重启一次 AI 会话。如使用 Claude Code、Codex CLI 或 OpenCode 而非 `agy`，仅替换最后一行开头的 `agy mcp add` 及 `--mode` 参数，保留 `py -3 "$env:LOCALAPPDATA\go-work\mcp\ai-bridge-mcp\server.py"`：

```powershell
& {
    $ErrorActionPreference = 'Stop'
    $expectedSha = [string]$env:GO_WORK_SHA
    if (-not $expectedSha) { throw 'Set GO_WORK_SHA to the verified v2.2.0 release commit SHA' }
    if ($expectedSha -cnotmatch '\A[0-9a-f]{40}\z') { throw 'Invalid pinned v2.2.0 release commit SHA' }
    if (-not $env:LOCALAPPDATA) { throw 'LOCALAPPDATA is required' }
    $repo = "$env:LOCALAPPDATA\go-work"
    git clone -c core.autocrlf=false --no-checkout --branch v2.2.0 --depth 1 https://github.com/AiTaste/go-work.git "$env:LOCALAPPDATA\go-work"
    if ($LASTEXITCODE -ne 0) { throw 'Clone failed' }
    $actualSha = git -C $repo rev-parse 'v2.2.0^{commit}'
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

**从 `v2.1.x` / `v2.0.x` 升级。** 先按[升级提示](#v220-核心更新)处理待批候选。停止派发，排空任务、结清待完成释放并停止服务，保留 `state/v2`。一并升级桥接服务、Skill 和配套工具后再重启；若从 `v2.1.4` 之前升级且开启了 `AI_BRIDGE_ALLOW_FULL_ACCESS=1`，重启前请复核 `--mode both`（新增暴露 `agy_land_full_access`）与 `--mode all`（额外暴露 `opencode_land_full_access`）及 Host 引擎选择。回退至 `v2.1.0`/`v2.1.1` 前须结清无 `[]` 全零 `GO` 绑定审批；从 `v2.2.0`/`v2.1.x` 降级回 `v2.0.2` 需切回升级前单独保留的兼容状态目录。

**从 `state/v1.11` 升级到 `state/v2` 不迁移旧状态。** 先停止派发，用仍在使用 `v1.11` 状态的旧版桥接服务排空任务和子进程，结清租约与待释放的锁和审批，处理完所有未合并候选。若有遗留，暂停升级并保留工作树。随后停止旧服务及辅助工具，单独保留旧状态。严禁在同一仓库并行运行 v1.11 和 v2。请按[完整升级流程](mcp/ai-bridge-mcp/README.md#register-as-an-mcp-server)操作。

**macOS / Linux (Bash / zsh)** — 请将 `GO_WORK_SHA` 设为已核实的 `v2.2.0` 提交 SHA。

```bash
( set -euo pipefail
  EXPECTED_SHA="${GO_WORK_SHA:?Set GO_WORK_SHA to the verified v2.2.0 release commit SHA}"
  test "${#EXPECTED_SHA}" -eq 40
  test -z "${EXPECTED_SHA//[0123456789abcdef]/}"
  dirty="$(git -C "$HOME/.local/share/go-work" status --short)"
  test -z "$dirty"
  git -C "$HOME/.local/share/go-work" fetch --tags --depth 1 origin tag v2.2.0
  test "$(git -C "$HOME/.local/share/go-work" rev-parse 'v2.2.0^{commit}')" = "$EXPECTED_SHA"
  git -C "$HOME/.local/share/go-work" checkout --detach "$EXPECTED_SHA"
  mkdir -p "$HOME/.local/bin"
  chmod +x "$HOME/.local/share/go-work/mcp/ai-bridge-mcp/watch.py" "$HOME/.local/share/go-work/mcp/ai-bridge-mcp/wait.py"
  ln -sf "$HOME/.local/share/go-work/mcp/ai-bridge-mcp/watch.py" "$HOME/.local/bin/ai-bridge-watch"
  ln -sf "$HOME/.local/share/go-work/mcp/ai-bridge-mcp/wait.py" "$HOME/.local/bin/ai-bridge-wait"
)
```

**Windows (PowerShell)** — 请将 `$env:GO_WORK_SHA` 设为已核实的 `v2.2.0` 提交 SHA。

```powershell
& {
    $ErrorActionPreference = 'Stop'
    $expectedSha = [string]$env:GO_WORK_SHA
    if (-not $expectedSha) { throw 'Set GO_WORK_SHA to the verified v2.2.0 release commit SHA' }
    if ($expectedSha -cnotmatch '\A[0-9a-f]{40}\z') { throw 'Invalid pinned v2.2.0 release commit SHA' }
    if (-not $env:LOCALAPPDATA) { throw 'LOCALAPPDATA is required' }
    $repo = "$env:LOCALAPPDATA\go-work"
    if (-not (Test-Path -LiteralPath "$repo\.git" -PathType Container)) { throw 'Missing go-work checkout' }
    $dirty = git -C $repo status --short
    if ($LASTEXITCODE -ne 0 -or $dirty) { throw 'A clean checkout is required' }
    git -C $repo fetch --tags --depth 1 origin tag v2.2.0
    if ($LASTEXITCODE -ne 0) { throw 'Fetch failed' }
    $actualSha = git -C $repo rev-parse 'v2.2.0^{commit}'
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

升级检出目录和 `watch`/`wait` 快捷脚本后，请同步将 Skill（含参考文档）更新到同一版本，重启桥接服务与 AI 会话，并通过 `tools/list` 核对实时接口。保留 `~/.config/go-work/`，并单独保存旧 `v1.11` 状态。

</details>

---

## 满血配置（受信任本地仓库推荐）

这是 `go-work` v2.2.0 在你自己的**受信任本地仓库**上最爽的打开方式——不再需要手工粘补丁、手工切窗口跑合入测试，也不用每轮写脚本清 worktree。开启满血后直接解锁：

- **全权限托管落地与需求优先盲测（`mcp-full`）**：`candidate_approve` + `<e>_land_full_access`（`codex` / `claude` / `agy` / `opencode`）自动合并审查通过的切片、跑真实 Host 集成测试与带变更检测的盲测，全程无需手动接管。
- **合入一步自动清理**：托管落地确认成功后在托管锁内自动清理已合并 worktree 与快照引用（`auto_cleanup_merged=true` + `landing_confirmed` 断点恢复）。
- **零干扰高并发**：仓外私有 `AI_BRIDGE_WORKTREE_ROOT` 让主仓始终干净，最多 16 个 Worker 与独立旗舰评审并行滚动推进。
- **防死循环硬熔断（`AI_BRIDGE_REWORK_CAP=3`）**：单切片允许 1–3 轮正常返工丝滑不打断，第 4 轮由桥接代码直接截停交回人工拍板，彻底告别失控补丁循环。

> [!WARNING]
> **仅限受信任的本地仓库使用。** `AI_BRIDGE_ALLOW_FULL_ACCESS=1` 会让 Host 落地与验证任务以你的当前用户权限无 OS 沙箱运行（日常 Worker 仍默认在 OS 沙箱内）。严禁对陌生仓库或外部 PR 开启全权限或联网写开关。`allowed_paths`、摘要强绑定的 `candidate_approve`、托管合入锁、强制独立复审与人工终签均保持 100% 生效。

### 第 1 步 · 合并进 `~/.config/go-work/config.json`

保留你自己现有的 `leader_model`，把下面几项核心字段合并进配置即可（大型多模块项目可按需额外加上 `"default_call_cap": 30`、`"worker_timeout_sec": 7200`）：

```json
{
  "mode": "mcp",
  "small_task_policy": "auto",
  "worker_model": "gpt-6.1-sol",
  "worker_reasoning": "high",
  "mcp_bridge": "ai-codex",
  "host_integrator": "mcp-full"
}
```

- `small_task_policy: "auto"` 开启受守卫的低风险快车道直改（与无人值守的 `/go-work auto` 相互独立）。
- `host_integrator: "mcp-full"` 支持 **Codex**、**Claude**、**AGY** 和 **OpenCode** 桥接引擎（AGY hooks 与 OpenCode 继承配置/MCP 未封口，仅限受信任本地仓库；纯 DeepSeek 环境保持 `"host_integrator": "auto"`）。

### 第 2 步 · 用 4 个核心环境变量注册满血 MCP 服务

标准配置使用 **4 个环境变量**（2 个核心设置和 2 个吞吐量及安全控制项）。

如果 nvm、pyenv 或 PostgreSQL 工具不在系统 PATH 中，运维人员可在桥接服务的启动环境中设置 `AI_BRIDGE_PATH`。它会**整体替换 PATH**，须列出所有必需且可信的工具目录的绝对路径，包括系统工具目录。严禁从仓库配置读取此值。

**macOS / Linux（`agy` + Codex 示例）** —— 如果此前已注册过同名 `ai-codex`，请先在原作用域删除或直接修改旧注册，改完重启一次 AI 会话生效：

```bash
mkdir -p "$HOME/.cache/gw-wt"
chmod 700 "$HOME/.cache/gw-wt"
agy mcp add \
  --env AI_BRIDGE_WORKTREE_ROOT="$HOME/.cache/gw-wt" \
  --env AI_BRIDGE_ALLOW_FULL_ACCESS=1 \
  --env AI_BRIDGE_MAX_CONCURRENT_JOBS=16 \
  --env AI_BRIDGE_REWORK_CAP=3 \
  ai-codex -- python3 "$HOME/.local/share/go-work/mcp/ai-bridge-mcp/server.py" --mode codex
```

| 环境变量 | 定位 | 作用说明 |
|---|---|---|
| `AI_BRIDGE_WORKTREE_ROOT` | **核心必配** | 仓外私有工作树目录（POSIX 设 `chmod 700`），避免并行 worktree 干扰主仓扫描与构建 |
| `AI_BRIDGE_ALLOW_FULL_ACCESS=1` | **核心必配** | 解锁 `candidate_approve` 与 `<e>_land_full_access`（Codex / Claude / AGY / OpenCode；需与 `"host_integrator": "mcp-full"` 双开关齐全） |
| `AI_BRIDGE_MAX_CONCURRENT_JOBS=16` | **推荐** | 将并发槽位从默认 `8` 翻倍到 `16`（上限 `32`，含 Worker / 评审 / Host） |
| `AI_BRIDGE_REWORK_CAP=3` | **推荐** | 按单切片独立计数的防无限返工硬熔断：第 3 次返工告警，第 4 次代码硬阻断（除非显式授权并填理由） |
| `AI_BRIDGE_CODEX_WRITE_NETWORK=1` | *按需可选* | 仅当沙箱内 Codex 单测需要本地回环端口时开启（注意会同时允许沙箱内出网，默认关闭） |

**使用其他宿主 CLI 或 Windows？**
- **Claude Code / Codex CLI / OpenCode**：把 `agy mcp add` 替换为 `claude mcp add --scope user`、`codex mcp add` 或 `opencode mcp add --global`（后端仍用 `ai-codex` + `--mode codex`；如需用 Claude 当后端，则注册 `ai-claude` + `--mode claude`，并在 `config.json` 同步将 `"mcp_bridge"` 改为 `"ai-claude"`、`"worker_model"` 改为 `"claude-opus-5-5"`）。
- **单服务混配不同引擎（如 Codex 写代码/审校 + AGY 或 OpenCode 做 Landing）**：Mode A 要求同一仓库的所有桥接工具必须来自**同一个**服务，不要把 Worker 和 Landing 拆成两个独立 MCP 服务混用。在同一个 `ai-codex` 注册上用逗号列出多个引擎即可（例如 `--mode codex,agy`），`config.json` 仍保持 `"mcp_bridge": "ai-codex"`，按需追加对应引擎的模型/强度环境变量（如 `AI_BRIDGE_AGY_MODEL`、`AI_BRIDGE_AGY_EFFORT`），并在用户级规则或当轮指令中明确指定优先调用的 Host 工具（如 `agy_land_full_access`；桥接与 Skill 不会自动切换 Host 引擎）。`agy` / `opencode` 仅用于受信任仓库，示例见[单服务混配 Host 示例](mcp/ai-bridge-mcp/README.md#mixed-engine-single-service-host)。
- **Windows（PowerShell）**：在 **`%LOCALAPPDATA%` 和 `%TEMP%` 之外**建一个当前用户私有的仓外目录（如 `D:\gw-wt`，私有 ACL、不含目录联接）以兼容 Codex Windows 沙箱，传入同样 4 个环境变量并改用 `py -3 "$env:LOCALAPPDATA\go-work\mcp\ai-bridge-mcp\server.py" --mode codex` —— 完整命令见 [Windows 全权限注册示例](mcp/ai-bridge-mcp/README.md#windows-powershell-install-upgrade-shims--registration)。

<details>
<summary><strong>可选：超大仓 / Monorepo 上限调优</strong>（真正撞到默认上限时再按需添加）</summary>

所有参数均带 `AI_BRIDGE_` 前缀，默认值与合法边界见[运行限额](mcp/ai-bridge-mcp/README.md#operator-limits)与[可选环境变量](mcp/ai-bridge-mcp/README.md#optional-environment-variables)：

| 超大仓遇到的问题 | 对应调大的环境变量 |
|---|---|
| 单次变更体积太大导致摘要扫描超限 | `AI_BRIDGE_MAX_DIGEST_BYTES`（如 `4294967296`） |
| 仓库跟踪文件数极大 | `AI_BRIDGE_MAX_RAW_MANIFEST_BYTES`、`AI_BRIDGE_MAX_RAW_MANIFEST_FILES` |
| 单测日志或审校正文超长 | `AI_BRIDGE_MAX_DIAG_BYTES`、`AI_BRIDGE_MAX_ANSWER_BYTES` |
| 跨模块大范围切片或大合批落地 | `AI_BRIDGE_MAX_ALLOWED_PATHS`（默认 `256`）、`AI_BRIDGE_MAX_LAND_CANDIDATES`（默认 `32`） |
| 耗时数小时的大型构建或全量审校 | `AI_BRIDGE_MAX_TIMEOUT_SEC`、`AI_BRIDGE_MAX_READ_TIMEOUT_SEC`、`AI_BRIDGE_MAX_ASK_TIMEOUT_SEC` |
| 多路并行时 CPU / 内存吃紧 | `AI_BRIDGE_RESOURCE_PROFILE=balanced`（或 `low-impact`，默认 `off`） |

</details>

### 第 3 步 · 重启自检并开跑

1. **重启 AI 会话**一次，确认 `initialize` 返回 `serverInfo.version == "2.2.0"`，且 `tools/list` 已暴露 `worktree_prepare_patch`、`worktree_seal_patch`、`candidate_approve`（含 `dismissed_contrived`）与所用后端对应的 `<e>_land_full_access`（`codex`/`claude`/`agy`/`opencode`）。
2. **输入 `/go-work auto <你的需求>`**（在受信任本地 Git 仓库的命名分支上，确保 `local/` 已被 git 忽略且零跟踪文件）。托管落地时 Skill 会自动带上 `auto_cleanup_merged=true`，无需额外环境变量。

---

## 支持的工具、引擎与平台

### Skill 宿主兼容
原生支持 **Claude Code、Codex、Antigravity（`agy`）、Cursor、Windsurf、OpenCode、GitHub Copilot**，覆盖 **Git 与大型 SVN 仓库**，兼容 **macOS、Linux 与原生 Windows**。

### `ai-bridge-mcp` 内置 5 大 CLI 引擎与默认旗舰模型

| 引擎（`--mode`） | CLI 命令 | 默认模型 | 隔离等级 |
|---|---|---|---|
| **Codex (`codex`)** | `codex` | `gpt-6.1-sol`（`high`） | Tier 1 —— OS 沙箱 + 封闭配置/规则（默认断网） |
| **Claude Code (`claude`)** | `claude` | `claude-opus-5-5`（`high`） | Tier 1 —— OS Shell 沙箱 + 禁用外部 Hooks/MCP 继承 |
| **Antigravity (`agy`)** | `agy` | `gemini-4-neon-high`（`high`） | Tier 1.5 —— OS 沙箱（仅限受信任仓库，工作区 Hooks 未封口） |
| **OpenCode (`opencode`)** | `opencode` | `anthropic/claude-opus-5-5`（`high`） | Tier 2 —— 默认 fail-closed；只读为应用层策略，写任务需显式开启**无 OS 内核文件系统沙箱**权限 |
| **DeepSeek Harness (`deepseek`)** | `dsh` | `deepseek-flash-max`（`high`） | Tier 2 —— 默认 fail-closed；隔离能力取决于操作者显式配置的已验证只读/写 Profile |

常规 Worker 推荐最低 `gpt-6.1-sol medium`（合格 medium 无警告），内置默认仍为 `gpt-6.1-sol high`。主控保留旗舰 high/xhigh 警告及风险确认；Primary / Delta / Milestone Final 独立评审严格旗舰 high/xhigh，不能降级；详见[强模型配置指南](skills/go-work/references/setup.md#strong-model-requirement--weak-model-warning)。

---

## 核心工程护栏

- **4 项核心记录 + 可选 Tier-R Hosts**：长期规则记在 `AGENTS.md`，活跃交接通过历史波次归档保持约 20 KB 存在被忽略的 `local/`，不可篡改验收绑定在 `local/<phase>-criteria.json`，全仓共用一份回归矩阵；仅远端/多机/真机项目启用 Tier-R Hosts。
- **收敛纪律与预算上限**。所有轮次共用累计 `call_cap`，不得自行加额或夹带 P2 返工。仅未尝试合入的非小型中高风险切片可续修，最多 2 次，共享非测试 100 行、总计 300 行的增量上限。当前 P1 集合 `C` 通常须为上轮 `P` 的子集。唯一例外要求相邻两轮均无 P0 和待举证项，且独立审查证实上轮至少两项 P1 已全部修复（`F=P`、`|P|>=2`），本次修复直接导致了唯一的新 P1（`|C|=1`）。下一轮若仍有阻塞项便无法满足减半要求，因此例外最多触发一次。变更膨胀、终审和盲验上限不变。Auto 隔离局部 `blocked` 切片并继续独立工作。回滚或外部操作失败时立即停止，不重试。
- **供应链与工作区安全**：纯 Python 标准库零三方依赖；Skill 绝不自行下载外部代码、装包或修改 MCP 配置；陌生仓库默认只读且仅限封闭 Tier 1 Codex/Claude 桥接或封闭原生只读代理（严禁使用 `agy`）；写 `local/` 前强制反泄漏校验；外部或特权动作须当轮人工明确授权。
- **诚实验证与人工终签**：本地单测/集成、契约校验与真实外部验证分列报告；关键 UI/用户流支持需求优先盲测；最终里程碑签收始终交给你决定。

---

## 文档导航

Skill 共 11 个文件，UTF-8 总计 127,556 字节（Git Mode A 常规热读集 71,057 字节）。测试强制校验 138,000 字节包体预算、单文件上限与 7 种读取集合上限。

| 文档 | 内容说明 |
|---|---|
| [skills/go-work/SKILL.md](skills/go-work/SKILL.md) | 条件路由入口与共享工作流（UTF-8 ≤15,000 字节） |
| [mcp/ai-bridge-mcp/README.md](mcp/ai-bridge-mcp/README.md) | MCP 桥接完整手册：5 引擎配置、工具 Schema、环境变量、`doctor.py`/`native.py` 工具、安全边界与测试 |
| [skills/go-work/references/setup.md](skills/go-work/references/setup.md) | 冷路径：首次引导、配置 Schema、强模型规则与故障兜底 |
| [skills/go-work/references/handoff-and-tables.md](skills/go-work/references/handoff-and-tables.md) | 4 项核心记录、波次归档、Design Brief、评审严重性分级、不可篡改验收标准与收尾 |
| [skills/go-work/references/mode-a-bridge.md](skills/go-work/references/mode-a-bridge.md) | Mode A：实时 v2 Schema、Patch Lease、工作树、独立评审绑定、审批与托管自动清理 |
| [skills/go-work/references/mode-b-native.md](skills/go-work/references/mode-b-native.md) | Mode B：通用原生 CLI 执行与 Git 隔离 |
| [skills/go-work/references/vcs-svn.md](skills/go-work/references/vcs-svn.md) | 仅 SVN：隔离、合入、验证与发布边界 |
| [skills/go-work/references/host-local.md](skills/go-work/references/host-local.md) · [host-remote.md](skills/go-work/references/host-remote.md) | 本地 Host 落地、Step 0 预检、双速验证、分片并行、需求优先盲测与 Tier-R 远端/真机验收 |
| [skills/go-work/references/host-windows.md](skills/go-work/references/host-windows.md) | 仅限 Windows 主机，涵盖 PowerShell、私有 ACL、NTFS 目录联接、缓存与诊断 |
| [skills/go-work/references/regress.md](skills/go-work/references/regress.md) · [retro.md](skills/go-work/references/retro.md) | `/go-work regress` 回归矩阵与 `/go-work retro` 工程复盘手册 |
| [CHANGELOG.md](CHANGELOG.md) | 版本变更日志 |

---

## 开源协议

[MIT](LICENSE)
