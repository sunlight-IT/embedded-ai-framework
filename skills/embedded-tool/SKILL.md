---
name: embedded-tool
description: 在任意嵌入式固件工程中调度构建、烧录、验证、调试日志采集、目标内存读取，以及独立的 clangd / codegraph 索引工具。自带一套完整 host 工具母版，通过声明式工程清单适配不同项目与芯片。当用户要求编译固件、下载程序、执行 build-flash-verify 流程、读取目标变量或寄存器、分析 RTT 日志、更新 .clangd 或代码索引、排查工具链环境，或需要为新工程与新芯片接入工具链时使用。不修改固件。
description_en: Drive build, flash, verify, RTT capture, target memory reads and standalone clangd/codegraph index tools for any embedded firmware project using a bundled portable toolchain and a declarative project manifest.
allowed-tools: Read, Glob, Grep, Bash, Edit, Write, AskUserQuestion
version: "2.6.1"
agent_created: true
---

# Embedded Tool

## 目的

把一套完整的嵌入式 host 工具链（构建、烧录、验证、RTT 采集、在线内存读取）作为**自带资产**随 skill 分发，使 AI 在新工程中无需重新发现或重写脚本即可调用。工具本体位于 `assets/tool/`，是便携母版；目标工程只需一份 `.embedded-tool/project.json` 描述差异，由 `init_project.py` 渲染成绝对路径配置，工具即可指向任意工程、任意芯片。

遥测解码（tlm）已于 2026-12-07 从本 skill 剥离，不再随包分发；需要解码时使用工程自己的 `tool/tlm/`，其清单与规则由该工程维护。

由此解决两个问题：工具随 skill 走，不再依赖目标工程已存在 `tool/`；换项目换芯片只编辑一份清单，不修改 skill 逻辑、不修改固件。

## 何时用 / 何时不用

用：

- 编译固件、切换 Debug/Release、检查产物与编译数据库。
- 烧录镜像、选择调试后端与探针、确认烧录是否真正校验通过。
- 执行 build → flash → RTT 采集 的串联验证流程。
- 采集调试日志、读取目标变量/寄存器/内存、做在线诊断。
- 生成/校验 `.clangd` 与编译数据库、维护 CodeGraph 代码索引（独立能力，与构建解耦）。
- 工具链跑不通时定位是环境、配置、产物还是目标板的问题。
- 把这套工具接入一个新工程或一颗新芯片。

不用：

- 修改固件源码、驱动、链接脚本或 CubeMX 配置。
- 设计硬件 A/B 基线、做 HAL→LL 迁移判定、判定电气正确性。
- 在缺少工程清单且用户未提供工具链信息时凭经验猜命令。
- 把串联验证当作无人值守 CI 流水线。

## 自带资产与目录

| 路径 | 角色 |
|---|---|
| `assets/tool/` | 工具母版：38 个文本文件、约 600 KB，运行时**不加载进上下文**，直接执行；`clangd/`、`codegraph/` 为独立工具目录 |
| `config/defaults.json` | 能力层：每个工具的脚本、cwd、参数、成功标记、退出码语义、构建就绪标记、所需产物、依赖（固定，不含项目信息） |
| `config/templates/*.json.tpl` | 7 份工具配置模板，`{@token}` 由渲染器替换 |
| `config/profiles/*.project.json` | 可复制的工程清单示例 |
| `scripts/init_project.py` | 把工程清单渲染成 8 份绝对路径配置 |
| `scripts/toolchain_route.py` | 配置合并、命令展开、构建就绪、依赖与产物自检 |
| `scripts/run_tool.py` | 执行单个能力、三重判据、透传退出码 |
| `scripts/sync_tools.py` | 母版与工程 `tool/` 的双向同步与漂移检查 |
| `scripts/check_portability.py` | 报告源码内不可配置的项目锚点 |
| `scripts/check_skill_log.py` | 校验 `CHANGELOG.md` 与当前 skill 文件是否同步 |
| `CHANGELOG.md` | skill 自身演进日志，随 skill 复制、随 zip 分发 |

配置优先级：`config/defaults.json` → `<工程>/.embedded-tool/toolchain.json` → `--profile` → `--config`（深合并，后者覆盖前者）。未提供工程层时，所有能力自动禁用并给出一条明确警告，避免用默认配置硬跑。

## 硬约束

1. 先探测，后执行：开工先跑路由自检；存在 `error` 时停止并报告，不要用跑不通的配置硬跑。`--config-only --check` 只验证配置、命令、依赖和产物提示，不代表工程可构建；正常执行前必须默认自检通过（`buildReady: true`）。
2. 先展示计划：对任何会改变目标板状态的动作，先用 `--dry-run` 打印展开后的命令，确认后再执行。
3. 不修改工具母版以适配项目：换项目只编辑 `<工程>/.embedded-tool/project.json` 并重新渲染；确需改源码时，先评估并用 `sync_tools.py` 同步，避免母版与工程副本静默漂移。
4. 不猜测配置：缺失的路径、端口、profile、标记由工程清单或用户提供，禁止凭经验补全。
5. 不改写工程既有 `tool/`，除非用户明确要求；渲染产物写入 `<工程>/.embedded-tool/`。
6. 渲染产物含本机绝对路径，视为生成物：不要提交到版本库，只提交 `project.json`；换机器或迁移工程后重新渲染。
7. 长驻能力必须显式授权：RTT 采集与串联验证默认拒绝启动，须给 `--timeout` 或显式确认。
8. 不以单一退出码代替成功判据；构建、烧录、实时采集、在线读取、离线解码分档报告。
9. 不把任何地址、符号位置或 RTT 控制块位置写成常量；一律从当前构建产物解析。

