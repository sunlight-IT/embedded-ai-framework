---
name: project-memory
description: 在任意工程中搭建可跨项目、跨 harness 复用的工程记忆系统。自带固定版本框架发布快照，按统一流程复制框架、校验完整性、幂等初始化项目配置与目录骨架、补写项目规则与日志约束，并跑通首轮整理验证。当用户要求给新工程接入记忆系统、搭建工程记忆框架、移植记忆系统、初始化 project-memory.json，或需要让 AI 按规范记录工作日志时，应使用本 skill。不修改固件，不提交 Git，不创建定时任务。
description_en: Bootstrap a portable project-memory system in any repository from a bundled fixed-version framework snapshot, with package verification, idempotent init, project rules and work-log guardrails. Use when onboarding a new or different project to the memory system.
allowed-tools: Read, Glob, Grep, Bash, Edit, Write, AskUserQuestion
version: "1.1.2"
agent_created: true
---

# Project Memory Bootstrap

## 目的

把工程记忆系统的接入流程固化为可重复执行的规范，使 AI 在新工程或任意不同工程中
按同一方式搭建：定位固定版本框架副本（必要时显式 vendor）→ 校验 → 幂等初始化 → 补项目规则与日志约束 → 验证。
框架本体（CLI、契约、模板、测试）随 `assets/framework/` 分发；本 skill 只承载流程与护栏，
不承载任何项目的知识、日志、候选或归档。

## 独立性边界

- 目标工程只需 Python 3 标准库；定时任务不属于框架依赖，不随包创建。
- `assets/framework/` 是本 skill 发布的固定版本框架包，包含 CLI、通用契约、模板与测试；
  项目直接使用随 skill 的副本，或由项目明确 vendor 到选定目录，不假定固定的工具目录。

## 何时使用

- 给新工程或不同工程接入、移植、初始化工程记忆系统。
- 生成或修正 `project-memory.json`、`projectRules`、`aiPolicy`、目录骨架与忽略规则。
- 把「substantial 任务写日志 + 同轮同步双索引」的规则写进目标工程规则文件。
- 验证一个已有工程中的记忆系统是否可跑通首轮整理。

## 何时不使用

- 修改固件、驱动、链接脚本或执行构建/烧录/硬件验证。
- 直接编辑项目的工作日志、候选、归档或正式知识正文（属于日常记忆流程，按框架 `USAGE.md` 执行）。
- 在目标仓库路径不明时凭经验猜测路径。
- 把每日整理改造成无人值守 CI 或自动采纳知识。

## 资源索引

| 需要 | 读取 |
| --- | --- |
| 完整 8 步流程、命令、退出码、失败处理、验收清单 | `references/workflow.md` |
| 配置模板、项目方四项决策、目标工程 AGENTS.md 日志规则模板 | `references/configuration.md` |
| 安装位置、与 embedded-tool 的独立性、发布包同步、版本护栏 | `references/installation.md` |
| 固定版本框架发布包（运行源，不加载到上下文） | `assets/framework/` |
| 从显式上游重建/校验发布包 | `scripts/sync_framework.py` |
| CHANGELOG 与 manifest 校验 | `scripts/check_skill_log.py` |
| 框架自身的命令、格式、审核、移植、升级契约 | `<framework>/README.md` 与 `<framework>/docs/` |

## 主流程

执行前先阅读 `references/workflow.md`，再按序执行：

1. 确认目标仓库根与 Python 3；检查是否已有配置或记忆目录，已有则只创建不覆盖。
2. 定位所用框架副本：缺省直接使用 `<skill>/assets/framework/`；只有项目明确要求独立 vendored 副本时，才整体复制到项目指定目录（下文 `<framework>`），并排除缓存与临时文件。
3. 对 `<framework>` 运行 `verify-package`，确认 `ok: true` 与 14 个发布文件。
4. 运行 `init --dry-run` 审阅计划，再运行 `init`；只创建不覆盖，不写项目事实。
5. 默认布局为根 `project-memory.json` + `memory/` + `logs/`；仅按项目方明确决定调整 `project-memory.json`，补写 `projectRules` 与 `aiPolicy`。
6. **把 substantial 任务写日志与双索引同步规则写入目标工程 `AGENTS.md`**（模板见
   `references/configuration.md`）。缺少此步，目标工程 AI 不会记录，系统空转。
7. 运行 `validate-config` 与 `status`；由 AI 按 `<framework>/docs/USAGE.md` 跑通首轮整理
   （`prepare` → 候选 → `check` → `publish` → 证据复核 → `archive` → `status`）。
8. 报告创建/跳过清单、命令退出码、`status` 结果与仍需项目方决定的四件事。

## 硬性护栏

- 不复制已有 `project-memory.json`、项目配置指向的日志/候选/归档/专题、本机 harness 记忆、
  定时任务配置、项目自有的固件调试或目标内存读取工具。
- 不覆盖已有文件、不跳过 `--dry-run`、不手工移动事务文件、不改候选摘要绕过校验。
- 不修改固件、不执行 Git commit/push、不调用外部模型 API、不自动建定时任务。
- 不把流程正文复制进 prompt：引用 `<framework>` 的 `USAGE.md` / `PORTING.md` / `SPEC.md` /
  `AI_REVIEW.md` / `CONFIGURATION.md`，避免与文件规则漂移。
- 不把 harness 会话状态、机器绝对路径或 secret 写入候选或上下文包。

## 失败处理

按框架共用退出码处理：0 继续；2 补齐输入或按 `noLogBehavior` 静默；3 按报错字段修正；
4 失败关闭（包不完整、目标冲突、指针损坏、事务未恢复时先 `recover` 或人工裁决）；
5 保留现场并报告。详细表见 `references/workflow.md`。

禁止把「无日志」「工具错误」「AI 未运行」伪装成「无候选」。

## 报告

按能力分档报告：执行了哪些命令、工作目录、退出码、创建/跳过文件、验证结果、
未解决警告。区分「命令执行成功」与「知识已被证据验证」；`check` 通过不构成语义审核通过。

## 维护与日志

`CHANGELOG.md` 随 skill 分发，是 skill 本体演进的唯一落点。改动 `SKILL.md`、
`references/`、`scripts/` 或 `assets/framework/` 后，按 `references/installation.md`
的 5 步流程追加版本条目、生成 manifest、同步 `SKILL.md` 版本、校验并重新打包。
工程侧不设 skill 日志；目标工程的接入事实留在目标工程自身的配置说明与工作日志中。
