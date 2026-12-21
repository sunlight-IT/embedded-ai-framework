# embedded-tool CHANGELOG

本文件**随 skill 一起复制、一起打包进 `embedded-tool.zip`**，是 skill 更新日志的
**唯一**落点：每次修改 skill 本体（`SKILL.md` / `references/` / `scripts/` / `config/` /
`assets/tool/` / 斜杠命令）都在这里按版本倒序追加一条记录，最新在最上。
**调用 skill 的工程内不建立任何有关 skill 的日志**；工程接入、覆盖 `tool/`、回滚、
编辑 `.embedded-tool/project.json` 等工程事实留在该工程自身的配置说明里，不写进本文件。

每条新版本必须带 `manifest`：由 `scripts/check_skill_log.py --show` 生成，是对除本文件外
全部 skill 文件的内容摘要。改了 skill 文件却没写新条目，`check_skill_log.py` 会报错——
这使日志与 skill 文件同步，而不是依赖记忆。v1.0.0 / v2.0.0 / v2.1.0 当时尚无 manifest
机制，故不填哈希；v2.1.0 版本号为事后补记。

## v2.6.1 — 2026-12-21 — 修复新工程预览失败、路由自检假通过，增加构建与产物预检

- Goal: 修复本次 H743 工程接入暴露的两个语义缺陷：新工程无法只读预览 `init_project.py --check --profile`；缺少 `CMakeLists.txt`、`CMakePresets.json` 的工程仍被 `toolchain_route.py --check` 报为 0 error，且 `run_tool.py` 会直接启动底层脚本后才发现缺文件。
- Changed:
  - `scripts/init_project.py`：`--profile --check` 直接从 profile 在内存加载清单，不再要求磁盘已有 `project.json`，零写入；无 `--force` 且已有工程清单时预览与实际执行都报告 `keeping existing`，`--force --check` 才报告 `would copy`。
  - `config/defaults.json`、`config/toolchain.schema.json`：能力新增 `requiresBuildDefinitions` 与 `requiredArtifacts`。`build` / `clangd` / `verify` / 启用后的 `dma_layout` 依赖构建静态前置；`flash` 要求 `hex`，`rtt` 要求 `elf`，`memory` 要求 `elf`+`map`；`codegraph` 保持独立。
  - `scripts/toolchain_route.py`：默认自检解析 `configs.build` 指向的渲染 `build.json` 与 `CMakePresets.json`，检查 `CMakeLists.txt`、各允许模式的 configure/build preset、隐藏状态、继承解析、引用的 `toolchainFile`/`CMAKE_TOOLCHAIN_FILE`、`binaryDir` 类型；缺失构成 `blocking` 与 error，退出 1。新增 `--config-only` 仅验证配置层/命令/依赖/产物提示，保留但不计入 `blocking`/`buildReady`。JSON 新增 `configured`、`configOnly`、`buildReady`、`buildCapabilities`、`blocking`；未绑定工程保持 `configured:false`、`buildReady:null`。
  - `scripts/run_tool.py`：实际执行前按所选能力运行构建预检并检查 `requiredArtifacts`，不满足返回 1 且不启动底层脚本；`--dry-run` 仍返回 0 展示计划，但在 `blocking` 列出未满足项。`emit` 输出逐条阻塞原因。
  - `SKILL.md` 与 `references/`（configuration、acceptance、workflows、troubleshooting、porting）：明确配置自检、构建就绪、实际执行三档；文档中的过时无条件 `--check` 用法按场景区分，补充 `--config-only`、JSON 字段与产物预检语义。
  - 新增 `tests/test_project_init_and_route.py`：12 项回归覆盖预览零写入/保留既有清单、元数据声明与畸形校验、未绑定状态、config-only 与默认路由分流、完整构建定义通过、缺工具链文件失败、`run_tool` 预检拒绝及 dry-run 展示。
