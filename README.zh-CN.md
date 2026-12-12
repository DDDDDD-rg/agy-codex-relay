# agy-codex-relay（中文说明）

[![Relay tests](https://github.com/DDDDDD-rg/agy-codex-relay/actions/workflows/ci.yml/badge.svg)](https://github.com/DDDDDD-rg/agy-codex-relay/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)

[English Documentation (README.md)](README.md)

**面向 [Antigravity (`agy`)](https://antigravity.google) 与 OpenAI Codex (`codex`) 的轻量级双 Agent 协作协议与零依赖跨平台交接工具。**

无需部署重型编排框架或后台守护进程，`agy-codex-relay` 通过原生 CLI 互调、防“自己审自己”的独立审查护栏、无头子代理防递归协议以及纯 Python 标准库文件锁交接引擎（`handoff_write.py`），让两个助手稳定接力协作。

---

## 核心工作流

```mermaid
flowchart LR
    U["用户目标"] --> G["Antigravity（规划 / 可视化 / 综合定稿）"]
    G -->|"全新 --ephemeral 只读审查"| CR["Codex 审查员（空白会话）"]
    CR -->|"审查意见与修复项"| G
    G -->|"在 worktree / drafts 下发自包含任务"| CD["Codex 开发者（保留 SESSION_ID 续聊）"]
    CD -->|"diff 与测试输出"| CR2["全新空白只读 Codex 代码复审"]
    CR2 --> G
    G -->|"独立验收并汇报 diff 与测试"| U
    G -.->|"排他锁原子入账"| H["HANDOFF_LOG.md + logs/"]
```

- **清晰分工**：Antigravity 主导规划拆解、可视化与方案定稿；Codex 主导代码实现、调试、测试验证与独立挑刺审查。
- **防自审铁律**：重要计划与达阈值代码必须另开**全新空白只读会话**（`--ephemeral`）审查，严禁在开发会话里 `resume` 或 `fork` 自己审自己。
- **会话按场景分流**：审查/单次咨询默认 `--ephemeral`（不保留常规会话记录、不占侧边栏）；多轮代码开发保留 `SESSION_ID` 连续 `resume` 迭代。
- **零依赖跨平台交接引擎（`handoff_write.py`）**：仅依赖 Python 3.10+ 标准库，实现 Windows `ctypes` `LockFileEx` 与 POSIX `fcntl.flock` 统一排他锁、排他原子发布（`os.rename` / `os.link`）、崩溃可恢复 `init --recover`、`verify`、`rebuild-index` 及只读副本迁移 `migrate-v1`。
- **默认保守安全**：不默认外传代码、不预置免询问写入特权、不静默注入全局常驻规则。

---

## 三层能力边界（诚实声明谁负责兜底）

| 保障层 | 保障内容 | 实现方式 |
|---|---|---|
| **脚本强制保障** | 本地排他锁互斥、原子替换、符号链接/重解析点拦截、专用根目录标记校验、看板一致性核验 | `skills/agy-codex-relay/scripts/handoff_write.py`（仅承诺可信本地文件系统） |
| **宿主能力保障** | 沙箱隔离、文件系统读写边界、网络与 MCP 权限、命令审批 | 由 Antigravity / Codex 宿主沙箱提供；无法验证隔离时按协议停派 |
| **Agent 行为约定** | 分工协作、审查触发阈值、独立审查 6 项条件、无头防递归标记、四类授权核对 | 由 `SKILL.md`、`references/` 与用户自选启用的 `AGENTS.md` 片段约定 |

> **文件系统范围（V1）**：仅承诺同一可信本地用户的本地文件系统（NTFS / APFS / ext4）。SMB/NFS 网络共享、云同步目录（OneDrive / Dropbox / iCloud）与 WSL 跨系统挂载的并发锁语义不在 V1 承诺范围内。

---

## 3 分钟快速上手

### 1. 选择安装方式

所有运行时文件（`SKILL.md`、`scripts/`、`references/`、`templates/`）均 **100% 自包含**在 `skills/agy-codex-relay/` 内：

| 场景 | 安装方式 | 当前核验状态（2026-12-12） |
|---|---|---|
| **S1：Antigravity Plugin** | 将仓库根目录放入 `~/.gemini/config/plugins/agy-codex-relay/` | 清单与结构已核对；默认不注入全局 `rules/AGENTS.md` |
| **S2：Codex 用户级 Skill** | 仅复制 `skills/agy-codex-relay/` 至 `~/.codex/skills/agy-codex-relay/` | 已通过独立随机目录 `copytree` 脱离原仓打包测试 |
| **S3：Antigravity 用户级 Skill** | 仅复制 `skills/agy-codex-relay/` 至 `~/.gemini/config/skills/agy-codex-relay/` | 已通过独立随机目录 `copytree` 脱离原仓打包测试 |
| **S4：项目级 Skill** | 复制 `skills/agy-codex-relay/` 至 `<项目>/.agents/skills/agy-codex-relay/` | Experimental（团队推广前请在目标宿主实测发现优先级） |
| **S5：全局 + 项目双装** | 同时存在于用户级与项目级目录 | Experimental（避免在未验证优先级前重复安装） |

> 若希望每次会话自动读看板并入账，可按需从 `skills/agy-codex-relay/templates/` 复制对应侧的极简常驻片段到您自己的 `AGENTS.md`。

### 2. 在业务仓库外初始化独立交接目录

强烈建议将交接目录放在代码仓之外，避免误把交接日志提交到业务 Git 仓库：

```bash
python "<SKILL_DIR>/scripts/handoff_write.py" init \
  --root "<HANDOFF_ROOT>" \
  --lang zh \
  --project DemoApp \
  --scope "后端接口与自动化测试"
```

### 3. 写入并校验交接条目

按 `skills/agy-codex-relay/templates/handoff-entry.template.md` 写好临时 UTF-8 条目文件（**不要**手写 `- 摘要：` 行，由 `--summary` 自动生成）：

```bash
python "<SKILL_DIR>/scripts/handoff_write.py" add \
  --root "<HANDOFF_ROOT>" \
  --project DemoApp \
  --entry-file "<临时条目路径>" \
  --summary "完成认证重构，42 项单测通过，下一步补接口文档"

python "<SKILL_DIR>/scripts/handoff_write.py" verify --root "<HANDOFF_ROOT>"
python "<SKILL_DIR>/scripts/handoff_write.py" list --root "<HANDOFF_ROOT>" --json
```

---

## 常用命令速查与退出码

- `init --root DIR [--lang en|zh] [--project ID --scope 范围] [--recover]`：初始化交接根目录（同配置幂等；中断后可 `--recover` 恢复）
- `create --project ID --scope 范围 [--baseline 基线] [--entry-file 路径 --summary 摘要]`：新建项目分册（首条记录可选成对提供）
- `add --project ID --entry-file 路径 --summary 摘要`：向活跃项目幂等追加条目并刷新总看板（已归档项目禁止追加）
- `list [--json]`：查看所有项目状态与最新摘要
- `archive --project ID` / `reopen --project ID`：归档或重开项目
- `verify` / `rebuild-index`：持排他锁校验全库一致性，或在看板缺失/过期时从权威 `logs/` 完整重建
- `migrate-v1 --source 旧目录 --target 新空目录 [--lang en|zh]`：从旧版只读无损迁移至新目录（零改动源目录）

**退出码**：`0` 成功 · `1` 参数/格式/路径安全/权限/损坏错误 · `3` 权威数据已提交但看板刷新失败（运行 `rebuild-index` 修复） · `4` 排他锁竞争超时。

---

## 模型策略与四类默认授权

- **模型策略**：命令模板默认省略 `-m`，自动跟随本机 `~/.codex/config.toml` 当前默认模型（升级模型零维护），同时显式传 `-c 'model_reasoning_effort="low|medium|high|xhigh"'` 按任务分档。
- **四类默认授权**：
  1. 本地只读：遵循当前宿主会话权限；
  2. 跨服务外传材料（含只读审查）：默认先询问用户，仅发最小必要片段；
  3. 隔离区试改写入（`git worktree` / `drafts/`）：默认先确认，除非用户在本地规则中显式开启可选例外；
  4. 合并正式分支、覆盖原件、修改全局规则/配置、`git push` 或公开发布：一律当轮人工确认。

---

## 本地测试与后续路线图

```bash
python -B -m unittest discover -s tests -v
```

GitHub Actions CI（`.github/workflows/ci.yml`）覆盖 `ubuntu-latest`、`macos-latest`、`windows-latest` × Python `3.10` / `3.13` 共 6 个任务，采用最小 `contents: read` 权限。

**V0.2+ 计划**：可选纯静态环境自检脚本（`check_interop.py`，显式 `--probe-cli` 才探测外部 CLI）、Windows ACL 诊断辅助、动态多语言错误提示及社区实测的 POSIX CLI 模板微调。

## 开源协议

MIT License — 详见 [LICENSE](LICENSE)。
