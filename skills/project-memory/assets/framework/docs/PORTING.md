# 移植与接入规范

本文件回答两个问题：**复制哪些文件**、**新项目与不同 harness 怎么接**。

## 1. 固定版本框架：定位一个完整目录

`<framework>` 是项目使用的固定版本框架目录。缺省直接使用随 skill 的 `<skill>/assets/framework/`；
只有项目明确要求独立 vendored 副本时，才把该目录整体复制到项目选定位置（下文 `<framework>`）。
不要假定固定的工具目录；保留相对结构，发布文件清单以 `MANIFEST.sha256` 为准（可用 `verify-package` 校验）：

```text
<framework>/
  VERSION                      框架版本、配置/格式版本、兼容范围、来源
  MANIFEST.sha256              包内发布文件相对路径 + SHA-256（不含自身）
  project_memory.py            CLI（仅 Python 标准库）
  README.md                    命令与退出码
  docs/
    SPEC.md                    格式/摘要/状态机/路径安全契约
    AI_REVIEW.md               通用证据审查流程（不定义授权）
    CONFIGURATION.md           配置 schema、默认值、安全约束
    USAGE.md                   AI / harness 使用说明
    PORTING.md                 本文件
    UPGRADE.md                 升级与回滚
  templates/
    daily-review.md            通用候选模板（示例，不是候选）
  tests/                       框架自测与跨布局 fixture
```

复制时排除 `__pycache__/`、`*.pyc` 和任何运行时临时文件。
框架副本是**固定版本**：不依赖 Git submodule、中央服务、在线安装、模型 API 或特定调度器。

## 2. 不属于框架副本：不要复制

| 类别 | 例子 | 为什么 |
| --- | --- | --- |
| 项目配置 | 根 `project-memory.json` | 路径与策略是项目自己的，照搬会指向别的目录 |
| 项目规则/AI 策略 | `projectRules`、`aiPolicy`、`memoryIndex`、`status`、`templates/daily-review.md` 的项目副本 | 各项目分类、授权、索引职责不同 |
| 项目数据 | 工作日志、正式专题、`pending/` `staging/` `reviewed/`、`.runtime/` | 工程事实与运行态，必须跟着项目仓库版本化 |
| harness 适配 | 定时任务、skill、command、本机 memory 目录 | 每台机器/每个 harness 自建 |
| 同名但无关的工具 | 项目自己的目标内存/调试工具目录（如 ELF/DWARF/MAP + 调试探针读取） | 名字可能都含 memory，语义与依赖完全不同；**不要整目录复制项目工具目录** |

判断口诀：**框架副本只含「怎么校验和搬运」，不含「这个项目知道什么」**。

## 3. 新项目最小接入

```text
1. 定位 `<framework>`：缺省使用随 skill 的 `assets/framework/`；项目明确要求 vendor 时才复制到选定目录
2. python <framework>/project_memory.py verify-package --package-dir <framework>
3. python <framework>/project_memory.py init --repo-root <new-repo> --dry-run   # 先看计划
4. python <framework>/project_memory.py init --repo-root <new-repo>            # 只创建不覆盖
5. 按项目习惯编辑生成的 project-memory.json；补写项目规则与 AI 策略
6. python <framework>/project_memory.py validate-config --repo-root <new-repo> --config project-memory.json
7. 开发时按项目规则追加当日日志，再按 docs/USAGE.md 跑完整流程
```

`init` 的统一默认布局是 `memory/` + `logs/`：仓库根 `project-memory.json`，`memory/` 存放规则、策略、模板、索引、状态及 `pending/ staging/ reviewed/ .runtime/`，`logs/` 存放 `INDEX.md` 与当日日志，`formalIndexes=[]`。项目方明确选择其他目录时仅改配置（例如 `knowledge/memory`、`notes/logs`），无需改框架源码。
`init` **不创建当日工作日志、候选或任何项目事实**，不覆盖已有文件，可重复运行；`--dry-run` 不写任何字节。
它会追加 `<memoryRoot>/.runtime/` 到项目 `.gitignore`（已有则不重复），运行态不入库。

## 4. 手工接入（不用 init 时）

不使用 `init` 时，在新项目根写 `project-memory.json`。下面是“项目自定义布局”的示例；默认布局见上节及 `CONFIGURATION.md`：

```json
{
  "configVersion": 1,
  "formatVersion": "daily-review-v2",
  "paths": {
    "memoryRoot": "knowledge/memory",
    "worklogRoot": "notes/logs",
    "worklogIndex": "notes/logs/INDEX.md",
    "formalIndexes": ["knowledge/INDEX.md"]
  }
}
```

然后自建：`projectRules`（默认 `<memoryRoot>/RULES.md`）、`candidateTemplate`（默认 `<memoryRoot>/templates/daily-review.md`）、
`worklogIndex`、`formalIndexes[]`、`<worklogRoot>/YYYY-MM-DD.md`，以及 `memoryRoot` 下的
`pending/` `staging/` `reviewed/`。候选模板必须遵守配置 `formatVersion` 的契约（`SPEC.md`；
`daily-review-v1` 归档只读兼容、`daily-review-v2` 用于新候选）。

## 5. Harness 接入（薄适配）

- 适配器只做：解析仓库根与配置 → `verify-package` / `validate-config` → 按项目规则检查日志 →
  `prepare` → 运行 AI 生成/审核候选 → `check` / `publish` / `archive` / `status` → 报告结果。
- 调度由 harness 或主机环境提供；日期用 `--date` 显式传入，`schedule` 只是提示元数据。
- **引用而不复制** `USAGE.md` / `AI_REVIEW.md` / 项目规则正文，避免 prompt 与文件规则漂移。
- 不把 harness 会话存储当作知识来源，不在候选里写 harness 专属字段。
- 无日志 `silent`（只表示不生成新候选；已有 active 仍审）、事务异常、目标冲突时停止并报告，不自动替换或采纳。

## 6. 验收清单

- 项目 A 与项目 B（完全不同目录布局）使用同一份框架副本，仅改配置即可跑通
  `validate-config` / `prepare` / `check` / `publish` / `archive` / `status`。
- 不同 harness 生成的合法 candidate/context 由同一个 `check` 接受；畸形格式、清单外引用、
  摘要错配、路径逃逸、目标冲突全部失败关闭。
- 至少覆盖：无日志 silent、有日志但无新知识、active pending、stale source、
  损坏/未完成 journal、归档冲突与恢复。
- 配置路径拒绝仓库根外访问；不读取配置之外的敏感文件。
- 项目 AI 策略能阻止未授权的正式文档写入；默认不允许 Git commit/push、固件修改、外部模型 API。
- 升级只替换框架副本；项目配置、规则、日志、候选归档、运行状态、harness 配置字节不变，失败可回滚。
- 已发布的 `daily-review-v1` 候选与归档在新副本中仍能校验；v2 新格式按配置切换，不静默覆盖历史文件。
- 手动调用同样能完成核心流程，调度器不是依赖。