- Verified:
  - `python -B -X utf8 -m unittest discover -s skills/embedded-tool/tests -p test_project_init_and_route.py -v`：12 项全部通过（改实现前确认红：8 failures + 2 errors；追加畸形元数据用例先红后绿）。
  - 真实当前工程：默认 `toolchain_route.py --root <工程> --check` exit 1，2 errors（缺 `CMakeLists.txt`、`CMakePresets.json`），3 个缺产物 warning；`--check --config-only` exit 0 且仍输出两项 `[block]`；`run_tool.py build --dry-run` exit 0 且 `blockingCount=2`；`run_tool.py build` 实际执行被 `preflight blocked` 拒绝（exit 1、`outputTail=[]`，未启动 build.py）。
  - 全量脚本 AST 解析、`defaults.json`/`toolchain.schema.json` JSON 解析通过；`check_skill_log.py` 与 `git diff --check` 通过（见提交校验）。
- Open: 本次只修 embedded-tool 的预览、就绪判定与运行前预检，不修改工程源码、CMake 业务配置或工具资产；当前工程仍因缺构建定义不可构建。预置的 `$env{}`/未知 CMake 宏无法静态解析时只给明确 warning，不伪造路径结论；`binaryDir` 在首次 configure 前不存在属于正常 warning。构建真实可执行性仍需后续 `cmake-scaffold` 修复。
- manifest: `b549d610a094730e`

## v2.6.0 — 2026-12-14 — 剥离 clangd / codegraph 出 build，改为 embedded-tool 内两个独立能力

- Goal: `clangd-setup` / `clangd-check` / `codegraph` 原先是 `build/build.py` 的子命令，
  其 `CompilationDatabase: build/{preset}` 为硬编码；工程把构建根迁到 `obj/` 后，
  生成位置落在 `obj/.clangd` 且路径写错，只能手工维护根 `.clangd`。按用户要求把两者
  从 build 中剥离，作为独立工具与独立能力留在 embedded-tool 内，并让路径全部由清单推导。
- Changed:
  - 新增 `assets/tool/clangd/clangd.py` + `clangd.json`（`setup` / `check` / `help`）：
    `.clangd` 的 `CompilationDatabase` 由 `paths.build_dir` 与 `paths.clangd_file` 相对推导，
    内容已是最新则不覆盖；`check` 明确忽略 clangd 返回码、声明不作构建门禁。
  - 新增 `assets/tool/codegraph/codegraph.py` + `codegraph.json`（`init` / `status` / `files` /
    `sync` / `help`）；`.codegraph` 与 cwd 取 `paths.workspace_root`（工程清单根，可与
    `projectRoot` 不同）。
  - 新增 `config/templates/clangd.json.tpl` / `codegraph.json.tpl`；`init_project.py` 的
    `TEMPLATE_OUTPUTS` 由 5 份增至 7 份，渲染产物 6→8 份，新增 `workspaceRootAbs` /
    `clangdFileAbs` / `configClangdAbs` / `configCodegraphAbs` 四个 token，
    `toolchain.json` 的 `configs` 补 `clangd` / `codegraph` 两项。
  - `assets/tool/build/build.py`：删除 `codegraph()`、`clangd_setup()`、`clangd_check()`
    三个函数及 `--action`、`clangd-setup`、`clangd-check` 的 CLI/帮助/映射；子命令收敛为
    `configure/build/clean/rebuild/all/help`。`assets/tool/build/build.json` 与
    `templates/build.json.tpl` 删除 `clangd` 段。
  - `config/defaults.json`：新增 `clangd` / `codegraph` 两个 capability（`optional: true`），
    依赖 `clangd` 的 `appliesTo` 由 `["build"]` 改为 `["clangd"]`，新增 `codegraph` 可选依赖；
    删除 build 的 `clangd-check` knownIssue。
  - 工程清单形状：`project.json` 的 `clangd` 由单个 `$include` 改为
    `{"clangdFile": ".clangd", "config": {"$include": "@asset/clangd/clangd.json#clangd"}}`；
    示例 profile 同步；渲染器以 CLI `--root` 为 `workspaceRoot`，使 `clangdFile` 解析到
    工程根而非 `projectRoot`（本工程 `projectRoot=obj`）。
  - `scripts/check_portability.py`：移除 `clangd-check` 硬编码 preset 循环锚点，COVERED 改指
    `clangd.config`；`scripts/sync_tools.py` 补注释说明新目录不静默采纳为母版。
  - `SKILL.md` 升 v2.6.0：描述、目的、决策树、任务卡片（五个→七个能力）、资产计数、
    配置层说明同步；`references/` 七份文档全部更新（capabilities 增加两节、workflows、
    configuration、environment、porting、troubleshooting、acceptance）。
  - 工程侧同步：`tool/build/build.py`、`tool/build/build.json` 与母版字节一致；新增
    `tool/clangd/`、`tool/codegraph/`；`.embedded-tool/project.json` 改新形状并重渲染 8 份配置；
    根 `.clangd` 保持 `obj/build/Debug` 不变。