## 开工三步

第一步，绑定工程。新工程先复制示例清单并编辑，再渲染：

```bash
python "<skill_dir>/scripts/init_project.py" --root <工程根> --profile stm32h743-example
# 编辑 <工程根>/.embedded-tool/project.json 后重新渲染
python "<skill_dir>/scripts/init_project.py" --root <工程根>
```

已有清单可直接指定：`init_project.py --root <工程根> --project <路径>/project.json`。用 `--check` 可只预览将生成的 8 份配置；对尚无 `.embedded-tool/project.json` 的新工程，`--check --profile <示例>` 会在内存中读取示例清单，退出 0 且不写任何文件。

第二步，路由自检（只读，不启动任何工具）：

```bash
python "<skill_dir>/scripts/toolchain_route.py" --root <工程根> --check
```

输出含命中的配置层、母版路径、每个能力展开后的命令与 cwd、依赖探测、产物一致性、已知坑。`warning` 逐条说明影响面；必需依赖缺失只影响其 `appliesTo` 覆盖的能力。

默认自检同时检查启用的构建相关能力：`build` / `clangd` / `verify` 要求渲染的 build 配置、`CMakeLists.txt`、`CMakePresets.json` 及所用预设引用的工具链文件存在且可解析。缺失时列出 `blocking` 并以非零退出码失败，JSON 同时给出 `configured`、`buildReady`、`blocking`。`buildReady: true` 只表示静态前置条件满足，不表示已经编译或产物存在。

工程尚未接入构建定义时，可显式使用 `toolchain_route.py --root <工程根> --check --config-only` 仅检查配置层、命令展开、依赖与产物提示；它退出 0 也不代表工程已经可构建。

第三步，展开并执行命令：

```bash
python "<skill_dir>/scripts/run_tool.py" <能力名> --root <工程根> --dry-run
python "<skill_dir>/scripts/run_tool.py" <能力名> --root <工程根> --set mode=Release
```

## 意图 → 动作决策树

| 用户意图 | 动作 |
|---|---|
| 接入新工程 / 新芯片 | `init_project.py --profile <示例>` → 编辑 `project.json` → 重新渲染 → `check_portability.py` |
| 编译 / 换构建模式 | `run_tool.py build`，必要时 `--set mode=<值>` |
| 校验产物布局 | `run_tool.py dma_layout`，默认禁用，仅在替换常量后启用 |
| 下载固件 | `run_tool.py flash`，先核对探针与后端 |
| 一条命令跑完整流程 | 先 `run_tool.py verify --dry-run`，再按 [workflows](references/workflows.md) 分步执行 |
| 采日志 / 看实时输出 | `run_tool.py rtt` 并给 `--timeout`，或显式确认长驻 |
| 读变量 / 寄存器 / 内存 | `run_tool.py memory`，用 `--set subcommand=<命令>` |
| 更新 `.clangd` / 检查编译数据库 | `run_tool.py clangd`，`--set subcommand=setup` 或 `check`；`check` 不作构建门禁 |
| 维护代码索引 | `run_tool.py codegraph`，`--set subcommand=init/status/files/sync` |
| 工具跑挂了 | 先 `toolchain_route.py --check`，再查 [troubleshooting](references/troubleshooting.md) |
| 工具版本漂移 | `sync_tools.py --from-project/--to-project --check`，确认后 `--apply` |

## 任务卡片

命令均在 `<skill_dir>/assets/tool/` 下执行；`<render>` 指 `<工程>/.embedded-tool/`。

| 能力 | 命令要点 | 成功判据 | 产物 / 首查 |
|---|---|---|---|
| build | `python build/build.py all --mode Debug --config <render>/build.json` | 退出码 0 | `build/<mode>/*.elf/.hex/.map`；首查工程 `CMakePresets.json` 与工具链文件 |
| clangd | `python clangd/clangd.py setup --mode Debug --config <render>/clangd.json` | 退出码 0 | 写出/更新 `<工程根>/.clangd`；`CompilationDatabase` 由清单路径推导 |
| codegraph | `python codegraph/codegraph.py status --config <render>/codegraph.json` | 退出码 0 | `<工程根>/.codegraph`；子命令 `init/files/sync` |
| flash | `python flash/flash.py --mode Debug --adapter <适配器> --config <render>/flash.json` | stdout 同时含 `Verified OK` 与 `Resetting Target` | 无产物；首查 OpenOCD、探针、HEX 是否存在 |
| verify | `python verify.py --mode Debug --adapter <适配器> --config <render>/verify.json` | `Workflow finished` | 长驻 RTT 收尾；先 `--dry-run`，禁止无人值守 |
| rtt | `python rtt/rtt.py start --mode Debug --adapter <适配器> --config <render>/rtt.json` | `Listening on port` | 追加写日志；Ctrl+C 是正常结束 |
| memory | `python memory/memory.py read --config <render>/memory.json` | 退出码 0 + JSON `status` | 退出码 2/3/4/5/6 分别为配置、镜像、连接、目标、超时错误 |

