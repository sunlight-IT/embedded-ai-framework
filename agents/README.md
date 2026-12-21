# Agent 角色卡与编排规则

本目录是嵌入式工程的 5 张角色卡；本文件是给 lead（当前主 agent / 被用户委托的主 agent / 用户）的编排规则。
skills 保持独立：角色卡不放进 `.agents/skills/`，任何 agent 仍可单独调用任一 skill。
角色卡不绑定具体工程、芯片、源码目录、构建产物布局、项目文档名或调度时间；这些事实从项目配置、项目规则和所加载 skill 读取。

## 角色卡

| 文件 | 角色 | 加载的 skill | 交付物 |
|---|---|---|---|
| `hardware-intake.md` | 原理图与硬件解析负责人 | `hardware-intake` | `hardware-description.json`、`review-questions.json`、引脚表 |
| `cmake-builder.md` | CMake 构建工程师 | `cmake-scaffold` | 构建工程首次建立/适配的文件、源清单配置与报告 |
| `driver.md` | 驱动编写负责人 | 按项目规则按需 | 驱动/组件源码与源清单维护改动 |
| `toolchain.md` | 工具链负责人 | `embedded-tool` | 分档执行报告、实际产物路径与验证结果 |
| `project-memory.md` | 工程记忆负责人 | `project-memory` | 接入/修复/校验结果，整理、审核、归档后的记忆与正式知识更新 |

## lead 的派发方式

1. 拆解任务，按依赖和写入范围确定用哪些角色、哪些可并行。
2. 用 `subagent` 派发；prompt 必须自包含：角色卡路径、具体任务、输入路径、允许写入范围、交付物与验收标准、回报格式，以及项目事实/配置的位置。
3. 子代理先读取角色卡；需要 skill 的，按卡中“必须加载的 skill”用 `skill` 工具加载，不替子代理预判。
4. lead 汇总并验收；不绕过角色直接替角色干活。lead 为当前主 agent 时由它派发；lead 为用户时由用户委托的主 agent 执行派发。

## 标准流程（按任务裁剪）

1. `project-memory`：按需接入/修复/校验；工作日志封盘后按项目配置整理、审核、补录或归档。
2. `hardware-intake`：有新原理图、器件资料或硬件说明时产出硬件描述。
3. `cmake-builder`：无构建定义，或已有构建工程需要首次适配/修复时；完成后只做静态自检并交 `toolchain`。
4. `driver`：按已确认的硬件描述、任务范围和项目规范实现/修改源码；源文件增删时同步维护项目源清单。
5. `toolchain`：在所需写入完成并验收后执行 build；需要时再按项目授权执行 flash / verify / rtt / memory 等能力。
6. lead 验收，按项目配置的工作日志与索引规则记录，再按项目策略安排记忆整理或收尾。

新工程接入构建层时，`cmake-builder` 必须先只读盘点候选模块并请 lead 向用户确认哪些模块编入；未确认不得生成或 `apply` 构建文件。真实工程适配统一默认 `newlib-nano`；不能把某工程的模块清单当默认带入其他项目。

纯工具链任务（只构建、采集日志、读内存等）可直接派 `toolchain`。

## project-memory 的调用时机

- **工作日志（lead / 任务执行者）**：每个 substantial task 验收后，按项目 `project-memory.json` 的 `worklogRoot` 向 `<worklogRoot>/YYYY-MM-DD.md` 追加条目，并在同一轮更新 `worklogIndex`。`- 知识：<path>#<anchor>` 只是待整理路由标记，不是自动归档或立即调用 `project-memory` 的触发器。
- **每日归档（项目启用时）**：只在项目/harness 明确配置了调度或由用户/lead 派发时执行。同一日期的工作日志封盘后整理、审核、归档一次；已有该日期的 `reviewed/` 归档即视为封盘，不重复创建、不追加、不覆盖。框架与角色卡不创建任务，也不假定时区、执行时间或目标日期。
- **手动 / 异常 / 补录**：目标日期工作日志封盘后处理；`status` 出现 active / pending / staging / journal、漏整理日期、索引不一致或知识冲突时，先查 `status` 再派 `project-memory`；有 active 先审核归档。发现封盘日期又追加日志时报告 lead 作为历史遗留，不覆盖归档。
- **不调用**：纯问答、单行查询、只读检查不派；任务未验证完成或其他角色仍在写源码/构建文件/硬件产物时不派。
- **串行与单写者**：同一日期同一时刻只允许一个整理执行者；所有读写路径以配置字段解析，不假设固定目录。整理调用不得并发写配置的 `memoryRoot`、`formalIndexes` 或项目规则/策略文件。