- Verified:
  - `init_project.py --check`：8 份配置，无未解析 token；`clangd.json` 的 `clangd_file`
    指向工程根 `.clangd`、`build_dir` 指向 `obj/build`。
  - `toolchain_route.py --check`：0 error(s), 0 warning(s)；`clangd` / `codegraph` 能力
    命令展开正确；`clangd` 与 `codegraph` 依赖均 OK。
  - `run_tool.py clangd`（setup）：exit 0 / success True，输出「.clangd 已是最新，无需覆盖」，
    推导路径 `obj/build/Debug/compile_commands.json`，根 `.clangd` 字节不变。
  - `run_tool.py clangd --set subcommand=check`：exit 0，使用
    `obj/build/Debug` 编译数据库；`run_tool.py codegraph`（status）：exit 0，
    报出 715 files / 15,753 nodes。
  - `check_portability.py`：源码锚点由 6 降为 5；`py_compile` 全部脚本通过；
    新能力 `--dry-run` 与 `build --dry-run` 命令展开一致；`git diff --check` 对本任务文件
    exit 0（工作树里 `source/main.c:576` 的尾随空白为并行进程既有状态）。
  - `run_tool.py build`：命令展开与 `cmake --preset`/`cmake --build` 调度正常；实际编译因
    并行进程删除 `source/core/Inc/sdmmc.h` 失败，与本改动无关。
- Open: 根 `.clangd` 现由独立 `clangd setup` 能力维护；若再次改变工程布局，须同步
  `.embedded-tool/project.json` 的 `clangd.clangdFile` / `paths.buildDir` 后重新渲染。
  工程侧 `tool/` 的独立工具副本靠 `sync_tools.py` 显式同步，不自动采纳。
- manifest: `cf3c39a4fee61a8c`

## v2.5.0 — 2026-12-07 — 剥离遥测解码（tlm），skill 只保留构建 / 烧录 / 验证 / RTT / 内存读取

- Goal: 自带的 tlm 与工程侧 `tool/tlm/` 双份维护必然漂移——H743 工程侧已把 FRQE
  `bodyLen` 由 99 改为 109、新增 LPUART1 记录与 `packFreq` 回退，母版仍是旧副本；
  且 tlm 是唯一带单芯片常量（480 MHz 周期换算、CSV 设备列名）的能力，不适合留在
  通用 skill 内。按用户要求整体剥离，工程侧目录成为唯一副本。
