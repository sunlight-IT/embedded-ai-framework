# 项目配置、规则与日志模板

字段权威定义见框架副本 `docs/CONFIGURATION.md` 与 `docs/SPEC.md`。本文件只提供搭建时
需要项目方决策的内容与可复制模板，**不复制框架契约正文**。

## 最小配置模板

```json
{
  "configVersion": 1,
  "frameworkVersion": "1.1.0",
  "formatVersion": "daily-review-v2",
  "paths": {
    "memoryRoot": "memory",
    "worklogRoot": "logs",
    "worklogIndex": "logs/INDEX.md",
    "formalIndexes": []
  }
}
```

`init` 会生成等价模板（含默认 `review` / `schedule`）。所有路径必须是仓库相对 POSIX 路径；
框架拒绝绝对路径、盘符、UNC、`..` 段与符号链接越界。

统一默认布局（`init` 实际创建，路径相对仓库根）：`memoryRoot=memory`、`worklogRoot=logs`、
`worklogIndex=logs/INDEX.md`、`formalIndexes=[]`；可选文件默认落在
`memory/RULES.md`、`memory/templates/daily-review.md`、`memory/AI_POLICY.md`、
`memory/INDEX.md`、`memory/STATUS.md`。角色卡与 lead 从 `project-memory.json` 读取这些路径，
不把任何特定工程的 `doc/`、`docs/` 或工具目录当作默认。只有项目方明确决定时才修改配置布局。

`paths` 可选项及默认值：`projectRules` = `<memoryRoot>/RULES.md`、
`candidateTemplate` = `<memoryRoot>/templates/daily-review.md`、
`aiPolicy` = `<memoryRoot>/AI_POLICY.md`、`memoryIndex` = `<memoryRoot>/INDEX.md`、
`status` = `<memoryRoot>/STATUS.md`。

`review.mode`（默认 `human_required`）、`noLogBehavior`（默认 `silent`；只约束“无日志不生成新候选”，不阻止审核已有 active）、三个 `allow*`
（默认 `false`）与 `schedule` 目前只做校验和记录；审核主体与授权边界由项目 `aiPolicy` 决定，
框架不调度、不越权。`formatVersion=daily-review-v2` 时 `prepare` 可解析当日日志的
`- 知识：<path>#anchor` 指针与 `--target`，在展示区输出目标锚节快照（非证据），且大索引只列清单哈希；
历史 `daily-review-v1` 归档只读兼容，项目可显式切换配置，不自动重写旧档。

## 项目方必须决定的四件事

| 项 | 落点 |
| --- | --- |
| 目录布局与正式索引清单 | `project-memory.json` 的 `paths` |
| 知识分类、适用范围、证据口径、唯一正式落点、索引职责 | `projectRules` |
| 审核主体、是否要人工确认、可改/禁改目录、授权边界 | `aiPolicy` + `review.mode` |
| 谁在何时触发每日整理 | harness 自己（框架不含调度器，定时任务不随包复制） |

## 四层记忆（写进项目规则，避免混淆）

| 层 | 位置 | 性质 |
| --- | --- | --- |
| 原始记录 | `<worklogRoot>/YYYY-MM-DD.md` + `worklogIndex` | append-only 初步记录，不是结论 |
| 候选与处置档案 | `<memoryRoot>/pending|staging|reviewed/` | 提案，不是事实；归档只表示逐条已有处置 |
| 正式知识 | `formalIndexes` 指向的专题文档 | 唯一正式正文 |
| 本机临时记忆 | harness 本机目录（应被忽略） | 不是版本化来源 |

框架 `docs/AI_REVIEW.md` 是通用证据审查步骤；项目 `aiPolicy` 定义授权。两者不是同一文件。

## 目标工程 AGENTS.md 规则模板（搭建时写入）

把路径占位替换为该项目配置里的实际值：

```text
## Task Work Log
- 每个 substantial 任务（改行为/结构、多文件、硬件 bring-up、修 bug、产生后续依赖的
  测量或设计结论）结束时，在 <worklogRoot>/YYYY-MM-DD.md 追加
  `## HH:MM - 标题` 条目，至少含 Goal / Changed / Verified / Open；
  并在同一轮改动内于 <worklogIndex> 顶部加一行，同一天多条日志仍只占一行。
- 新增 <formalIndexes> 涉及的专题文档时，同步对应索引分组与症状表；
  结论变更时就地改写该行，不并列保留互相矛盾的根因。
- append-only，不重写历史条目；纯问答、单行查询、只读检查不写日志。
- skill / command 维护本身不写项目工作日志，只写该 skill 自带的 CHANGELOG.md。
```

## 为什么这一步不可省

`prepare` 只读当日日志；`noLogBehavior=silent` 且无日志时只表示不生成新候选（已有 active 候选仍按项目 AI_REVIEW 审核）。
若目标工程的 AI 没有写日志规则，就没有整理输入，候选、审核、正式知识整条链条都不会发生。
定时任务也不写日志，只消费日志。

## 每日整理调用入口

AI 按 `<framework>/docs/USAGE.md` 执行；命令契约见 `<framework>/README.md`，
字段/摘要/状态机见 `<framework>/docs/SPEC.md`，审核步骤见 `<framework>/docs/AI_REVIEW.md`，
升级见 `<framework>/docs/UPGRADE.md`。
