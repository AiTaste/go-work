# go-work

> **Leader–Worker AI Engineering Workflow + `ai-bridge-mcp`**
> Multi-round, high-trust software engineering with 5-table cross-session handoff, built-in vertical slicing, parallel isolated execution (**Git & SVN**), Leader primary + risk-triggered second review, and perpetual 3-block closeout.

[English](#quick-start) · [中文说明](#中文简介)

---

## What's Inside

1. **[`skills/go-work/`](skills/go-work/SKILL.md)** — Portable Agent Skill compatible with **Antigravity, Codex, Claude Code, Cursor, Windsurf, and GitHub Copilot**:
   - **Auto-adapts to your environment**: Mode A (read-only Leader + external MCP worker bridge) or Mode B (standalone native multi-agent / worktree mode).
   - **Ask-once local config (`~/.config/go-work/config.json`)**: saves your preferred Leader/Worker models, timeout, default call cap, MCP bridge, and SVN strategy once—never asks again on future rounds (with optional per-project `local/go-work.json` override).
   - **5-Table Handoff + Immutable Milestone Criteria**: 3 VCS-tracked tables (`AGENTS.md`, `docs/CURRENT-STATUS.md`, `docs/TODO.md`) + 2 VCS-ignored local tables (`local/master-handoff-YYYYMMDD.md`, phase-rotatable `local/<phase>.md` + `local/<phase>-criteria.json`).
   - **Git & Large SVN Ready**: `git worktree` for Git; **ZFS `zfs snapshot` + `zfs clone`**, Btrfs subvolume snapshots, APFS/XFS `--reflink=always`, single-WC + `svn changelist`, or sparse checkout for large SVN monorepos.
   - **Strict Engineering Governance**: built-in task decomposition, mandatory per-round call cap prompt (cap, never a quota to burn), full-surface review (committed + staged + unstaged + untracked), Leader primary + risk-triggered ~40% second review (P0/P1 gate, max 1 rework loop), milestone sign-off authority kept with the human, periodic `/go-work retro` reminder, and perpetual 3-block closeout.

2. **[`mcp/ai-bridge-mcp/`](mcp/ai-bridge-mcp/README.md)** — Zero-dependency Python 3.9+ stdio MCP bridge supporting **5 mainstream coding agent CLIs** (**Codex**, **Antigravity (`agy`)**, **Claude Code (`claude`)**, **OpenCode (`opencode`)**, and **DeepSeek Harness (`dsh`)**) with default top-tier model presets (`gpt-6.1-sol` `high`, `gemini-4-neon-high`, `claude-opus-5-5` `high`, `deepseek-flash-max`), detached async Git worktree workers, cross-model `*_review`, process-group cleanup, ownership manifests, and a live terminal dashboard (`watch.py`).

---

## v1.5.1 Highlights

- v1.5.1 aligns shared lock slugs, incremental rework scope, snapshot-aware merged cleanup, wrapper boundaries, and a strictly read-only dashboard.
- **Auto-Gear**: two entry choices for small tasks and a low-risk Leader direct-edit lane requiring zero running/unsettled Workers, reviews, or Host jobs and zero unmerged/pending candidates; parallel work retains full isolation and high-risk work receives independent second review.

- Zero-token `ai-bridge-wait` wakes the background shell without model polling; reconcile once with `*_task_status` afterward. `ai-bridge-watch` defaults to brief 20 jobs, `-d/--detail` to 6 jobs; live `top`-style keys: `b`/`d`/`Tab`/`Space`/`a`/`n<digits><Enter>`/`q`.
- Micro-rework reuses an owned idle candidate with `resume_worktree` + `expected_digest`, then reviews the delta with `since_snapshot`. `*_review_start` provides detached read-only reviews without creating a worktree or lowering effort to fit a sync RPC.
- Structured stage heartbeat and graceful cancel expose progress and give cooperative cleanup a drain window. Opt-in `mcp-full` supports verify-only runs with zero candidates/approvals and automatic HEAD/tracked-tree mutation detection.
- `max_landing_cycles` defaults to `"auto"`: initialize `max(1, call_cap // 3)` from the confirmed startup budget (explicit config integer `1..33` overrides; AFK uses its stated cap or `default_call_cap`).

## Quick Start

### Prerequisites
- **Skill (`skills/go-work/`)**: Any modern coding agent (Antigravity, Codex, Claude Code, Cursor, OpenCode, Copilot) on Git or SVN.
- **Optional MCP bridge (`mcp/ai-bridge-mcp/`)**: macOS or Linux (POSIX), Python >= 3.9, Git >= 2.30, plus authenticated CLI(s) for the engine(s) you enable.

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

`npx skills add` installs only the `skills/go-work/` orchestration skill (sufficient for single-tool native mode; by design, the skill never downloads external code or modifies your host MCP config). To enable optional cross-model pairing (e.g., Antigravity planning + Codex coding/reviewing), run these commands in your own terminal once, verify the `v1.5.1` release commit SHA, and restart your AI session:

```bash
( set -euo pipefail
  git clone --no-checkout --branch v1.5.1 --depth 1 https://github.com/AiTaste/go-work.git "$HOME/.local/share/go-work"
  # Verify immutable v1.5.1 commit SHA before checking out, registering, or linking:
  # replace with the exact v1.5.1 release commit SHA from GitHub Releases / main README
  test "$(git -C "$HOME/.local/share/go-work" rev-parse 'v1.5.1^{commit}')" = "<v1.5.1-commit-sha>"
  git -C "$HOME/.local/share/go-work" checkout --detach "<v1.5.1-commit-sha>"

  agy mcp add ai-codex -- python3 "$HOME/.local/share/go-work/mcp/ai-bridge-mcp/server.py" --mode codex

  # Install the dashboard and zero-token wait commands (put ~/.local/bin on PATH)
  mkdir -p "$HOME/.local/bin"
  chmod +x "$HOME/.local/share/go-work/mcp/ai-bridge-mcp/watch.py" "$HOME/.local/share/go-work/mcp/ai-bridge-mcp/wait.py"
  ln -sf "$HOME/.local/share/go-work/mcp/ai-bridge-mcp/watch.py" "$HOME/.local/bin/ai-bridge-watch"
  ln -sf "$HOME/.local/share/go-work/mcp/ai-bridge-mcp/wait.py" "$HOME/.local/bin/ai-bridge-wait"
)
```

See [`mcp/ai-bridge-mcp/README.md`](mcp/ai-bridge-mcp/README.md) for all 5 engines, `AI_BRIDGE_CODEX_WRITE_NETWORK=1` (for loopback socket tests), and security boundaries.

### 3. Start Your First Session

Invoke `/go-work` in any Git or SVN repository. On the very first run, `go-work` creates `~/.config/go-work/config.json` with your chosen models/tools so every future session boots straight into execution.

---

## 中文简介

`go-work` 是一套经过高并发跨端项目实战打磨的 **Leader–Worker 长期工程协作 Skill**，并附带零依赖 Python 多工具跨模型 MCP 桥接服务 **`ai-bridge-mcp`**（原生适配 **Codex / Antigravity / Claude Code / OpenCode / DeepSeek Harness** 五大主流编程工具，内置默认旗舰模型：`gpt-6.1-sol (high)`、`gemini-4-neon-high`、`claude-opus-5-5 (high)`、`deepseek-flash-max`）：

- **双模式自动适配**：接入 `ai-bridge-mcp` 时自动走 **Mode A（只读总控 + 独立沙箱异步 Workers + 独立双审）**；单工具环境下（如纯 Codex / Claude Code / Cursor）自动走 **Mode B（原生多代理/隔离工作区）**。
- **一次配置、永久免重复提问**：首次运行用 2 个大白话问题把主力总控模型、施工模型、超时上限、默认调用预算和 SVN 隔离方式写入 `~/.config/go-work/config.json`（支持项目内 `local/go-work.json` 覆写）；Skill 本身严守供应链安全边界，绝不替用户下载外部代码或修改宿主 MCP 配置——如需跨工具协作，按上方命令在终端手动安装并校验 `v1.5.1` 提交 SHA、注册 MCP 与看板/等待命令，重启一次会话即可直接开工。
- **五表跨会话记忆 + 防偷懒验收门禁**：3 张入库固定表（`AGENTS.md` / `docs/CURRENT-STATUS.md` / `docs/TODO.md`）+ 2 张私有表（`local/master-handoff-YYYYMMDD.md` + 随里程碑轮换的第 5 张阶段表及跨多轮必配的 `local/<phase>-criteria.json`），总控每轮巡检、人类拥有大目标最终签收权。
- **Git 与大型 SVN 仓库通吃**：Git 用 `git worktree`；大型 SVN 仓库原生支持 **ZFS `zfs snapshot + clone`（毫秒级零盘耗）**、Btrfs 快照、APFS/XFS `--reflink=always`、单副本互斥目录 + `svn changelist` 及稀疏检出。
- **三段式永续收口**：每轮收尾按条件输出三段式收口：① 简明汇报必需；② 有权限宿主 AI 合入/验证/上线 Prompt 仅在待宿主收尾或有人类专属步骤时输出；③ 下一任总控接力 Prompt 仅在多轮或后续任务未完时输出，并按里程碑/卡点/每 5 轮自动提醒执行 `/go-work retro` 进化工作环境。

- **v1.5.1 亮点**：统一共享锁哈希、增量返工范围与快照感知合并清理，明确包装器边界及严格只读看板。

**v1.5.1 更新**：`ai-bridge-wait` 零 token 等待后用 `*_task_status` 对账；看板默认简洁 20 条，`-d` 详情 6 条，支持 `top` 式实时键盘操作。`resume_worktree` + `expected_digest` 复用空闲工作区，`since_snapshot` 增量复审；`*_review_start` 异步只读审查无需新工作区。结构化阶段心跳与优雅取消提供进度和清理窗口；`mcp-full` 原生只验证模式无需候选和审批，并检测 HEAD/已跟踪树变更。落地轮次默认 `"auto"`，按启动确认预算初始化 `max(1, call_cap // 3)`，可显式配置整数 `1..33` 覆盖。 **Auto-Gear** 为小任务提供入口二选一；低风险总控直改须满足零运行/未收尾 Worker、审查与宿主任务及零未合入/待处理候选工作区，并行任务保留完整隔离，高风险任务执行独立二审。

## License

MIT