- Changed:
  - 删除 `assets/tool/tlm/`（10 文件）与 `assets/tool/tests/test_tlm_contract.py`；
    母版由 45 文件 / 698,731 B 降为 34 文件 / 620,031 B。
  - `config/defaults.json`：移除 `capabilities.tlm`，能力集变为
    build / dma_layout / flash / verify / rtt / memory。
  - `config/profiles/stm32h743-example.project.json`：移除 `tlm` 段。
  - `scripts/init_project.py`：移除 tlm 渲染分支、`configs.tlmProtocol/tlmHealth/tlmLog`
    与 `tlm.cpuHz`；渲染产物由 8 份降为 6 份。
  - `scripts/check_portability.py`：移除 `tlm/tlm_decode.py`、`tlm/tlm_protocol.py`
    两个源码锚点与 COVERED 中对应一行。
  - `scripts/sync_tools.py`：新增 `IGNORE_REL_PREFIXES = ("tlm/",)` 与
    `IGNORE_REL_FILES = {"tests/test_tlm_contract.py"}`，工程侧保留的 tlm 不计为漂移。
  - `SKILL.md`：描述、目的、何时用、决策树、任务卡片同步为五个能力；母版计数改为
    34 文件 / 约 600 KB、渲染配置 6 份。
  - `references/`：capabilities 删除 tlm 章节；workflows 删除原第 7 节并重排编号；
    configuration / porting / troubleshooting / environment / acceptance 删除对应行与枚举。
  - 接入工程：H743 与 F103 的 `.embedded-tool/project.json` 移除 `tlm` 段，删除旧
    `tlm_protocol.json` / `tlm_health.json` 后重新渲染。
- Verified:
  - `init_project.py --check`：两工程均为 6 份配置，无未解析 token。
  - `toolchain_route.py --check`：能力列表不含 tlm；仅余既有 memory 依赖缺失
    （elftools / pygdbmi）与 pyocd 可选警告。
  - `sync_tools.py --to-project --check`：add 0 / update 0 / target-only 0。
  - `check_skill_log.py` 四路（源目录 / 源 zip / F103 目录 / F103 zip）一致。
- Open: 剥离后 tlm 仅在工程 `tool/tlm/` 维护，本 skill 不再提供解码能力，也不再运行
  其契约测试；跨工程复用需自行复制该目录并维护 `tlm_protocol.json` 与健康规则。
- manifest: `a063a884c0ac334a`

## v2.4.0 — 2026-12-04 — 修 rtt 判定 / 孤儿进程 / 配置键名 / memory 白名单四处契约缺陷

- Goal: 在 H7 工程用本 skill 做 SCH16T 批量均值验证时，`run_tool rtt` 持续报
  `success: False`、连续两次采集必失败、`memory` 拒绝默认渲染配置。逐项定位为
  skill 内部契约不一致，与目标固件无关，故修 skill 而非让调用方绕行。
- Changed:
  - `assets/tool/rtt/rtt.py`：RTT server 就绪后向**自身 stdout** 打印
    `Listening on port <port> for rtt connections (channel <name>/<id>)`。此前该字符串
    只存在于 OpenOCD 的临时日志里，而 `config/defaults.json` 的 `successMarkers`
    要求它出现在命令输出中，因此**健康采集也永远判失败**。
  - `scripts/run_tool.py`：① 长驻能力（`longRunning`）被超时终止视为正常停止——
    退出码 124 且标记命中即 `success: True`；② 执行段由 `subprocess.run(timeout=)`
    改为 `Popen` + `communicate(timeout=)`，超时后调用新增的 `terminate_tree()`
    （Windows `taskkill /PID <pid> /T /F`，POSIX `os.killpg(SIGKILL)` 配合
    `start_new_session=True`）。原实现只杀父进程，`rtt.py` 派生的 OpenOCD 变成孤儿
    并继续占用 9091/9093，下一次采集报 `port is occupied`，只能手工 taskkill。
  - `assets/tool/memory/memory.py`：`_ALLOWED_KEYS["root"]` 增加 `_comment`。
    `init_project.py` 给每份渲染配置都写了 `_comment` 横幅，而只有该白名单不接受，
    导致**默认渲染产物不可用**，此前只能 `--config` 指向手工剥离过的副本。
  - `scripts/init_project.py`：新增 `normalise_rtt_channels()`，把 `tcpPort`/`logFile`
    归一化为 `rtt.py` 实际读取的 `tcp_port`/`log_file`，兼容未迁移的旧清单；
    `config/profiles/stm32h743-example.project.json` 的 channels 同步改为 snake_case。
