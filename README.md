# go-work

> **Leader–Worker AI Engineering Workflow + `ai-bridge-mcp`**
> Multi-round, high-trust software engineering with 5-table cross-session handoff, built-in vertical slicing, parallel isolated execution (**Git & SVN**), Leader primary + risk-triggered second review, and a short closeout in your language.

[English](#quick-start) · [中文说明](#中文简介)

---

## What's Inside

1. **[`skills/go-work/`](skills/go-work/SKILL.md)** — Portable Agent Skill compatible with **Antigravity, Codex, Claude Code, Cursor, Windsurf, and GitHub Copilot**:
   - **Auto-adapts to your environment**: Mode A (read-only Leader + external MCP worker bridge) or Mode B (standalone native multi-agent / worktree mode).
   - **Ask-once local config (`~/.config/go-work/config.json`)**: saves your preferred Leader/Worker models, timeout, default call cap, MCP bridge, and SVN strategy once—never asks again on future rounds (with optional per-project `local/go-work.json` override).
   - **5-Table Handoff + Immutable Milestone Criteria**: 3 VCS-tracked tables (`AGENTS.md`, `docs/CURRENT-STATUS.md`, `docs/TODO.md`) + 2 VCS-ignored local tables (`local/master-handoff-YYYYMMDD.md`, phase-rotatable `local/<phase>.md` + `local/<phase>-criteria.json`).
   - **Git & Large SVN Ready**: `git worktree` for Git; **ZFS `zfs snapshot` + `zfs clone`**, Btrfs subvolume snapshots, macOS APFS `cp -c -R`, XFS `cp --reflink=always -a`, single-WC + `svn changelist`, or sparse checkout for large SVN monorepos.
   - **Strict Engineering Governance**: built-in task decomposition, cumulative session call cap (asked once per session with Direct-Edit and AFK exceptions; cap, never a quota to burn), full-surface review (committed + staged + unstaged + untracked), Leader primary + risk-triggered independent second review (P0/P1 gate, default 1 rework loop with a narrow second rework only for unresolved security/data-loss P0), human milestone sign-off and periodic `/go-work retro` reminders.

2. **[`mcp/ai-bridge-mcp/`](mcp/ai-bridge-mcp/README.md)** — Zero-dependency Python 3.9+ stdio MCP bridge supporting **5 mainstream coding agent CLIs** (**Codex**, **Antigravity (`agy`)**, **Claude Code (`claude`)**, **OpenCode (`opencode`)**, and **DeepSeek Harness (`dsh`)**) with default top-tier model presets (`gpt-6.1-sol` `high`, `gemini-4-neon-high`, `claude-opus-5-5` `high`, `deepseek-flash-max`), detached async Git worktree workers, cross-model `*_review`, process-group cleanup, ownership manifests, and a live terminal dashboard (`watch.py`).

---

## v1.6.0 Highlights

- **Small changes** — `small_task_policy` defaults to `"ask"`. Direct edits require an idle `workspace_status`, an owned checkout and the landing lock. Busy or unknown status keeps the full workflow. Parallel work retains full isolation and high-risk work receives independent second review.
- **Review and landing** — The bridge reports rework scope, truncated reviews and incomplete Host receipts. [Local landing](skills/go-work/references/host-local.md) and [remote or device checks](skills/go-work/references/host-remote.md) have separate guides.
- **Closeout** — Table 4 holds the audit trail. A finished task or verified `/go-work retro` ends with a short summary. If only milestone sign-off remains, reply here to sign off and archive. A [5–10 line handoff](skills/go-work/references/handoff-and-tables.md#2-step-5-structured-closeout) appears only when an unfinished milestone needs a fresh session or the next Leader must continue active or unmerged tracks. The first line, `/go-work`, loads the workflow automatically.
- **Fast landing** — For docs, `AGENTS.md` and standalone `devtools/` helpers with no business runtime or existing test-suite changes, [local verification](skills/go-work/references/host-local.md#2-local-run-kinds) uses each changed script's `--self-test` and targeted doc, link and contract checks.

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

`npx skills add` installs only the `skills/go-work/` orchestration skill (sufficient for single-tool native mode; by design, the skill never downloads external code or modifies your host MCP config). To enable optional cross-model pairing (e.g., Antigravity planning + Codex coding/reviewing), first export `GO_WORK_SHA` in your terminal with the full 40-character `v1.6.0` commit SHA from GitHub Releases or the pinned README on `main`. Run the block below (which verifies the release commit SHA, registers `ai-codex`, and links `ai-bridge-watch` + `ai-bridge-wait` into `~/.local/bin` — ensure `~/.local/bin` is on `PATH`), then restart your AI session once after it succeeds.

```bash
( set -euo pipefail
  EXPECTED_SHA="${GO_WORK_SHA:?Set GO_WORK_SHA to the v1.6.0 release commit SHA from GitHub Releases or main README}"
  git clone --no-checkout --branch v1.6.0 --depth 1 https://github.com/AiTaste/go-work.git "$HOME/.local/share/go-work"
  test "$(git -C "$HOME/.local/share/go-work" rev-parse 'v1.6.0^{commit}')" = "$EXPECTED_SHA"
  git -C "$HOME/.local/share/go-work" checkout --detach "$EXPECTED_SHA"
  agy mcp add ai-codex -- python3 "$HOME/.local/share/go-work/mcp/ai-bridge-mcp/server.py" --mode codex
  mkdir -p "$HOME/.local/bin"
  chmod +x "$HOME/.local/share/go-work/mcp/ai-bridge-mcp/watch.py" "$HOME/.local/share/go-work/mcp/ai-bridge-mcp/wait.py"
  ln -sf "$HOME/.local/share/go-work/mcp/ai-bridge-mcp/watch.py" "$HOME/.local/bin/ai-bridge-watch"
  ln -sf "$HOME/.local/share/go-work/mcp/ai-bridge-mcp/wait.py" "$HOME/.local/bin/ai-bridge-wait"
)
```

See [`mcp/ai-bridge-mcp/README.md`](mcp/ai-bridge-mcp/README.md) for all 5 engines, `AI_BRIDGE_CODEX_WRITE_NETWORK=1` (permits outbound traffic as well as loopback tests), and security boundaries.

### 3. Start Your First Session

Invoke `/go-work` in any Git or SVN repository. On the very first run, `go-work` creates `~/.config/go-work/config.json` with your chosen models/tools so every future session boots straight into execution.

---

## 中文简介

`go-work` 是一套经过高并发跨端项目实战打磨的 **Leader–Worker 长期工程协作 Skill**，并附带零依赖 Python 多工具跨模型 MCP 桥接服务 **`ai-bridge-mcp`**（原生适配 **Codex / Antigravity / Claude Code / OpenCode / DeepSeek Harness** 五大主流编程工具，内置默认旗舰模型：`gpt-6.1-sol (high)`、`gemini-4-neon-high`、`claude-opus-5-5 (high)`、`deepseek-flash-max`）：

- **双模式自动适配**：接入 `ai-bridge-mcp` 时自动走 **Mode A（只读总控 + 独立沙箱异步 Workers + 独立双审）**；单工具环境下（如纯 Codex / Claude Code / Cursor）自动走 **Mode B（原生多代理/隔离工作区）**。
- **一次配置、永久免重复提问**：首次运行用 2 个大白话问题把主力总控模型、施工模型、超时上限、默认调用预算和 SVN 隔离方式写入 `~/.config/go-work/config.json`（支持项目内 `local/go-work.json` 覆写）；Skill 本身严守供应链安全边界，绝不替用户下载外部代码或修改宿主 MCP 配置——如需跨工具协作，按上方命令在终端手动安装并校验 `v1.6.0` 提交 SHA、注册 MCP 与看板/等待命令，重启一次会话即可直接开工。
- **五表跨会话记忆 + 防偷懒验收门禁**：3 张入库固定表（`AGENTS.md` / `docs/CURRENT-STATUS.md` / `docs/TODO.md`）+ 2 张私有表（`local/master-handoff-YYYYMMDD.md` + 随里程碑轮换的第 5 张阶段表及跨多轮必配的 `local/<phase>-criteria.json`），总控每轮巡检、人类拥有大目标最终签收权。
- **Git 与大型 SVN 仓库通吃**：Git 用 `git worktree`；大型 SVN 仓库原生支持 **ZFS `zfs snapshot + clone`（毫秒级零盘耗）**、Btrfs 快照、macOS APFS `cp -c -R`、XFS `cp --reflink=always -a`、单副本互斥目录 + `svn changelist` 及稀疏检出。

### v1.6.0 亮点

- **小改动先检查工作区**。默认先询问。只有工作区空闲、确认目标检出归属并持有落地锁，才可直接修改。忙碌或状态未知时走完整流程。并行任务保留完整隔离，高风险任务执行独立二审。
- **复审和合入**。桥接服务会标明返工是否越界、审查结果是否截断、宿主回执是否缺项。本地合入与远端或真机验收分开说明。
- **收尾用你的语言**。审计明细留在第 4 表。任务完成或 `/go-work retro` 验证通过后，只看简短总结。只剩里程碑签收时，在当前会话回复即可签收归档。只有未完成的里程碑必须换会话，或下一任总控要继续处理进行中或未合入的任务时，才会给出 5–10 行接力提示。首行 `/go-work` 自动加载工作流程。
- **快速合入**。仅修改文档、`AGENTS.md` 或 `devtools/` 下的独立辅助脚本，且业务运行代码和已有测试套件均无改动时，只运行新增或修改脚本的 `--self-test`，并检查受影响的文档、链接和契约。

安装前，请从 GitHub Releases 或 `main` 分支的 README 获取 `v1.6.0` 的完整 40 位提交 SHA，导出为 `GO_WORK_SHA`。上方命令会在检出前核对它。

## License

MIT
