# project-memory CHANGELOG

本文件**随 skill 一起复制、一起打包**，是 `project-memory` skill 本体演进日志的**唯一**落点。
按版本倒序追加；只改日志不会改变 manifest。

- 本 skill 与 `embedded-tool` 完全独立：不共用资产、配置、版本线或日志，不并入
  `embedded-tool.zip`；`scripts/check_skill_log.py` 是本 skill 自带的独立实现。
- 维护源是来源工程的 `tool/project_memory/`；`assets/framework/` 是由
  `scripts/sync_framework.py` 生成的安装快照，不是第二个维护源。
- manifest 由 `python <skill>/scripts/check_skill_log.py --show` 生成，是对除本文件外
  全部 skill 文件的内容摘要。改了 skill 文件却没写新条目，校验会报错。
- **工程侧不设 skill 日志**：接入新工程、生成配置、覆盖工具目录等事实留在目标工程
  自身的配置说明与工作日志中，不写进本文件，也不写进来源工程 `doc/worklog/`。

## v1.1.1 — 2026-12-21 — 修复框架快照的 LF 内容摘要

- Goal: 修复新工程按 README 拉取后 `verify-package` 失败（exit 4）的问题：v1.1.0 快照的 `MANIFEST.sha256` 中有 8 个条目仍是规范化前的摘要，与仓库按 `.gitattributes` 检出的 LF 内容不一致。
- Changed:
  - `assets/framework/MANIFEST.sha256`：按 LF 规范化后的 6 个 `docs/` 文件、2 个测试与其余 14 个发布文件重新生成摘要并同步快照；快照内容与维护源逐字节一致，版本仍为 framework 1.1.0。
  - `SKILL.md`、`references/workflow.md`、`references/installation.md`：发布文件数由过时的 13 更正为 14，版本升至 1.1.1。
- Verified: 将维护源按 LF 规范化后运行 `sync_framework.py --sync` 返回 `diff.ok=true`（15/15 文件含清单）、快照 `verify-package` 返回 `ok=true`（14 个发布文件，frameworkVersion 1.1.0）；`check_skill_log.py` 校验通过。
- Open: 来源工程的本地 CRLF 检出仍应自行按 LF 规范化；该修复仅重建快照内部清单，不改运行时代码、规则或项目数据。
- manifest: `d589d38a3000e66f`

## v1.1.0 — 2026-12-17 — daily-review-v2（主题常驻 + 补丁归纳）与无日志语义

- Goal: 把候选从“摘要+二次改写”升级为“补丁式”：正式知识只在审核 `accepted` 时按正文块幂等写入目标锚节（`path#anchor`）；新增 v2 机械校验（目标在主题注册表登记、目标锚节存在、目标快照 sha256、`<!-- mem:ID -->` 幂等标记、重复无正文、目标文档不作证据来源）；保留 v1 旧归档只读兼容；明确 `noLogBehavior=silent` 只约束不生成新候选，已有 active 仍须审核。
- Changed:
  - `project_memory.py`：支持 `daily-review-v1` / `daily-review-v2` 双格式（候选与 context 清单格式一致）；`prepare --target` 与当日日志 `- 知识：<path>#anchor` 指针生成「目标快照（非证据）」（锚节内容+节哈希，不进来源清单）；v2 上下文对 `formalIndexes`、`worklogIndex` 只列清单哈希、不嵌入正文；v2 `check` 校验主题注册表/锚/快照/幂等标记/重复无正文/目标不得入清单；`TARGET_RE`、`extract_section()`、`registry_paths()`、`targets_from_worklog()`；init 模板默认 `daily-review-v2`；框架版本 1.1.0、兼容 1.0.0/1.1.0。
  - `templates/daily-review.md`（框架快照；来源工程的副本另由项目维护）：更新为 v2 字段、正文块与枚举；框架快照保持通用占位路径（`<memoryRoot>` / `<path>.md#<anchor>`）。
  - `README.md` / `docs/SPEC.md` / `docs/CONFIGURATION.md` / `docs/AI_REVIEW.md` / `docs/USAGE.md` / `docs/UPGRADE.md` / `docs/PORTING.md` 与 skill `references/configuration.md`、`references/workflow.md`：v2 契约、prepare `--target`、目标文档不作证据、noLogBehavior 只约束生成、v1 归档只读兼容。
  - `tests/test_daily_review_v2.py`：新增 v2 prepare/check 用例（目标快照、注册表、幂等标记、重复关系、目标入清单拒绝、prepare 瘦身）；另更新 `test_package.py` 的版本/模板期望与 `test_portable_config.py` 的 formatVersion 用例。
- Verified: `python tool/project_memory/project_memory.py verify-package --package-dir tool/project_memory` ok（frameworkVersion 1.1.0，14 文件）；`python -m unittest discover -s tool/project_memory/tests` 94 项通过（2 skipped）；`sync_framework.py --source tool/project_memory --sync` 14/14 文件一致且快照 verify-package ok；`check_skill_log.py` 校验通过。
- Open: 来源工程的项目级 v2 切换与 8 篇知识文档迁移已按同日工作日志实施；首次真实 v2 候选的端到端验证由 2026-12-17 之后的每日任务完成；skill zip 分发打包校验待发布时执行。
- manifest: `9b18d575b74eaff4`

## v1.0.0 — 2026-12-10 — 独立创建跨工程记忆系统搭建 skill

- Goal: 把「新工程 / 不同工程接入工程记忆系统」的流程固化为可被 AI 重复执行的规范，
  避免每次口述；同时满足与 `embedded-tool` 完全解耦、可在任意工程触发。
- Changed:
  - 以 skill-creator 的 `init_skill.py` 创建 user 级 skill
    `~/.codebuddy/skills/project-memory/`，删除全部模板示例文件。
  - `SKILL.md`：触发条件、独立性边界、8 步主流程、硬性护栏、失败处理、报告与维护规则；
    详细内容下沉到 `references/`，不在 prompt 中复制框架契约正文。
  - `references/workflow.md`：完整接入流程、命令、退出码、失败处理与验收清单。
  - `references/configuration.md`：配置模板、项目方四项决策、四层记忆、
    目标工程 `AGENTS.md` 写日志规则模板。
  - `references/installation.md`：user / project skill 安装位置、与 `embedded-tool` 的
    独立性、单一维护源同步、版本与日志护栏、升级步骤。
  - `scripts/sync_framework.py`：从维护源生成/逐字节校验 `assets/framework/`，
    并调用快照自身 `verify-package`。
  - `scripts/check_skill_log.py`：独立的 CHANGELOG manifest 护栏（目录 / zip 双模式）。
  - `assets/framework/`：固定版本 1.0.0 的 13 个发布文件快照（含 VERSION 与
    MANIFEST.sha256），由同步脚本生成。
- Verified: `sync_framework.py --sync` 比对 14/14 文件、changed/extra/missing 均为空，
  快照 `verify-package` exit=0（13 文件、frameworkVersion 1.0.0）；
  `quick_validate.py` 通过；`check_skill_log.py` 与 `--zip` 校验通过；
  `package_skill.py` 产出可分发 zip。来源工程框架包 `verify-package` 仍通过，
  未改动来源工程的任何框架文件、候选、归档或工作日志。
- Open: 阶段 B（项目规则与 AI 策略正式分层）、D（harness 适配与第二个真实项目试用）
  仍待实施；`reviewMode` 状态转换、`.runtime` 并发锁、`--config` 兼容终点等待定案。
- manifest: `f221e6eee5f5d882`