- Verified:
  - 复现命令（解释器需含 pyelftools / pygdbmi / pyocd）：`run_tool.py build`、
    `run_tool.py flash`、`run_tool.py rtt --timeout 8`、
    `memory.py read --config .embedded-tool/memory.json`。
  - `rtt` 连跑两次均 `success: True`、`reason: long-running stage stopped by timeout`；
    两次之间 `tasklist` 无 openocd、`netstat` 无 9091/9093 LISTENING；采集日志 0 EROR。
  - `build` / `flash` 返回 success，`memory` 返回 `status: ok`（不再报 `_comment`）。
  - 兼容性：故意用 camelCase 的 channels 重渲染，产物仍为 `tcp_port` / `log_file`。
- Open: `config/defaults.json` 的 rtt `successMarkers` 未改（仍为 `Listening on port`），
  改由 `rtt.py` 主动打印满足；rtt 输出若改走 stderr 不影响判定（run_tool 合并
  stdout + stderr）。
- manifest: `65b2dcefc359cde7`

> 说明：本条为**补记**——四项代码修复在 v2.3.0 的文件集里已经落地，当时未写日志。
> v2.3.0 的 manifest（`818f4a7be3740156`）对应 LF 行尾文件集；源目录当前为 CRLF，
> 同一内容字节不同，哈希随之变化（`804cce247560020e` 为 CRLF 且版本号仍 2.3.0 时的值）。
> 本条初次写入时误用了改版本号前的哈希，现按当前文件集勘误为 `65b2dcefc359cde7`；
> 文件内容未再改动，仅版本号与日志对齐，故不另开版本。

## v2.3.0 — 2026-12-04 — 日志归属收敛为单层，工程侧不再保留 skill 日志

> 推翻 v2.2.0 的「双层日志」设计。此前一日内的三次方案调整（工程侧并列日志 →
> 双层 → 单层）以本条为现行结论，不并列保留矛盾条目。

- Goal: 用户要求「有关 skill 每次更新的内容放入 `CHANGELOG.md`，调用 skill 的工程中
  不添加有关 skill 的 log」。上一版把 skill 本体演进与工程级事件分成两处日志，
  工程侧仍保有一套 `doc/skills-log/`；本条把它彻底收敛为单一落点。
- Changed:
  - 删除源工程 `doc/skills-log/`（`2026-12-04.md` + `INDEX.md`）：调用 skill 的工程
    不再有任何 skill 日志目录。原本记在其中的 skill 本体演进摘要早已迁入本文件，
    12:46 的跨工程落地事实由 F103 工程 `.embedded-tool/README.md` 承载。
  - 本文件头部改为单层约定；清理各历史条目中指向已删除 `doc/skills-log/` 的悬空引用。
  - `SKILL.md` 升 v2.3.0：「维护与日志」节删去「工程级事件写 `<工程>/doc/skills-log/`」，
    改为「工程侧不设 skill 日志」。
  - `AGENTS.md` 的 `## Skill Work Log` 节由双层判据改写为单层，并就地改写第 76 / 84 行
    两处排除条款；`.codebuddy/commands/embedded-tool.md` 第 8 条同步去掉工程级日志指引。
  - `references/acceptance.md` 与 `references/porting.md` 中「写入 `doc/skills-log/`」的
    指引改为写入工程配置说明或本 CHANGELOG。
  - `.workbuddy/memory/MEMORY.md` 就地改写长期约定与「文件分工」，不并列保留旧规则。
  - F103 工程 `.embedded-tool/README.md` 删去「Skill 演进历史」段（工程侧不再维护
    skill 演进日志）；两份斜杠命令副本同步。
  - `scripts/check_skill_log.py` **不变**：它本就只校验随包的 `CHANGELOG.md` 与当前
    skill 文件是否同步，正好承担单层日志的哈希护栏。
