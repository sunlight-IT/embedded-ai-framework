# 换项目 / 换芯片适配指南

本 skill 自带工具母版。适配分两类：**配置驱动**（改 `project.json` 即可）与**源码锚点**（编译进 Python，必须改代码或替换实现）。先用 `check_portability.py` 生成当前母版的锚点报告，再按本节处置。

```bash
python <skill>/scripts/check_portability.py --root <工程根>
python <skill>/scripts/check_portability.py --json
```

## 一、配置驱动：改 `project.json` 即可

| 差异 | 清单字段 |
|---|---|
| 工程位置、CMakeLists、构建目录、main.c | `paths.*` |
| ELF / HEX / MAP 文件名与目录 | `artifacts.<mode>.*` |
| 构建模式名与 CMake 预设名 | `modes.default` / `modes.allowed` / `modes.presets` |
| clangd 编译标志（`-mcpu`、`-mfpu`、宏定义）与 `.clangd` 位置 | `clangd.config` / `clangd.clangdFile` |
| 调试后端、默认探针、目标 cfg、接口 cfg、pyOCD target | `probe.backend` / `defaultAdapter` / `targetConfig` / `interfaceConfigs` / `pyocdTarget` / `probeTypes` |
| GDB / TCL / telnet 端口 | `probe.*Port` |
| 探针列表与速度、额外 OpenOCD 参数 | `probe.adapters` |
| RTT 符号名、nm 工具、搜索 ID / 基址 / 长度 | `rtt.symbol` / `symbolTool` / `searchId` / `searchBase` / `searchSize` |
| RTT TCP 端口、通道、日志文件名、捕获关键字 | `rtt.tcpPort` / `channels` / `logFile` / `capture` |
| 链接脚本、内存区域、命名读取任务 | `memory.*` 与 `paths.linkerScript` |

改完重新渲染：`init_project.py --root <工程根>`，然后先跑 `toolchain_route.py --check --config-only` 核对配置层；构建定义就绪后再跑默认 `toolchain_route.py --check`，要求 `buildReady: true`、无 error。

**外部契约**：`build.py` 的 `cmake --preset` 要求目标工程自带 `CMakePresets.json` 与 `cmake/<toolchain>.cmake`。母版不提供这两个文件，接入新工程时必须确认。

## 二、源码锚点：JSON 改不掉

以下值编译在 `assets/tool/` 的 Python 源码里。`check_portability.py` 会给出精确行号与命中数。

| 位置 | 锚点 | 处置 |
|---|---|---|
| `build/build.py` | `cfg.get("project_name", "STM32H743")` 兜底（4 处） | 清单已提供 `projectName` 时无影响；换品牌时中性化字面量 |
| `build/check_dma_layout.py` | 芯片 SRAM 窗口 `0x30020000` / `0x30000000` / `0x38000000`、14 个 DMA 符号名、`STM32H743.elf`、`parents[2]` | 整份检查器是单芯片专用；保持 `dma_layout` 禁用，或替换常量后启用 |
| `rtt/rtt.py` | `rtt_log.txt`、`default_adapter="stlink"`、`"SEGGER RTT"` 等源码默认值 | 渲染后的 `rtt.json` 已覆盖；仅作兜底，不必改 |
| `memory/memory.py` | `ADAPTERS = ("stlink","cmsis-dap")` / `BACKENDS = ("openocd","pyocd")` 白名单 | 用 J-Link / DAPLink 等新探针时放宽白名单 |
| `memory/memory.py` | 默认芯片名 `stm32h743xx`、`stm32h7x.cpu0`、`FLASH_START/END`、内置 MMIO 区间 | 配置已提供时多数不生效；非 STM32 目标需复核 |
| `memory/memory.py` | 端口兜底 3333 / 4444 | 清单已提供端口；保持即可 |
| `assets/tool/tests/*contract*.py` | `parents[2]` + `Usr/` / `cmake/` 工程契约 | **不要**在别的工程运行；替换为该工程自己的契约测试 |
| `assets/tool/memory/MEMORY_READER.md` | 大量 H743 实测记录与工程路径 | 文档层；保留通用 CLI 章节，标注实测章节为示例 |

## 三、推荐的换芯片顺序

1. 复制示例清单：`init_project.py --root <新工程> --profile stm32h743-example`。
2. 编辑清单，覆盖第一节全部字段；把 `$include` 从 `@asset/...` 换成新工程自己的 clangd 编译标志 / memory profile 文件。
3. 重新渲染并跑 `toolchain_route.py --check --config-only`，确认各能力的命令、`cwd`、产物路径都指向新工程；再补齐 `CMakeLists.txt`、`CMakePresets.json` 与工具链文件，默认 `toolchain_route.py --check` 必须 `buildReady: true`、`blocking: []`，缺失时不能宣称可构建。
4. 跑 `check_portability.py`，逐条判断第二节锚点是否影响当前任务：
   - 不用 `dma_layout` → 无需动 `check_dma_layout.py`；
   - 探针在白名单内 → 无需动 `memory.py`。
5. 确需改源码时，改完后用 `sync_tools.py --from-project/--to-project --check` 核对母版与工程副本，再 `--apply`；母版源码变更属 skill 本体，按 `SKILL.md` 维护节写入 `<skill>/CHANGELOG.md`，工程侧的偏离理由与验证方式留在该工程配置说明中。
6. 首次接入必须做一次 `run_tool.py build --dry-run` + 真实 clean Debug build；烧录/在线读取另需硬件确认。

## 四、路径基准备忘

| 配置 | 基准 |
|---|---|
| 清单 `paths.*` / `artifacts.*` | 工程根 |
| 渲染后的 `build.json` / `flash.json` / `rtt.json` / `memory.json` / `clangd.json` / `codegraph.json` | 绝对路径 |
| 母版 `build.py` / `flash.py` 内部 `SCRIPT_DIR` | 母版脚本目录，但绝对路径配置会覆盖 |
| 母版 `rtt.py` / `memory.py` / `verify.py` | 配置文件所在目录；绝对路径直通 |
| 能力 `cwd = @toolRoot` | `<skill>/assets/tool/` |

不要把 `tool/` 下原始 JSON 的 `../..` 语义套到渲染产物上：那套相对路径只在「工具位于 `<工程>/tool/`」时成立，而母版位于 skill 内。

## 五、通用 vs 专用资产

- **通用（换项目无需改）**：`verify.py` 的 token 展开编排器、`rtt.py` 的 ELF/AXF 解析与 TCP 采集、`memory.py` 的 ELF/DWARF/MAP/LD 解析与 GDB/MI2 会话、4 个 memory shim。
- **专用（必须替换或标注）**：6 份工程 JSON、`check_dma_layout.py`、`f103_layout.ld`、工程契约测试、`MEMORY_READER.md` 的实测章节、上表源码锚点。

`memory.f103.json` 是“另一颗芯片”的示例配置，展示整份替换配置的做法；其中仍残留 H743 的 ELF 名与地址，仅作格式参考，不可直接用于真实 F103 目标。
