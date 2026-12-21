# Agent 角色卡与编排规则

本目录是嵌入式工程的 5 张角色卡；本文件是给 lead（当前主 agent / 被用户委托的主 agent / 用户）的编排规则。
skills 保持独立：角色卡不放进 `.agents/skills/`，任何 agent 仍可单独调用任一 skill。

## 角色卡

| 文件 | 角色 | 加载的 skill | 交付物 |
|---|---|---|---|
| `hardware-intake.md` | 原理图与硬件解析负责人 | `hardware-intake` | `hardware-description.json`、`review-questions.json`、引脚表 |
| `cmake-builder.md` | CMake 构建工程师 | `cmake-scaffold` | 构建工程首次建立/适配（CMake 骨架、`cmake-source.json`、`workbench_sources.cmake`、报告） |
| `driver.md` | 驱动编写负责人 | 无（日常源清单维护用 `cmake_source.py` 脚本） | 驱动/组件源码、源清单改动 |
| `toolchain.md` | 工具链负责人 | `embedded-tool` | 执行报告与产物路径 |
| `project-memory.md` | 工程记忆负责人 | `project-memory` | 接入/修复/校验结果、整理/审核/归档后的记忆与正式知识更新 |

## lead 的派发方式

1. 拆解任务，确定用哪些角色、哪些可并行。
2. 用 `subagent` 派发；prompt 必须自包含：角色卡路径（先读卡并遵守）+ 具体任务 + 输入路径 + 交付物与验收标准 + 回报格式。
3. 子代理读卡后，按卡中“必须加载的 skill”的说明用 `skill` 工具加载所需 skill（按需，lead 不替子代理决定）。
4. lead 汇总结果并验收；不绕过角色直接替角色干活。lead 为当前主 agent 时由它派发；lead 为用户时由用户委托的主 agent 执行 `subagent` 派发。

## 标准流程

1. `project-memory`（工程记忆管理：按需接入/修复/校验；工作日志归档后的整理/补录/审核）
2. `hardware-intake`（有新原理图/硬件资料时）
3. `cmake-builder`（仅当无构建文档，或已有 CMake/CubeMX 尚未适配 `workbench_sources.cmake` 时；负责首次建立/适配/修复构建工程，完成后只做静态自检并交 `toolchain`）
4. `driver`（按硬件描述实现/修改代码；已有 `hardware-description.json` 且无 open blocking issue，或 lead 已书面接受风险时可开工；日常源文件增删仍由它维护源清单）
5. `toolchain`（build → 需要时 flash → verify / rtt / memory；首次 configure/build 在 `cmake-builder` 完成写入后执行）
6. lead 汇总验收，按 `AGENTS.md` 写原始工作日志与索引，并按下文“project-memory 的调用时机”派发记忆整理或收尾

纯工具链任务（只构建、烧录、看 RTT、读内存）直接派 `toolchain`。

## project-memory 的调用时机

- **工作日志按任务记录（lead）**：每个 substantial task 经 lead 验收后，先由 lead 追加 `doc/worklog/YYYY-MM-DD.md` 与 `doc/worklog/INDEX.md` 行。`- 知识：<path>#<anchor>` 只是待整理路由标记，**不再作为立即调用 `project-memory` 或当天归档的触发器**；lead 可以在给用户的同一答复中完成记录，不必等待 `project-memory` 回报。
- **每日归档（主规则）**：`project-memory` 对一个日期只在**该日期工作日志封盘后**整理、审核、归档一次；一个日期只对应一次正式归档，不按 task 多次归档。工作日志在当天可继续追加；`reviewed/YYYY-MM-DD.*` 一旦存在即日期封盘，不再追加该日期日志、不再重跑或创建同名归档。
- **次日自动调度**：`工程记忆每日整理` 每天 00:10 Asia/Shanghai（自 2026-12-22 起）运行，目标日期为**计划触发日的前一天**（Asia/Shanghai）；只处理该目标日期，不处理触发日尚未封盘的日志。目标日无日志且无 active → 静默；目标日已有 `reviewed/` → 不重跑、不覆盖；自动任务与手派共享同一写约束。
- **手动/异常/补录**：不要当天中途归档。`status` 出现 `active` / `pending` / `staging` / `journal`、漏整理日期、索引不一致、知识冲突或用户要求补录时，可派 `project-memory`；只处理已封盘日期（或等次日），有 `active` 先审核归档。若发现已 `reviewed` 的日期又追加日志，报告 lead 作为历史遗留，不创建第二份归档、不覆盖 `reviewed/`。
- **不调用**：纯问答、单行查询、只读检查（不写工作日志）不派；任务未验证完成、其他角色仍在写源码/CMake/硬件产物时不派；同一日期已有 `reviewed` 归档时不重复整理。
- **串行与单写者**：同一日期同一时刻只允许一个整理执行者；自动调度与手派 `project-memory` 不得并发写 `doc/memory` / `doc/knowledge`。派发前先看 `status`；已有未结 active/journal 时先交给 `project-memory`；整理写操作与其他角色写入串行。

