# 配置规范：工程清单与模板渲染

本 skill 自带工具母版 `assets/tool/`。工程之间的差异集中在**一份清单** `<工程>/.embedded-tool/project.json`；`init_project.py` 把它渲染成 8 份绝对路径配置（含独立 `clangd.json` / `codegraph.json`）。换项目或换芯片时只编辑这份清单并重新渲染，不修改 SKILL.md、references、scripts 或工具源码。

## 两层配置

| 层 | 文件 | 内容 | 是否随工程变化 |
|---|---|---|---|
| 能力层 | `<skill>/config/defaults.json` | 每个能力的 `script`、`cwd`、`args`、`successMarkers`、`failureMarkers`、`successExitCodes`、`exitCodeMeanings`、`dependencies` | 否 |
| 工程层 | `<工程>/.embedded-tool/toolchain.json` | `projectRoot`、`toolRoot`、`configs`、`artifacts`、`modes`、`probe` 的绝对路径值 | 是（由渲染器生成） |

`toolchain_route.py` 深合并顺序：`defaults.json` → `<工程>/.embedded-tool/toolchain.json` → `--profile` → `--config`。工程层缺失时，路由自动禁用全部能力并给出一条警告，不会用空配置硬跑。工程层存在时默认自检还要求构建静态前置条件就绪；`--check --config-only` 仅检查配置、命令展开、依赖与产物提示，不能证明工程可构建。

`cwd` 以 `@toolRoot` 开头时锚定到 skill 自带的 `assets/tool/`，因此 `build/build.py` 这类相对脚本路径解析到母版，而非目标工程。

## 为什么全部渲染成绝对路径

母版脚本有三类路径基准，直接复制会因 `../..` 指向 skill 内部而失效：

| 基准 | 脚本 | 处理方式 |
|---|---|---|
| 脚本所在目录 `SCRIPT_DIR` | `build/build.py`、`flash/flash.py` | 配置里写绝对路径；`SCRIPT_DIR / 绝对路径` 在 pathlib 中等于该绝对路径 |
| 配置文件所在目录 | `rtt/rtt.py`、`memory/memory.py`、`verify.py` | 源码已支持绝对路径直通，无需改动 |

该行为已用「把脚本搬到临时目录 + 绝对路径配置」实证：`build.resolve_path`、`flash.find_firmware`、`flash.find_elf` 均解析到目标工程，结果 PASS。

## 渲染产物

`init_project.py` 在 `<工程>/.embedded-tool/` 生成：

| 文件 | 来源模板 / 来源 | 关键绝对路径字段 |
|---|---|---|
| `build.json` | `templates/build.json.tpl` | `paths.project_root/build_dir/cmake_lists/main_file` |
| `flash.json` | `templates/flash.json.tpl` | `paths.project_root`、`modes.*.firmware/elf` |
| `rtt.json` | `templates/rtt.json.tpl` | `paths.project_root`、`modes.*.elf`、`rtt.channels[].log_file` |
| `memory.json` | `templates/memory.json.tpl` | `projectRoot`、`firmware.modes.*`、`firmware.linkerScript` |
| `verify.json` | `templates/verify.json.tpl` | `paths.tool_root`（指向母版）、`configs.*` |
| `clangd.json` | `templates/clangd.json.tpl` | `paths.workspace_root/clangd_file/build_dir/main_file` |
| `codegraph.json` | `templates/codegraph.json.tpl` | `paths.workspace_root` |
| `toolchain.json` | 渲染器直接构造 | 工程层合并值 |

模板中的 `{@token}` 由渲染器替换；`{mode}` / `{adapter}` / `{config.*}` **不属渲染器**，保留给 `verify.py` 在运行时展开。

### 构建就绪与能力预检元数据

`config/defaults.json` 的能力可声明以下字段，`toolchain.schema.json` 定义其形状：

| 字段 | 含义 |
|---|---|
| `requiresBuildDefinitions: true` | 执行该能力要求构建静态前置条件就绪；`build`、`clangd`、`verify`、启用后的 `dma_layout` 使用它，`codegraph` 保持独立 |
| `requiredArtifacts: ["elf"\|"map"\|"hex"]` | 执行该能力前必须存在且为普通文件的产物；`flash` 要求 `hex`，`rtt` 要求 `elf`，`memory` 要求 `elf` 与 `map` |

`toolchain_route.py` 从 `configs.build` 读取渲染后的 `build.json`，以其中的 `paths.cmake_lists` 和 `paths.project_root` 检查：

- `CMakeLists.txt`、`CMakePresets.json` 存在且为合法文件；
- `cmake.presets` 为各模式映射的 configure/build preset 均存在且未隐藏；
- configure preset 可展开继承；显式引用的 `toolchainFile` / `CMAKE_TOOLCHAIN_FILE` 存在；
- `binaryDir` 可解析，首次配置前目录不存在只给 warning；若已存在但不是目录则报错。