- Verified: `check_skill_log.py` 对源目录、源 zip、F103 副本、F103 zip 四路通过；
  负向探针（临时新增未记录文件）按预期报错；`quick_validate.py`、脚本 `py_compile`、
  全部 JSON/模板语法、`git diff --check` 通过；F103 副本与源 skill `diff -r` 一致。
- Open: 今后每次改 skill 文件，须先在顶部追加版本条目并粘贴新 manifest，再打包、
  再复制到其它工程；历史条目不补哈希。
- manifest: `818f4a7be3740156`

## v2.2.0 — 2026-12-04 — 日志归属改为双层，随包分发

> 本条的「双层」设计已被 v2.3.0 推翻，保留作为演进历史。

- Goal: 解决「以后优化 skill 时，日志不跟着 skill 文件走」——日志被定义为工程级资产
  （`<工程>/doc/skills-log/`），而 skill 是可分发资产（`.agents/skills/embedded-tool/` +
  zip），复制时只带走后者，F103 工程甚至没有 `doc/` 目录。
- Changed:
  - 新增本 `CHANGELOG.md`，置于 skill 根目录，`package_skill.py` 的 `rglob('*')`
    会自动把它打进 zip，随 skill 复制到任何工程。
  - 新增 `scripts/check_skill_log.py`：对除 CHANGELOG 外的全部 skill 文件计算规范化
    内容摘要，与最新条目的 `manifest`、`SKILL.md` 的 `version` 比对；支持 `--show`
    与 `--zip`，不一致即报错并给出修复步骤。首次 `--zip` 自检暴露脚本自身缺陷：
    `read_skill_zip` 把 `SKILL.md` 单独取出却未计入哈希集合，导致 zip 比目录少算
    1 个文件；已修复，使两者共用同一文件集合并重算 manifest。
  - `SKILL.md` 升 v2.2.0，补「维护与日志」节与资产表两行；`.codebuddy/commands/
    embedded-tool.md` 补维护流程第 8 条。
  - `AGENTS.md` 的 `## Skill Work Log` 改为双层判据，就地改写第 76 / 84 行的排除条款；
    `.workbuddy/memory/MEMORY.md` 就地改写 2026-12-04 旧约定，不并列保留矛盾条目。
  - 同步 F103 工程内 12:34 的旧 skill 副本（5 个漂移文件 + 上述新增文件），重打两份 zip。
  - 母版与工程 `tool/` 漂移：14:20 的修复只落在 `assets/tool/`，两个工程的 `tool/`
    仍是旧版；用 `sync_tools.py --to-project --apply` 各同步 `memory/memory.py`、
    `rtt/rtt.py` 两个文件，复核 0 漂移。
- Verified: `check_skill_log.py` 对源目录、源 zip、F103 副本、F103 zip 四路均通过
  （manifest `ed27de59a50b318b`）；临时新增未记录文件会按预期报错。`quick_validate.py`、
  6 脚本 `py_compile`、全部 JSON 语法、两工程 `tool/` 同步后 0 漂移、`git diff --check`。
- Open: 双层判据在 v2.3.0 被单层取代。

## v2.1.0 — 2026-12-04 — 修实跑暴露的 4 处契约缺陷

> 版本为事后补记。

- Goal: H7 工程批量均值验证时 `run_tool rtt` 恒判失败、连续两次采集必失败、
  `memory` 拒绝默认渲染配置。