## 派发模板

```text
角色卡：<framework>/agents/<角色卡>.md
请先读取并遵守该角色卡；按卡中“必须加载的 skill”的说明，用 skill 工具加载所需 skill（按需）。
任务：<具体任务>
项目事实/配置：<工程根、项目规则、配置文件/清单路径>
输入：<路径/资料/未决项>
允许写入范围：<路径或目录>
验收标准：<...>
交付：按角色卡的交付物与汇报格式
```

## 交接契约

- 只通过文件或明确报告交接，不互相修改对方产物：
  硬件描述/待确认问题 → lead 裁决 → `cmake-builder`（按需）→ `driver` → 源码 → `toolchain` → 分档报告 → `lead`。
- `driver` 发现硬件事实冲突 → 回报 lead / 硬件解析角色，不自行修改硬件描述。
- `cmake-builder` 不改业务源码；`toolchain` 不改源码或构建定义。
- 构建失败先分类：构建定义/源清单/CMake 配置问题回 `cmake-builder`；业务源码编译错误回 `driver`；环境、探针或板上问题由 `toolchain` 分档报告 lead。
- 每个角色只写自己交付范围内的文件；项目数据与项目配置的路径以项目自身规则/配置为准。

## 并行与串行

- 可并行：只读且不写同一文件的操作（例如只读校验、路由自检、索引状态查询）。
- 写操作按文件/目录范围串行：
  - `project-memory` 接入、修复、整理、审核会写项目配置/规则、记忆数据、归档或正式知识；与同范围其他写入串行。
  - `hardware-intake` 产出前，`driver` 不凭猜测接线或实现；lead 已书面接受风险的情况须记录。
  - `cmake-builder` 写入构建定义/源清单期间，`driver` 与 `toolchain` 不并发修改同一构建范围或构建。
  - `driver` 修改源码/源清单期间，`toolchain` 只允许只读检查；待 lead 验收后再执行构建验证。
- 同一工作区同一时刻只允许一个构建工程写入者，以及一个实际执行构建/索引写入的 `toolchain` 实例。
- 硬件操作（flash / rtt / verify / memory）串行；长驻命令按 skill 要求使用 `--timeout` 或取得明确确认，改板动作先 `--dry-run`。

## 收尾（lead）

- 按项目配置的 `worklogRoot`、`worklogIndex`、`formalIndexes` 与项目规则记录/同步；不写死 `doc/` 或固定索引文件名。
- 默认新接入项目的 `project-memory init` 布局是根 `project-memory.json` + `memory/` + `logs/`（`logs/INDEX.md`、空 `formalIndexes`）；项目可显式配置其他布局，之后所有角色只认配置。
- 校验/记录前运行项目要求的差异检查，例如 `git diff --check`；提交范围仅包含本次任务改动。
- 原始工作日志由 lead/任务执行者写；按上节时机与项目策略派 `project-memory` 进行整理/审核。

## 不变式

- `.agents/skills/**` 不因角色卡修改；skill 硬约束是唯一真相，角色卡只引用不复述，避免漂移。
- 状态语义只降不升：`needs_review` / `inferred` 不得写成 `confirmed`；存在 open blocking issue 时，下游须先由 lead 裁决或书面接受风险。
- skill 路由/校验出现 `error` 时停止并报告，不硬跑。
- 所有角色不执行 `git add/commit/push`；提交由 lead 验收后统一执行，只包含本次新增/修改且不覆盖无关工作区改动。
- 角色卡只放在 `<framework>/agents/`，不放进 skills，不叫 `SKILL.md`；不实现自动加载器。
- 跨工程复用：框架仓库内容拉取到目标工程后，按目标工程规则接入；不把某个工程的路径、芯片、模块、调度或配置复制进框架仓库。