默认 `--check` 将阻塞项写入 `blocking` 与 `errors`，存在即退出 1；JSON 顶层包含 `configured`、`configOnly`、`buildReady`、`buildCapabilities`、`blocking`。`--config-only` 保留 `blocking` 与 `buildReady` 供识别，但不把它们计入 `errors` 或退出码。`buildReady: true` 只说明可以尝试执行构建相关能力，不表示产物已存在或编译通过。

`run_tool.py` 在真正启动工具前按所选能力执行同一预检，并要求其 `requiredArtifacts` 已存在；有阻塞项时返回 1、原因以 `preflight blocked` 开头，且不启动底层脚本。`--dry-run` 仍返回 0 展示命令，同时在 `blocking` 中列出缺失项；若 `blocking` 非空，该计划尚不可执行。

## 工程清单字段

| 段 | 字段 | 含义 |
|---|---|---|
| 根 | `projectName` / `projectRoot` / `renderDir` / `python` | 项目名、工程根相对位置、渲染输出目录、Python 解释器（null = 当前） |
| `modes` | `default` / `allowed` / `presets` | 构建模式与 CMake 预设名映射 |
| `paths` | `cmakeLists` / `buildDir` / `mainFile` / `linkerScript` | 相对工程根的路径 |
| `artifacts` | 每个 mode 的 `elf` / `hex` / `map` | 相对工程根的产物路径 |
| `probe` | `backend` / `defaultAdapter` / `target` / `targetConfig` / `interfaceConfigs` / `pyocdTarget` / `probeTypes` / `gdbExecutable` / `gdbPort` / `tclPort` / `telnetPort` / `speedHz` / `adapters` | 调试后端与探针 |
| `rtt` | `addressMode` / `symbol` / `symbolTool` / `searchId` / `searchBase` / `searchSize` / `host` / `tcpPort` / `logFile` / `channels` / `capture` | RTT 控制块定位与采集通道 |
| `memory` | `regions` / `defaultProfiles` / `profiles` | 内存区域与命名读取任务 |
| `clangd` | `clangdFile`（`.clangd` 相对工程清单根）、`config`（编译标志对象） | 独立 clangd 工具；`config` 常以 `$include` 引用母版 `clangd.json#clangd` |

## `$include` 引用

大段结构（clangd 编译标志、内存 profile）用 `{"$include": "<spec>"}` 引用，避免清单臃肿：

| 前缀 | 基准 |
|---|---|
| `@asset/` | `<skill>/assets/tool/` |
| `@skill/` | skill 根目录 |
| `@project/` | 目标工程根 |
| `@render/` | 渲染输出目录 |
| 无前缀 | 相对 `project.json` 所在目录 |

支持 `#a.b.c` 取 JSON 子字段，例如：

```json
"profiles": {"$include": "@asset/memory/memory.json#profiles"}
```

示例清单用 `@asset/` 直接引用母版内的 H743 配置片段，因而开箱即用；换项目时把这些引用改成自己的 JSON 文件即可。

## 新工程接入步骤

1. `python <skill>/scripts/init_project.py --root <工程根> --profile stm32h743-example --check` 先预览；无既有清单时也只读退出 0。确认后去掉 `--check` 执行。
2. 编辑 `<工程根>/.embedded-tool/project.json`：填工程根、CMakeLists、产物名、preset、探针、端口、RTT 符号与搜索窗口、内存 profile；`clangd.clangdFile` 是 `.clangd` 相对工程清单根（即命令 `--root` 指向的目录）的路径，`codegraph` 无需额外字段。
3. `python <skill>/scripts/init_project.py --root <工程根>` 重新渲染。
4. `python <skill>/scripts/check_portability.py --root <工程根>` 查看源码内不可配置锚点，必要时按 [porting](porting.md) 处置。
5. 尚无构建定义时，可先用 `toolchain_route.py --root <工程根> --check --config-only` 验证配置层；该模式退出 0 不代表可构建。
6. 工程提供 `CMakeLists.txt`、`CMakePresets.json` 与对应工具链文件后，运行默认 `toolchain_route.py --root <工程根> --check`，须无 error 且 `buildReady: true`；再用 `run_tool.py --dry-run` 核对命令并确认 `blocking` 为空。母版不提供这些构建文件。

## 版本控制

`project.json` 只含相对路径，可提交。其余 8 份渲染产物含**本机绝对路径**，视为生成物：加入 `.gitignore`，换机器或迁移工程后重新渲染。不要手工编辑渲染产物，改清单后重新生成。

## 工具版本同步

工程若保留自己的 `tool/`，用 `sync_tools.py` 检查漂移：

```bash
python <skill>/scripts/sync_tools.py --from-project <工程根> --check   # 工程 -> 母版
python <skill>/scripts/sync_tools.py --to-project   <工程根> --check   # 母版 -> 工程
python <skill>/scripts/sync_tools.py --from-project <工程根> --apply   # 确认后执行
```

默认只报告；`--apply` 才写文件。始终排除 `__pycache__` 与 `*.pyc`。