完整 CLI 参数、退出码语义与失败首查见 [capabilities](references/capabilities.md)。

## 结果判读

`run_tool.py` 返回结构化结果，判读顺序固定：退出码 → 成功标记 → 失败标记 → 输出尾段。

- 退出码在 `successExitCodes` 内只是**必要条件**，不是充分条件。
- `successMarkers` 必须全部命中；`failureMarkers` 任一命中即判失败。
- 退出码为 0 但标记未命中时，脚本返回 2 并列出缺失标记；不得据此宣称成功。
- 长驻阶段被超时终止属预期结束方式，须结合输出尾段判断采集是否有效。
- 退出码语义按能力的 `exitCodeMeanings` 解读，不同能力含义不同。
- `run_tool.py` 执行前对当前能力做预检：缺少构建定义或必需产物时返回 1，`reason` 以 `preflight blocked` 开头且不启动工具（`outputTail` 为空）。`--dry-run` 仍返回 0 展示命令，但会在 `blocking` 中列出未满足项，不能据此执行。

## 换项目 / 换芯片

配置层覆盖：工程根、CMakeLists、构建目录、ELF/HEX/MAP 名、preset、独立 clangd 编译标志与 `.clangd` 位置、探针与目标 cfg、端口、RTT 符号与搜索窗口、通道与日志名、内存 profile、链接脚本。

源码内不可配置的锚点（芯片 SRAM 窗口、内存探针白名单等）由 `check_portability.py` 列出，处置方式见 [porting](references/porting.md)。**不要假装一份 JSON 能改掉所有芯片差异**。

## 报告与验收

每次执行后按能力分档报告：执行了什么命令、cwd、退出码、成功/失败判据命中情况、产物路径、未解决的警告。硬件相关结论必须区分「命令执行成功」与「板上行为已验证」。

最小验收分三档：`--config-only --check` 无 error，证明配置、脚本与依赖可用；默认 `--check` 为 `buildReady: true` 且无 error，证明构建静态前置条件就绪；`--dry-run` 计划与预期一致且 `blocking` 为空。环境缺依赖如实声明，`buildReady: true` 不等于构建产物已存在或板上已验证。主机测试与分档口径见 [acceptance](references/acceptance.md)。

## 维护与日志

`CHANGELOG.md` 随 skill 一起分发，是**唯一记录 skill 本体演进**的地方。改动落在
`SKILL.md`、`references/`、`scripts/`、`config/`、`assets/tool/` 或斜杠命令时，必须：

1. 在 `CHANGELOG.md` 顶部追加 `## vX.Y.Z` 条目（倒序），写 Goal / Changed / Verified / Open。
2. 运行 `python "<skill_dir>/scripts/check_skill_log.py --show`，把输出的 manifest 填入该条目。
3. 把 `SKILL.md` frontmatter 的 `version` 同步为新版本号。
4. 运行 `python "<skill_dir>/scripts/check_skill_log.py`；通过后再打包、复制到其它工程。

护栏原理：manifest 是除 `CHANGELOG.md` 外全部 skill 文件的内容摘要。改了文件却没写新
条目，摘要对不上，脚本报错；只改日志不会改变摘要。用 `--zip <路径>` 可校验分发包与
日志是否一致。

**工程侧不设 skill 日志**：把 skill 接入某工程、覆盖工程 `tool/`、回滚、编辑
`<工程>/.embedded-tool/project.json` 等工程操作，不在工程目录内建立任何 skill 日志；
这类事实留在各自的工程配置说明中。使用 skill 产出的固件或硬件结论按工程惯例走项目
日志与两个索引。

## 资源索引

| 需要 | 读取 |
|---|---|
| 工程清单字段、模板渲染、配置优先级 | `references/configuration.md` |
| 每个工具的 CLI、参数、成功判据、退出码 | `references/capabilities.md` |
| 流程先后顺序与长驻阶段终止方式 | `references/workflows.md` |
| 依赖类别、解释器、平台差异 | `references/environment.md` |
| 失败现象与处置 | `references/troubleshooting.md` |
| 换项目/换芯片的适配点与源码锚点 | `references/porting.md` |
| 验收命令与报告模板 | `references/acceptance.md` |
| 配置形状 | `config/toolchain.schema.json` |
| 一份可复制的工程清单 | `config/profiles/stm32h743-example.project.json` |
| skill 自身演进历史与版本 | `CHANGELOG.md`（随包分发） |
