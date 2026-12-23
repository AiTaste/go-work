# go-work

**把你的 AI 编程工具变成一支有纪律的工程团队——Git Worktree / 大型 SVN 隔离并行、滚动 DAG 调度、跨模型旗舰审查与跨会话无缝交接。**

[English](README.md) · 简体中文

[![Release](https://img.shields.io/badge/release-v1.17.0-blue)](CHANGELOG.md)
[![License: MIT](https://img.shields.io/badge/license-MIT-green)](LICENSE)
[![Platforms](https://img.shields.io/badge/platforms-macOS%20%7C%20Linux%20%7C%20Windows-lightgrey)](mcp/ai-bridge-mcp/README.md)
[![Python](https://img.shields.io/badge/MCP%20bridge-Python%203.9%2B%20%7C%20zero--deps-informational)](mcp/ai-bridge-mcp/README.md)
[![VCS](https://img.shields.io/badge/VCS-Git%20%26%20SVN-orange)](skills/go-work/references/vcs-svn.md)

`go-work` 是一套可移植的 **Agent Skill**，并附带零依赖 Python **MCP 桥接服务（`ai-bridge-mcp`）**，支持 **Claude Code、Codex、Antigravity、Cursor、Windsurf、OpenCode 和 GitHub Copilot**，覆盖 **macOS、Linux 与原生 Windows（免 WSL2）**。

它专为多轮复杂需求、跨模块重构和高风险工程任务打造——解决单会话上下文爆炸、改乱主分支、模型“既当运动员又当裁判”的痛点；日常随手小改可走快车道或直接跳过。

---

## 为什么需要 `go-work`？

| 普通 AI 编程会话的常见痛点 | `go-work` 如何解决 |
|---|---|
| **长任务上下文爆炸、换会话失忆** —— 需求做两天上下文就满，新窗口忘了架构决策，也分不清哪些真测过、哪些没测。 | **精简跨会话交接 + 不可篡改的验收标准** —— 长期规范沉淀在 `AGENTS.md`，活跃交接文档通过历史波次归档保持在约 20 KB，里程碑验收在 `criteria.json` 中绑定新鲜证据并由人工签收。 |
| **同一模型自写自审、盲区放行** —— 写代码的模型自己查自己，极易漏掉并发竞态、安全漏洞或被偷偷削弱的测试。 | **总控规划审查 + 跨模型旗舰独立二审** —— 主力 AI 负责拆解与主审，隔离 Worker 负责编码；中高风险改动与返工强制独立旗舰审校（支持初审/增量双层旗舰搭配、弱模型预警与反吹毛求疵分级）。 |
| **整波干等、并行撞车、顺手改乱无关文件** —— 多任务把主分支搞脏，或所有任务卡在一条慢路径上干等。 | **隔离工作区 + 滚动 DAG 并发调度** —— Git 并行 worktree 支持就绪批次提前落地、无关独立 Worker 继续并行、解封任务立即补位（Git 桥接模式提供 `allowed_paths` 越界拦截与 `candidate_digest` 防篡改校验）；大型 SVN 仓库支持 CoW 克隆、稀疏检出或互斥目录 `svn changelist` 隔离。 |
| **Mock 跑绿 ≠ 真实可用** —— 沙箱单测全绿，合入后真实联调报错、配置未透传、真机或浏览器打不开。 | **分层真实验收** —— Worker 只跑切片快测，Host 负责合入后的分片并行真实集成、关键 UI/用户流的需求优先盲测、新旧版本互通校验，并在收尾分列本地测试、契约检查与真实外部验证证据。 |
| **小改嫌重、放手跑又怕失控** —— 固定重流程拖慢小修复，完全放权又容易烧爆预算或擅自推送。 | **按风险自动变速 + 受控自动模式** —— 低风险改动自动走带锁直改快车道，紧急单点中高风险修复首次干净通过仅需 3 次调用；`/go-work auto` 仅在当前会话生效，受单一硬预算上限、随时中途切入与严格人类审批门禁约束。 |
| **等后台 Agent 狂烧 Token、像黑盒** —— 反复轮询后台任务白烧额度，也不知道卡在哪一步。 | **零 Token 唤醒 + 实时终端看板** —— `ai-bridge-wait` 后台零模型调用唤醒，`ai-bridge-watch` 在 macOS、Linux 和原生 Windows 上提供 `top` 风格的交互式实时看板。 |

---

## 工作流程一览

```mermaid
flowchart LR
    U["你"] --> L["Leader 总控<br/>澄清目标 · 风险分流 · 冻结契约"]
    L -->|"低风险直改<br/>（带守卫快车道）"| F["轻量直改<br/>空闲与锁检查 · 定向验证"]
    F --> C["简明人话总结<br/>+ 交接 / 签收"]
    L -->|"隔离切片 / 滚动 DAG"| W["隔离 Worker<br/>Git Worktree / SVN"]
    W --> R["Leader 主审 +<br/>跨模型旗舰独立二审"]
    R -->|"确认 P0/P1<br/>（增量微返工）"| W
    R -->|"通过 GO"| H["Host 集成落地<br/>就绪早落地 · 分片真实验收"]
    H --> C
    C --> U
```

三条命令覆盖完整研发闭环：

- **`/go-work`** —— 规划、切片、审查并落地多轮任务（遇到低风险改动自动提示走快车道，遇到紧急单点中高风险缺陷支持 3 次调用的隔离热修复通道）。
- **`/go-work regress`** —— 按需运行仓库级场景回归矩阵（`auto:` / `live:` / `visual:` / `compat:` / `perf:`），默认不改业务代码。
- **`/go-work retro`** —— 基于真实回执做工程复盘，把高频踩坑沉淀为确定性脚本、检查项和精简的 `AGENTS.md` 规则。

**自动模式（仅当前会话生效）** —— 需要无人值守跑完全程时在命令后显式加上 `auto`（绝不会写入配置文件或带入下一次交接）：

- **`/go-work auto`** —— 自动按复杂度估算累计调用上限（并内置验证修复预留额度），或遵循你本轮指定的上限；自动决策可逆事项，触顶即干净收尾交接。中途输入可无缝切入，保留已耗预算、上限与在途 worktree。
- **`/go-work regress auto`** / **`/go-work retro auto`** —— 运行安全的本地回归套件并报告跳过项，或按实际证据应用并验证安全的仓库内工程改进。常规收尾不会自动触发复盘。

自动模式**默认纯本地运行**：仓库信任门禁、OS 沙箱、独立复审和手动合入设置均保持有效。推送、部署和最终里程碑签收始终留给你亲自处理（自动模式仅在当轮明确授权时允许只读探测）。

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

手动升级时，从同一已核实固定发布版本干净替换整个 Skill 目录；不要覆盖合并，避免残留 `vcs-and-mode-b.md` 或嵌套 `go-work/go-work/`。核对下方 12 文件清单与链接，保留 `~/.config/go-work/` 和桥接状态。

</details>

### 2. 在任意 Git 或 SVN 仓库中输入 `/go-work`

首次运行时，它会用**最多 2 个大白话问题**（SVN 仓库会额外确认隔离策略）把默认偏好保存到 `~/.config/go-work/config.json`（也可用被忽略的 `local/go-work.json` 按项目覆盖）。

### 3. （可选）开启跨模型协作、沙箱 Git Worktree 与实时看板（`ai-bridge-mcp`）

`npx skills add` 仅安装 Skill。安装 `ai-bridge-mcp` 后，你可以把主力 AI 与外部 CLI Worker 配对（例如 Claude Code + Codex、Antigravity + Codex），或让单工具 Git 用户也拥有防篡改校验、越界拦截和实时终端看板。

- **环境要求**：macOS、Linux（POSIX）或原生 Windows（免 WSL2）；Python >= 3.9（零第三方依赖）；已登录目标引擎 CLI；推荐 Git >= 2.30（核心 worktree 支持 >= 2.20；Windows 使用 Git for Windows 与 `py -3`）。
- **如果你用 Claude Code、Codex CLI 或 OpenCode（而非 Antigravity `agy`）**：请把下方脚本里的 `agy mcp add ...` 那一行替换为紧随其后折叠块里对应的注册命令（否则 `set -e` 会在创建 `watch`/`wait` 链接前中断）。**已有旧版需要升级？** 先排空在途任务，再使用下方升级脚本。

安装或升级前，请从独立可信来源核实 `v1.17.0` 发布提交的 SHA。在 Bash 或 zsh 中将其导出为 `GO_WORK_SHA`，在 PowerShell 中设置 `$env:GO_WORK_SHA`。脚本会在检出前核对标签指向的提交与这 40 位小写十六进制值是否一致。

**全新安装 · macOS / Linux（Bash / zsh）** —— 将 `~/.local/bin` 加入 `PATH`，安装完成后重启 AI 会话。

```bash
( set -euo pipefail
  EXPECTED_SHA="${GO_WORK_SHA:?Set GO_WORK_SHA to the verified v1.17.0 release commit SHA}"
  test "${#EXPECTED_SHA}" -eq 40
  test -z "${EXPECTED_SHA//[0123456789abcdef]/}"
  git clone --no-checkout --branch v1.17.0 --depth 1 https://github.com/AiTaste/go-work.git "$HOME/.local/share/go-work"
  test "$(git -C "$HOME/.local/share/go-work" rev-parse 'v1.17.0^{commit}')" = "$EXPECTED_SHA"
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

全部 5 大引擎配置、自定义 stdio 参数、可选 Codex 写任务回环联网开关 `AI_BRIDGE_CODEX_WRITE_NETWORK=1`（注意同时会允许沙箱内出网流量）及可选全权限宿主落地，详见 [`mcp/ai-bridge-mcp/README.md`](mcp/ai-bridge-mcp/README.md#quick-setup)。

</details>

<details>
<summary><strong>全新安装 · Windows（PowerShell）</strong> —— 点击展开 SHA 校验安装与启动脚本</summary>

将 `"$env:LOCALAPPDATA\go-work\bin"` 加入用户 `PATH`，安装后重启一次 AI 会话。如使用 Claude Code、Codex CLI 或 OpenCode 而非 `agy`，仅替换最后一行开头的 `agy mcp add` 及 `--mode` 参数，保留 `py -3 "$env:LOCALAPPDATA\go-work\mcp\ai-bridge-mcp\server.py"`：

```powershell
& {
    $ErrorActionPreference = 'Stop'
    $expectedSha = [string]$env:GO_WORK_SHA
    if ($expectedSha -cnotmatch '\A[0-9a-f]{40}\z') { throw 'Set GO_WORK_SHA to the verified v1.17.0 release commit SHA' }
    if (-not $env:LOCALAPPDATA) { throw 'LOCALAPPDATA is required' }
    $repo = "$env:LOCALAPPDATA\go-work"
    git clone -c core.autocrlf=false --no-checkout --branch v1.17.0 --depth 1 https://github.com/AiTaste/go-work.git "$env:LOCALAPPDATA\go-work"
    if ($LASTEXITCODE -ne 0) { throw 'Clone failed' }
    $actualSha = git -C $repo rev-parse 'v1.17.0^{commit}'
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

**升级或降级前**，停止派发，用当前版本排空所有在途任务和子进程，包括仍在等待桥接服务释放托管锁的 Host 任务。确认所有任务均已结束、锁已释放，处理待合并的候选改动，再停止旧服务和辅助工具。保留状态和工作树。从 **v1.11.0–v1.16.0 升级到 v1.17.0** 时沿用 `v1.11` 状态目录。从 `v1.11.0` 之前的版本升级时，请设置全新的私有 `AI_BRIDGE_STATE_DIR` 并按[完整升级流程](mcp/ai-bridge-mcp/README.md#register-as-an-mcp-server)操作。请将 `GO_WORK_SHA` 或 `$env:GO_WORK_SHA` 设为独立核实的 `v1.17.0` 发布提交 SHA。

**macOS / Linux (Bash / zsh)**

```bash
( set -euo pipefail
  EXPECTED_SHA="${GO_WORK_SHA:?Set GO_WORK_SHA to the verified v1.17.0 release commit SHA}"
  test "${#EXPECTED_SHA}" -eq 40
  test -z "${EXPECTED_SHA//[0123456789abcdef]/}"
  dirty="$(git -C "$HOME/.local/share/go-work" status --short)"
  test -z "$dirty"
  git -C "$HOME/.local/share/go-work" fetch --tags --depth 1 origin tag v1.17.0
  test "$(git -C "$HOME/.local/share/go-work" rev-parse 'v1.17.0^{commit}')" = "$EXPECTED_SHA"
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
    if ($expectedSha -cnotmatch '\A[0-9a-f]{40}\z') { throw 'Set GO_WORK_SHA to the verified v1.17.0 release commit SHA' }
    if (-not $env:LOCALAPPDATA) { throw 'LOCALAPPDATA is required' }
    $repo = "$env:LOCALAPPDATA\go-work"
    if (-not (Test-Path -LiteralPath "$repo\.git" -PathType Container)) { throw 'Missing go-work checkout' }
    $dirty = git -C $repo status --short
    if ($LASTEXITCODE -ne 0 -or $dirty) { throw 'A clean checkout is required' }
    git -C $repo fetch --tags --depth 1 origin tag v1.17.0
    if ($LASTEXITCODE -ne 0) { throw 'Fetch failed' }
    $actualSha = git -C $repo rev-parse 'v1.17.0^{commit}'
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

升级检出目录和 `watch`/`wait` 快捷脚本后，请同步将 Skill（含参考文档）更新到同一版本，重启桥接服务与 AI 会话，并通过 `tools/list` 核对实时接口。 手动升级时，从同一已核实固定发布版本干净替换整个 Skill 目录；不要覆盖合并，避免残留 `vcs-and-mode-b.md` 或嵌套 `go-work/go-work/`。核对下方 12 文件清单与链接，保留 `~/.config/go-work/` 和桥接状态。

</details>

<details>
<summary><strong>满血 / 高吞吐推荐配置</strong>（仅限受信任的本地仓库，按需开启）</summary>

在**受信任的本地仓库**中追求最高并行吞吐与最少打断时，建议同时开启：仓外独立 worktree 目录（避免仓内兄弟目录扫描冲突，在满足 A-01 隔离与合入锁检查前提下更顺畅地滚动并发落地）、拉高并发与大仓/日志上限，以及全权限宿主自动合入。开启 `AI_BRIDGE_ALLOW_FULL_ACCESS=1`、`AI_BRIDGE_CODEX_WRITE_NETWORK=1` 或 OpenCode 无沙箱写会放宽 OS 沙箱/断网隔离，请勿用于陌生仓库；`candidate_digest`、`allowed_paths`、`landing-*.lock`、独立旗舰审校与人工终签仍保持生效。

**1. `~/.config/go-work/config.json`**（纯 OpenCode/换壳环境且未配 Codex/Claude 时，`"host_integrator"` 保持 `"auto"`）：

```json
{
  "mode": "auto",
  "small_task_policy": "auto",
  "leader_model": "gemini-4-neon-high",
  "worker_model": "gpt-6.1-sol",
  "worker_reasoning": "high",
  "worker_timeout_sec": 7200,
  "default_call_cap": 30,
  "mcp_bridge": "ai-codex",
  "svn_isolation": "auto",
  "host_integrator": "mcp-full"
}
```

**2. MCP 桥接注册示例（macOS / Linux · `agy` + Codex）** —— 如用其他宿主 CLI（`claude`/`codex`/`opencode`），替换 `agy mcp add` 前缀即可；改完重启一次 AI 会话生效：

```bash
mkdir -p "$HOME/.cache/gw-wt"
chmod 700 "$HOME/.cache/gw-wt"
agy mcp add \
  --env AI_BRIDGE_WORKTREE_ROOT="$HOME/.cache/gw-wt" \
  --env AI_BRIDGE_ALLOW_FULL_ACCESS=1 \
  --env AI_BRIDGE_CODEX_WRITE_NETWORK=1 \
  --env AI_BRIDGE_RESOURCE_PROFILE=off \
  --env AI_BRIDGE_MAX_CONCURRENT_JOBS=16 \
  --env AI_BRIDGE_MAX_RPC_INFLIGHT=32 \
  --env AI_BRIDGE_MAX_DIAG_BYTES=67108864 \
  --env AI_BRIDGE_MAX_ANSWER_BYTES=67108864 \
  --env AI_BRIDGE_MAX_DIGEST_BYTES=4294967296 \
  --env AI_BRIDGE_MAX_RAW_MANIFEST_BYTES=8589934592 \
  --env AI_BRIDGE_MAX_RAW_MANIFEST_FILES=1000000 \
  --env AI_BRIDGE_MAX_ALLOWED_PATHS=1024 \
  --env AI_BRIDGE_MAX_LAND_CANDIDATES=128 \
  --env AI_BRIDGE_MAX_TIMEOUT_SEC=28800 \
  --env AI_BRIDGE_MAX_READ_TIMEOUT_SEC=7200 \
  --env AI_BRIDGE_MAX_ASK_TIMEOUT_SEC=3600 \
  ai-codex -- python3 "$HOME/.local/share/go-work/mcp/ai-bridge-mcp/server.py" --mode codex
```

- **Windows**：将 `AI_BRIDGE_WORKTREE_ROOT` 设到 `%LOCALAPPDATA%` 和 `%TEMP%` 之外的仓外目录（如 `D:\gw-wt`）以兼容 Codex Windows 沙箱，启动命令改用 `py -3 "$env:LOCALAPPDATA\go-work\mcp\ai-bridge-mcp\server.py"`。
- **OpenCode / 自定义包装脚本**：改用 `ai-opencode` 与 `--mode opencode` 注册，在 `config.json` 中设 `mcp_bridge: "ai-opencode"`、`host_integrator: "auto"` 与 `provider/model` 格式的 `worker_model`，并将 Codex 权限项替换为 `AI_BRIDGE_ALLOW_OPENCODE_APP_POLICY=1` 和 `AI_BRIDGE_ALLOW_UNSANDBOXED_WRITE=1`（按需配 `AI_BRIDGE_OPENCODE_BIN` / `AI_BRIDGE_OPENCODE_MODEL`；`mcp-full` 仅支持 Codex 和 Claude）。
- **无人值守启动**：每次需要自动跑完全程时输入 `/go-work auto`（仅当次会话生效，不写入配置）。全部参数上下界与风险说明见[可选环境变量](mcp/ai-bridge-mcp/README.md#optional-environment-variables)与[全权限宿主落地说明](mcp/ai-bridge-mcp/README.md#optional-full-access-host-landing-dangerous-off-by-default)。

</details>

---

## 两种模式，一套工作流

文档按三条路径物理隔离：Git Mode A、Git Mode B、SVN（仅原生执行 §1 + SVN 协议）。旧桥接附录仅在版本较旧、未知或迁移时加载；已配置正常运行不读取 setup。

`mode` 为 `"auto"` 时自动按环境适配（也支持固定为 `"mcp"` 或 `"native"`）：

| | 原生模式（Mode B） | MCP 桥接模式（Mode A · `ai-bridge-mcp`） |
|---|---|---|
| **安装成本** | 零安装 —— 只需 Skill | 本地零依赖 Python stdio MCP 服务 |
| **适用场景** | 零安装即用、**SVN 仓库**、没有无头 CLI 的 IDE（Cursor、Windsurf、Copilot）、重型原生工具链（Xcode、.NET/WPF） | **跨模型协作**（如 Claude Code / Antigravity + Codex），或**单工具 Git 用户**想要桥接级防篡改、越界检测与实时看板 |
| **接口与隔离** | 原生 Git worktree + `.owner.json` 归属记录；大型 SVN 支持 ZFS/Btrfs/APFS/XFS 写时复制克隆、单副本互斥目录 + `svn changelist` 或稀疏检出 | **每引擎 4 个异步常规工具**（`*_read` 支持非 Git `ask` 提问与 Git `review` 审查、`*_write`、`*_status`、`*_cancel`）+ 3 个共享工具（`workspace_status`、`candidate_inspect`、`worktree_cleanup`）+ 可选全权限落地/验证；Tier 1/1.5 OS 沙箱（Tier 2 默认 fail-closed）、`allowed_paths` 与 `candidate_digest` 校验、进程组 / Windows Job Object 回收及已验证忽略 NTFS 目录联接处理 |
| **调度与体验** | 原生子代理 / 顺序复审、公开 Git `native_idle` 检查、共享合入锁、可选 `native.py` 预检与加锁工具 | 就绪批次提前落地同时无关隔离 Worker 继续并行（保留合入锁与单仓 Host 互斥）、增量微返工（`resume_worktree` + `since_snapshot`）、零 Token `ai-bridge-wait`、交互式 `ai-bridge-watch` 与可选 `doctor.py` 离线诊断 |

> 快速安装会自动创建 `ai-bridge-watch` 和 `ai-bridge-wait` 命令；`doctor.py`（离线状态诊断）与 `native.py`（Mode B Git 预检与锁包装器）是可选的本地 Python 入口，用法见[本地辅助工具说明](mcp/ai-bridge-mcp/README.md#optional-local-utilities)。完整的 Mode A 工具 Schema、各版本能力边界与 `tools/list` 核对清单见 [`mcp/ai-bridge-mcp/README.md`](mcp/ai-bridge-mcp/README.md#exposed-tools-per-enabled-engine-e)。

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

常规 Worker 推荐最低 `gpt-6.1-sol medium`（合格 medium 无警告），内置默认仍为 `gpt-6.1-sol high`。主控保留旗舰 high/xhigh 警告及风险确认；Primary/Delta/Milestone Final 独立评审严格旗舰 high/xhigh，不能降级；无合格评审则保留候选并交接。

> **强模型要求**：主控（Leader）与独立评审应使用 `high` / `xhigh` 推理强度的旗舰模型；弱模型与低强度预警细则见[强模型配置指南](skills/go-work/references/setup.md#strong-model-requirement--weak-model-warning)。

---

## 核心工程护栏

- **4 项核心记录 + 可选 Tier-R Hosts**：按任务复杂度记录，避免多余文档。长期规则记在 `AGENTS.md`，派单与摘要记在被忽略的 `local/` 交接文档（已结算波次自动归档以维持约 20 KB），里程碑验收绑定在 `local/<phase>-criteria.json`，全仓共用一份回归矩阵（`docs/REGRESSION-MATRIX.md` 或 `local/regression-matrix.md`）；仅远端/多机/真机项目启用 Tier-R Hosts。
- **按风险自动切档与热修复通道**：综合行为影响、可逆性、契约/安全边界与测试覆盖分流。低风险直改须通过空闲与加锁校验；紧急单点中高风险修复可走首次干净通过仅 3 次调用的隔离热修复通道，绝不跳过独立旗舰评审与审批门禁。
- **收敛纪律与预算硬上限**：每轮任务受单一累计硬上限 `call_cap` 约束，绝不自行加额；确认的 P0/P1 缺陷打包增量返工（绝不返工 P2 吹毛求疵）；任何外部操作失败或回滚均立即停止、零重试。
- **供应链与工作区安全**：纯 Python 标准库零三方依赖；Skill 绝不替你下载外部代码、装包或修改 MCP 配置；陌生仓库默认只读，写 `local/` 前强制反泄漏校验，Tier 2 引擎默认 fail-closed，外部或特权动作须经人工明确授权（`mcp-full` 每次调用均须当轮授权）。
- **诚实验证与简明收尾**：本地单测/集成、契约校验与真实外部协议验证分列报告；关键 UI/用户流支持需求优先盲测；用你的语言给出直奔主题的总结，最终里程碑签收始终交给你决定。

---

## `v1.17.0` 核心更新

- **S6：文档物理隔离。** 12 文件按共享 / Mode A / Mode B / SVN / Legacy 拆分、去重瘦身；条件加载、恢复与模型门禁均保持。

- **桥接服务托管合入锁**。在具名分支上，`/go-work` 为 `mcp-full` 合入和验证设置 `require_managed_lock=true`。桥接服务在关联工作树之间统一执行互斥检查，可通过零写入的 `workspace_status` 查看锁归属。清理前须确认锁已释放。
- **Host 执行环境与回执**。在 POSIX 系统上，桥接服务尽可能根据系统 UID 设置 `USER` 和 `LOGNAME`。单行前言兼容提示词回显过滤，并提醒 Host 将自定义字段写在回执块之外。
- **返工收敛判断**。桥接服务检查最近最多五段变更，标出反复修改的文件。Leader 结合失败指纹判断修复是否有效，若问题反复出现且没有实质进展，则重写设计简报。
- **评审与验证**。评审者在全仓搜索相关契约测试。盲验第一阶段不提供历史失败记录。验证后即使只做微小修复，也须重新验证受影响的行为。
- **计划与交接**。第 2 步分析依赖图，找出可并行的工作。累计调用上限 `call_cap` 可设为 1–150 次，测试工具和环境问题引发的重试也计入预算。合入并清理后，若交接文档超过 25 KB，则检查并归档符合条件的历史记录。

桥接四工具接口与 `v1.11` 状态目录保持不变（`serverInfo.version: 1.17.0`）。详细接口规范见 [Mode A 工具与 Schema 核对清单](mcp/ai-bridge-mcp/README.md#exposed-tools-per-enabled-engine-e)，完整版本记录见 **[CHANGELOG.md](CHANGELOG.md)**。

---

## 文档导航

严格 12 文件包，UTF-8 总计 ≤158,000 字节；单文件和 7 种读取集合均有硬预算。

| 文档 | 内容说明 |
|---|---|
| [skills/go-work/SKILL.md](skills/go-work/SKILL.md) | 条件路由入口与共享工作流（UTF-8 ≤15,000 字节） |
| [mcp/ai-bridge-mcp/README.md](mcp/ai-bridge-mcp/README.md) | MCP 桥接完整手册：5 引擎配置、工具 Schema、环境变量、本地辅助工具、安全边界与测试 |
| [skills/go-work/references/setup.md](skills/go-work/references/setup.md) | 冷路径：首次引导、配置 Schema、强模型规则与模式中立故障兜底 |
| [skills/go-work/references/handoff-and-tables.md](skills/go-work/references/handoff-and-tables.md) | 4 项核心记录、波次归档、条件式 Design Brief、评审严重性分级、不可篡改验收标准与收尾 |
| [skills/go-work/references/mode-a-bridge.md](skills/go-work/references/mode-a-bridge.md) | Mode A：实时 Schema、工作树、独立评审、审批与托管 Host 契约 |
| [skills/go-work/references/legacy-bridge.md](skills/go-work/references/legacy-bridge.md) | 仅旧版/未知版本 Mode A 与升级降级迁移 |
| [skills/go-work/references/mode-b-native.md](skills/go-work/references/mode-b-native.md) | Mode B：通用原生 CLI 执行与 Git 隔离 |
| [skills/go-work/references/vcs-svn.md](skills/go-work/references/vcs-svn.md) | 仅 SVN：隔离、合入、验证与发布边界 |
| [skills/go-work/references/host-local.md](skills/go-work/references/host-local.md) · [host-remote.md](skills/go-work/references/host-remote.md) | 本地 Host 落地、Step 0 预检、分片并行验证、需求优先盲评与可选 Tier-R 远端/真机验收 |
| [skills/go-work/references/host-windows.md](skills/go-work/references/host-windows.md) | 仅限 Windows 主机，涵盖 PowerShell、NTFS 目录联接、缓存与诊断 |
| [skills/go-work/references/regress.md](skills/go-work/references/regress.md) · [retro.md](skills/go-work/references/retro.md) | `/go-work regress` 回归矩阵与 `/go-work retro` 工程复盘手册 |
| [CHANGELOG.md](CHANGELOG.md) | 版本变更日志 |

---

## 开源协议

[MIT](LICENSE)