## 派发模板

```text
角色卡：.agents/agents/<角色卡>.md
请先读取并遵守该角色卡；按卡中“必须加载的 skill”的说明，用 skill 工具加载所需 skill（按需，不要替子代理决定）。
任务：<具体任务>
输入：<路径/资料/未决项>
工程根：<路径>
验收标准：<...>
交付：按角色卡的交付物与汇报格式
```

## 交接契约

- 只通过文件交接，不互相修改对方产物：
  `hardware-description.json` + `review-questions.json`（未决阻塞项）→ lead 裁决 → `cmake-builder`（按需，首次建立/适配构建工程）→ `driver` → 源码 → `toolchain` → 执行报告 → `lead`
- `driver` 发现硬件事实冲突 → 回报 lead/硬件解析角色，不自己改 `hardware-description.json`
- `cmake-builder` 的交付物：CMake 骨架/最小补丁、`cmake-source.json`、`workbench_sources.cmake`、场景/状态/保护路径报告；不修改驱动/组件业务源码
- `toolchain` 的 build/flash/verify 失败 → 报告 lead：构建配置/源清单/CMake 问题交 `cmake-builder`，业务源码编译错误交 `driver`；`toolchain` 不改源码/CMake，`driver`/`cmake-builder` 不跑构建/烧录
- 每个角色只写自己交付范围的产物

## 并行与串行

- 可并行：只读、不写同一文件的任务（如 project-memory 的只读校验 `status`/`validate-config`、`toolchain_route.py --check`、`codegraph status`）
- `project-memory` 的写操作（接入/初始化/修复，或整理/审核会写候选、归档、正式知识、索引与 `STATUS.md`）必须与其他写操作串行
- 串行：`hardware-intake` 产出前，`driver` 不得凭猜测接线；`cmake-builder` 写入构建文件期间，`driver` 与 `toolchain` 不得并发修改/构建；`driver` 修改源码/源清单期间，`toolchain` 只允许只读路由/索引检查，不得 build/flash/verify/memory；`cmake-builder` 完成静态自检并写入后，`toolchain` 才执行 configure/build；`driver` 完成并经 lead 验收后再派 `toolchain`
- 同一工作区同一时刻只允许一个构建工程写入者：`cmake-builder` 与 `driver` 不得并发修改 CMakeLists/`cmake-source.json`/`workbench_sources.cmake`；接入完成后日常源清单维护仍归 `driver`
- 同一工作区同一时刻只允许一个 `toolchain` 实例执行写操作（含 build/clangd/codegraph）；build/flash/rtt/verify/memory/clangd/codegraph 串行（`verify` 内含 build，运行期间不得并发 build）
- 硬件操作串行：flash / rtt / verify / memory 同时只允许一个角色实例（单探针）；长驻命令须 `--timeout` 或显式确认；改板动作先展示 `--dry-run`

## 收尾（lead）

- 按 `AGENTS.md`：substantial task 写 `doc/worklog/YYYY-MM-DD.md` 并在 `doc/worklog/INDEX.md` 加行（条目带 `- 知识：...` 或 `- 知识：无`）；新专题文档同步 `doc/INDEX.md`；运行 `git diff --check`
- lead 写原始工作日志与索引行，并按“project-memory 的调用时机”派 `project-memory` 角色按 `doc/memory/RULES.md`、`doc/memory/AI_REVIEW.md` 与框架 `docs/USAGE.md` 执行整理、补录、审核或修复

## 不变式

- `.agents/skills/**` 不因角色卡而改动；skill 的硬约束是唯一真相，角色卡只引用不复述，避免与 skill 漂移
- 状态语义只降不升：`needs_review` / `inferred` 不得写成 `confirmed`；存在 open 的 blocking issue 时，下游必须先由 lead 回答 `review-questions.json` 或书面接受风险
- skill 路由/校验出现 `error` 时停止并报告，不硬跑
- 所有角色不执行 `git add/commit/push`；提交由 lead 验收后统一执行，只包含本次新增文件或本次新增片段；不得覆盖/回滚工作区中与本次无关的既有修改
- 角色卡只放在 `.agents/agents/`，不放进 `.agents/skills/`、不叫 `SKILL.md`；不实现自动加载器
- 跨工程复用：复制 `.agents/skills/` + `.agents/agents/`，并在目标工程 `AGENTS.md` 加同款指针小节；目标工程若忽略 `.agents/`，复制后需 `git add -f` 或添加 `.gitignore` 例外，不要改动既有 `.agents/skills/**` 的忽略状态
