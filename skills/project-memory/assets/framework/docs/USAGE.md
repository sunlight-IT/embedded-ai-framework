# AI / harness 使用说明（与具体 harness 无关）

本文是**任何 AI 或 harness 调用本框架的单一入口**。项目专属规则不在这里：先读项目的 `project-memory.json`，再读它指向的 `projectRules` / `candidateTemplate` / `aiPolicy`。
框架不读取时钟、不创建定时任务、不调用模型 API；调度由 harness 或主机环境提供。

## 0. 角色分工

| 谁 | 负责 | 不负责 |
| --- | --- | --- |
| CLI | 配置校验、路径解析、上下文清单与 SHA-256、候选格式/字段/状态/引用校验、发布/替换/拒绝/归档事务、崩溃恢复、包完整性 | 语义归纳、证据真伪判断、正式知识修改 |
| AI / harness | 读配置与规则、判断日志是否存在、生成候选、第二轮证据复核、逐条处置、更新唯一正式落点与索引、报告结果 | 自行更改状态机、绕过事务命令、写 harness 会话状态进候选 |
| 项目策略 | 审核主体、是否要人工确认、可改/禁改目录、授权边界 | 实现校验逻辑 |

`check` 通过 ≠ 语义正确。

## 1. 每次运行的标准序列

```text
0  定位 --repo-root 与 project-memory.json
   → verify-package（确认框架副本完整）
   → validate-config（确认路径、review.mode、noLogBehavior、schedule 只是提示）
1  按项目规则检查 <worklogRoot>/YYYY-MM-DD.md
   → noLogBehavior=silent 且不存在：不生成新候选；已有 active 仍先按 AI_REVIEW 审核
2  prepare --repo-root <root> --config <cfg> --date YYYY-MM-DD [--include ...] [--target ...] [--output ctx]
   → 得到 context 包（输入原文或 v2 的清单哈希 + 包尾权威 manifest + 每项 SHA-256；v2 可含目标快照）
3  AI 按 projectRules + candidateTemplate 生成配置格式的候选（v2 为补丁：目标锚节+关系+正文块）
   → 保存为 <basename>.md，配对 <basename>.context.md 同目录
4  check → 0 才继续；非 0 按退出码处理
5  无 active → publish；已有 active → 只能写 staging/ 并走 replace / reject 协议
6  AI 第二轮证据复核（见 docs/AI_REVIEW.md）→ 逐条写终态与确认信息
7  按项目授权更新唯一正式落点并同步项目索引（v2 accepted 按正文块幂等写入目标锚节）
8  archive → status → 对归档 candidate/context 再跑一次 check
```

`--date` 必须显式传入；所有路径相对 `--repo-root` 解析，与 shell 当前目录、主机时区和 harness 会话目录无关。

## 2. 生成候选时的硬约束

- 格式契约见 `docs/SPEC.md` 与框架 `templates/daily-review.md`；项目可通过 `candidateTemplate` 指向自己的副本。
- 证据引用必须能映射到 context 清单；需要清单外材料时用 `--include` 重新 `prepare` 并生成新修订。
- `上下文摘要` = 包尾 manifest 完整字节串的 SHA-256；`候选内容摘要` 按 `<LIFECYCLE>` 占位规则计算。
- 完整确认字符串写入具名字段，不留在会话里、不写在代码围栏或自由正文中。
- 禁止机器绝对路径、UNC、`file://`、secret、harness 专属字段或会话状态。
- 修改提案正文必须递增修订号并写 `staging/`，禁止覆盖 active pending。

## 3. 退出码与失败处理

| 码 | 处理 |
| --- | --- |
| 0 | 继续下一步 |
| 2 | 参数/输入/当日无日志/配置缺失；无日志按 `noLogBehavior` 静默或报告，不伪造候选 |
| 3 | 格式、字段、引用、摘要、状态或配置无效；修正后重跑，不得手工改摘要绕过 |
| 4 | 目标冲突、受保护、指针缺失/损坏、事务未恢复、包不完整；**失败关闭**，先 `recover` 或人工裁决 |
| 5 | 内部错误；保留现场并报告 |

四种结果必须区分：无日志静默、有日志但无新知识、工具错误、AI 未运行。不得把失败伪装成「无候选」。

## 4. AI 不得做的事

- 修改固件、Git commit/push、调用外部模型 API。
- 覆盖候选/归档、修改提案正文绕过摘要、手工移动事务文件、绕过 `check` / `publish` / `archive`。
- 把板级/局部事实泛化成通用规律；把推测升级为正式结论。
- 依据 harness 身份自行扩大 `review.mode` 或 `allow*` 授权。
- 把 `check` 通过表述为知识已被验证。

## 5. 不同 harness 如何平等接入

1. 所有 harness 读同一份 `project-memory.json`、同一个 CLI、同一份候选模板和 `docs/USAGE.md`。
2. 不写 harness 专属字段；候选与 context 是唯一交换格式，可由任一版本的 `check` 独立复算。
3. 调度器不属于框架依赖：Codex automation、Workbuddy skill、DeepSeek harness 指令或手动调用都走同一序列。
4. harness 适配层只做「定位配置 → 调用 CLI → 运行 AI 审核 → 安排时间 → 报告」，**引用而不复制**规则正文，避免 prompt 与文件规则漂移。

## 6. 新项目怎么开始

`init` 会生成配置模板与目录骨架（幂等、只创建不覆盖、支持 `--dry-run`），完整步骤见 `docs/PORTING.md`。
默认布局是仓库根 `project-memory.json` + `memory/` + `logs/`（`memoryRoot`/`worklogRoot` 可在配置中覆盖）。
`init` 不会创建当日工作日志、候选或任何项目事实；日志仍由开发过程按项目规则追加。