- Changed:
  - `assets/tool/rtt/rtt.py`：就绪后向自身 stdout 打印 `Listening on port ...`，
    满足 `defaults.json` 的 `successMarkers`（此前该串只在 OpenOCD 临时日志里）。
  - `scripts/run_tool.py`：长驻能力超时终止视为正常停止（124 + 标记命中即成功）；
    执行段改 `Popen` + `communicate(timeout=)`，新增 `terminate_tree()`
    （Windows `taskkill /T /F`、POSIX `killpg`），消除 OpenOCD 孤儿进程占用 9091/9093。
  - `assets/tool/memory/memory.py`：`_ALLOWED_KEYS["root"]` 接受 `_comment`。
  - `scripts/init_project.py`：新增 `normalise_rtt_channels()`，把 `tcpPort`/`logFile`
    归一化为 `tcp_port`/`log_file`，兼容旧清单；示例清单同步改 snake_case。
- Verified: `rtt --timeout 6` 连跑两次均 `success: True` 且无残留进程/端口占用；
  build 退出 0；`memory.py read` 返回 `status: ok`；camelCase 清单重渲染仍得 snake_case。
- Open: rtt 输出若改走 stderr，标记匹配不受影响（run_tool 合并 stdout+stderr）。

## v2.0.0 — 2026-12-04 — 重构为自包含架构：tool/ 作为母版打包进 skill

> 推翻 v1.0.0 的「引用式封装 / 不复制工具脚本」前提。

- Goal: 让 `embedded-tool` 自带完整 host 工具母版，脱离目标工程原有 `tool/` 也能工作；
  换项目/换芯片只编辑一份工程清单；SKILL.md 提供可直接使用的工具命令契约。
- Changed:
  - 新增 `assets/tool/`：45 个文本文件 / 698,731 B，与工程 `tool/` 字节一致。
  - 可行性实证：把 `build.py`/`flash.py` 搬到任意目录后，配置里写绝对路径即可让
    `resolve_path`/`find_firmware`/`find_elf` 解析到目标工程（pathlib 中
    `SCRIPT_DIR / 绝对路径 == 绝对路径`），因此**不改工具源码一行**即可搬运。
  - 新增 `config/profiles/*.project.json` 单一适配清单、5 份 `.json.tpl` 模板、
    `scripts/init_project.py`（`$include` + `{@token}` 渲染 8 份绝对路径配置）。
  - `config/defaults.json` 改为能力层（`cwd=@toolRoot`）；`toolchain_route.py`/
    `run_tool.py` 支持 `@toolRoot` 锚定；新增 `sync_tools.py`、`check_portability.py`。
  - `SKILL.md` 全文重写；`references/` 增至 7 份，新增 `porting.md`。
- Verified: 打包 66 文件；渲染 8 份合法 JSON；7 能力命令展开；母版副本离线单测
  rtt 41/41、tlm 33/33、build 1/1；`sync_tools` 0 漂移。
- Open: 源码内锚点（TLM 480 MHz、DMA 检查器 SRAM 窗口、memory 探针白名单）未改，
  按 `references/porting.md` 在换芯片时处置；`dma_layout` 默认禁用。

## v1.0.0 — 2026-12-04 — 新建通用型 embedded-tool skill

> 其「引用式封装」结论已被 v2.0.0 推翻，此处仅保留版本起点。

- Goal: 把 `tool/` 下 build / flash / verify / memory 打包成 skill，tlm 可选；
  定名 `embedded-tool`，要求跨项目跨芯片通用、配斜杠命令、纳入版本库。
- Changed: 13 文件；`defaults.json` 全能力禁用，差异下沉到声明式 profile；
  配置优先级 defaults → local → profile → config；`toolchain_route.py` +
  `run_tool.py` 实现命令展开、三重判据、长驻护栏、模式归一化。
- Verified: `quick_validate.py` 通过、无 profile 自检 0 error、`verify.py --dry-run`
  三阶段正确、母版主机单测 build/rtt/tlm 通过。
- Open: 未做真实构建/烧录/板上验证；工程既有 `memory`/`tool/tests` 两处测试失败
  为改动前状态。
