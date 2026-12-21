# 固件内存读取工具（memory.py）

`tool/memory/memory.py` 是**唯一实现文件**（约 6900 行），解析 ELF/DWARF、GNU ld MAP
和链接脚本内存区，查询固件地址布局，并通过 OpenOCD 或 pyOCD 读取目标上的变量、
原始内存地址、外设寄存器和 Cortex-M CPU 寄存器。支持两种读取模式：halt 快照
（默认）与不 halt 持续读取（`running`）。CLI 只保留命令、`--config`、`--profile`
和 `--help`，所有可调参数来自 JSON 配置。

原先的 `memory_image.py` / `memory_gdb.py` / `memory_target.py` / `memory_pyocd.py`
已合并进本文件；同目录保留的同名文件只是兼容入口，不是第二份实现。

## 单文件结构与兼容入口

`memory.py` 按下列顺序合并，文件内以「合并段」分隔注释标注：

| 合并段 | 原模块 | 职责 |
|---|---|---|
| `memory_image` | `memory_image.py` | ELF/DWARF、MAP、链接脚本离线解析 |
| `memory_gdb` | `memory_gdb.py` | GDB/MI2 与受限变量路径解析 |
| `memory_pyocd` | `memory_pyocd.py` | pyOCD worker（独立进程 RPC） |
| `memory_target` | `memory_target.py` | OpenOCD/pyOCD 会话与读取编排 |
| `CLI / 配置 / dispatch` | `memory.py` | CLI、配置校验、profile 展开 |

保留的四个兼容入口：

| 文件 | 形态 | 原因 |
|---|---|---|
| `memory_image.py` / `memory_target.py` / `memory_gdb.py` | `sys.modules` 别名，指向 `memory` 模块本身 | `import memory_image`、`from memory_gdb import (...)`、`mock.patch.object(memory_target, ...)` 继续生效；patch 必须打在同一模块对象上才不会失效 |
| `memory_pyocd.py` | 作为脚本运行时进入 worker 主循环；被 import 时转为别名 | `WORKER_PATH` 硬编码指向它，且必须由 `backends.pyocd.pythonExecutable` 选中的解释器独立启动；被 import 时不能阻塞读 stdin |

两个约束：

- pyOCD worker 的解释器不保证安装 `pyelftools` / `pygdbmi`，因此这两个依赖在
  `memory.py` 顶层以 `try/except ImportError` 惰性置为 `None`；worker 路径只依赖
  标准库与 pyOCD。实测在 Python 3.13（两者均未安装）下 `python memory_pyocd.py`
  可正常启动并响应 JSON Lines RPC。
- 单文件也能用 `python tool/memory/memory.py --pyocd-worker` 自举 worker；但
  生产路径仍走 `memory_pyocd.py`，以兼容既有 `WORKER_PATH` 与外部调用。

旧 CLI 子命令、`--config` / `--profile`、JSON 配置格式与 profile 名称均未改变。

## 安装

```bash
python -m pip install -r tool/memory/requirements-memory.txt
```

- 必需：`pyelftools==0.32`（Public domain）、`pygdbmi==0.11.0.0`（MIT）。
- 可选：`pyocd==0.44.1`，仅在 `connection.backend = "pyocd"` 时需要。必须安装到
  `backends.pyocd.pythonExecutable` 选中的解释器；该字段为 `null` 时即当前
  `sys.executable`。工具只在该解释器内检查 `import pyocd`，不读取主进程解释器的包。
- 调试工具：OpenOCD（已验证 0.12.0+）、`arm-none-eabi-gdb`（已验证 15.2，无 Python
  支持也不影响本工具）。

## 快速开始

```bash
python tool/memory/memory.py image
python tool/memory/memory.py regions
python tool/memory/memory.py symbols
python tool/memory/memory.py resolve
python tool/memory/memory.py read --profile scht16t_counter
python tool/memory/memory.py read --profile uart_dma_window
python tool/memory/memory.py read --profile cpuid
python tool/memory/memory.py cpu-regs
python tool/memory/memory.py target-info
python tool/memory/memory.py batch --profile daily_diagnostics
python tool/memory/memory.py watch --profile runtime_watch
python tool/memory/memory.py watch --profile runtime_stream_watch   # 不 halt 持续读取（Ctrl+C 结束）
python tool/memory/memory.py read --profile dtcm_word                # 单次运行中读取
python tool/memory/memory.py read --config tool/memory/memory.local.json --profile scht16t_counter
```

默认配置固定为脚本目录下的 `tool/memory/memory.json`，不随调用工作目录变化。`--config`
选择另一份**完整** JSON，替换默认文件；首版不提供继承或多文件合并。

切换后端只需改 `connection.backend` 与 `backends.pyocd.pythonExecutable`：pyOCD
必须装在后者指向的解释器里（本机为 Python 3.12），与主进程解释器无关。

## 配置分组

| 分组 | 职责 |
|---|---|
| `firmware` | Debug/Release 模式、ELF、MAP、链接脚本和布局降级策略 |
| `memoryRegions` | 用户补充的 RAM/Flash/MMIO 地址区域 |
| `connection` | 当前 backend（openocd/pyocd）和 adapter（stlink/cmsis-dap） |
| `probes` | 两类探针的 UID、SWD 速度和 transport |
| `backends` | OpenOCD/pyOCD 各自的 target、工具位置、接口映射和端口 |
| `gdb` | GDB 可执行文件和端口 |
| `session` | haltPolicy、超时、单次读取上限和批量上限 |
| `output` | `json`（默认）或 `text` |
| `defaults.profiles` | 每个命令未指定 `--profile` 时使用的任务 |
| `profiles` | 符号查询、解析、变量/地址读取、寄存器读取和批量任务 |

### firmware

```json
"firmware": {
  "mode": "Debug",
  "modes": {
    "Debug": {"elf": "build/Debug/STM32H743.elf", "map": "build/Debug/STM32H743.map"},
    "Release": {"elf": "build/Release/STM32H743.elf", "map": "build/Release/STM32H743.map"}
  },
  "linkerScript": "STM32H743xx_FLASH.ld",
  "allowPartialImage": false
}
```

`projectRoot` 相对配置文件父目录解析；固件路径、链接脚本和 `searchPaths` 相对
`projectRoot`。`allowPartialImage=true` 时 MAP/链接脚本缺失可降级为仅 ELF 能力；
ELF/MAP 已确认冲突始终返回 `image_mismatch`。

### connection / probes / backends

| backend | adapter | 选择 |
|---|---|---|
| OpenOCD | stlink | `interface/stlink.cfg` + `target/stm32h7x.cfg` |
| OpenOCD | cmsis-dap | `interface/cmsis-dap.cfg` + `target/stm32h7x.cfg` |
| pyOCD | stlink | probe plugin `stlink` + target `stm32h743xx` |
| pyOCD | cmsis-dap | probe plugin `cmsisdap` + target `stm32h743xx` |

`probes[adapter].uid` 是探针原始 ID：OpenOCD 传 `adapter serial`，pyOCD 传
`unique_id`。多探针时必须显式指定。`transport` 首版只接受 `swd`。

速度统一使用整数 `speedHz`。OpenOCD 要求能被 1000 整除，工具换算为 kHz；pyOCD
保持 Hz。

`backends.openocd` 的端口与状态选项：

```json
{
  "tclPort": 6666,
  "telnetPort": 4444,
  "assumeRunningAfterInit": true
}
```

`tclPort`/`telnetPort` 不能与 `gdb.port` 或彼此重复。Tcl RPC 不可用时自动回退
telnet（见下文）。`assumeRunningAfterInit` 决定如何解释 OpenOCD init 造成的 halt。

### session

```json
"session": {
  "haltPolicy": "snapshot",
  "readMode": "halt",
  "startupTimeoutMs": 10000,
  "commandTimeoutMs": 10000,
  "cleanupTimeoutMs": 3000,
  "maxReadBytes": 4096,
  "maxBatchRequests": 256
}
```

- `haltPolicy`（`snapshot` / `always`）：只管**读取结束后**是否恢复运行状态。
  - `snapshot`：连接后记录原始状态；目标 running 时 halt 读取，结束后仅当本会话
    发起的 halt 才恢复 running。原已 halted 保持 halted。
  - `always`：读取后保留 halted。
  - 无法确认原始状态返回 `initial_state_unknown`；halt 归属或恢复前状态改变时返回
    `halt_owner_unknown` / `state_restore_failed`，不盲目 resume。
- `readMode`（`halt` / `running`，默认 `halt`）：管**读取时**是否停止 CPU，作用于
  `read`、`batch`、`cpu-regs`、`target-info`。
  - `halt`：既有行为 —— 读取前 halt，结束后按 `haltPolicy` 恢复。
  - `running`：**不 halt**。先撤销 OpenOCD `init` 附着造成的 halt（`resume`），
    在 CPU 运行中直接读内存，结束仍保持 running。详见「不 halt 持续读取」一节。
  - `read` / `batch` profile 可用同名字段 `readMode` 覆盖全局默认值；
    `watch` 不受此字段影响，由 `haltMode` 决定。
  - `readMode="running"` 或 `haltMode="running"` 与 `haltPolicy="always"` 语义冲突，
    配置加载阶段即返回 `config_contract`。
- `cpu-regs` 在 `running` 模式下返回 `cpu_regs_requires_halt`：GDB attach 会停止内核，
  且运行中寄存器值无稳定语义。`batch` 中的 `cpu-regs` 子项会记为 partial 失败。

### memoryRegions

```json
"memoryRegions": [
  {"name": "extSdram", "start": "0xC0000000", "size": 8388608, "kind": "ram"}
]
```

`start` 接受 32 位非负整数或 `0x` 字符串，`size` 为正整数字节数，`kind` 只允许
`ram`/`flash`/`mmio`。名称唯一，`start+size` 不得溢出，不得与 linker/MAP 区域、
内置 MMIO 区域（`0x40000000-0x5FFFFFFF`、`0xE0000000-0xE00FFFFF`）或其他自定义
区域重叠。此配置只增加地址分类，外部存储控制器初始化由固件负责。

## 具名 profile 与默认值

```json
"defaults": {
  "profiles": {
    "image": "image_summary",
    "regions": "region_summary",
    "symbols": "uart_symbols",
    "resolve": "uart_diag_location",
    "read": "scht16t_counter",
    "cpu-regs": "core_registers",
    "target-info": "target_status",
    "batch": "daily_diagnostics"
  }
}
```

`--profile` 优先于 `defaults.profiles[command]`。任务 `action` 必须与命令一致；
缺失默认任务或 action 不匹配直接报配置错误，不会自动选择第一个任务。

profile 形状：

| action | 字段 |
|---|---|
| `image`/`regions`/`cpu-regs`/`target-info` | 仅 `action` |
| `symbols` | `pattern`（正则） |
| `resolve` | `name`，可选 `source`、`frame` |
| `read` | `kind`（`variable`/`memory`）、`width`/`count`、`allowMmio`；variable 用 `name`，memory 用 `address`；可选 `readMode` 覆盖 `session.readMode` |
| `watch` | `intervalMs`、`samples`；可选 `durationMs`、`maxSamples`、`haltMode`、`format`、`csvPath`、`changeOnly` |
| `batch` | `requests`：read/cpu-regs 任务名数组，不能嵌套 batch；可选 `readMode` 覆盖 `session.readMode` |

`read.kind="variable"` 与 `address` 互斥；`kind="memory"` 不接受 `name`/`source`/`frame`。
省略 `allowMmio` 视为 false，权限仅作用于单个 read 任务，batch 不会增加或覆盖。

## 变量路径语法

只允许：标识符、`.` 成员、`->` 成员、非负整数常量下标 `[N]`、括号分组和 unary `*`。
函数调用、赋值、`++`/`--`、逗号表达式、cast、算术/逻辑运算、字符串/浮点和负下标在
打开探针前即被拒绝。

```json
{"action": "read", "kind": "variable", "name": "scht16t.counter"}
{"action": "resolve", "name": "comRxDiag[0]"}
```

全局/static 变量先解析根地址，再按 DWARF 类型逐级计算成员/数组偏移。遇到指针时，
先分类指针本身的存储地址，经原生后端读取指针值，再分类指向地址后继续；MMIO 或
未知区域在任何指针读取前应用 `allowMmio` 策略。指针链中的每一级读取都通过同一
原生会话完成。`source` 用于同名 static 消歧，`frame` 用于局部变量/当前 PC 作用域。

## 实时监控（watch）

`watch` 在一个会话内周期读取一组变量或地址，逐条输出并以变化标记高亮。
它复用 `read` 的全部语义（DWARF 指针链、MMIO 策略、区域分类），只是把单次读取
包进采样循环。

```json
"runtime_watch": {
  "action": "watch",
  "intervalMs": 500,
  "maxSamples": 20,
  "haltMode": "perSample",
  "format": "table",
  "samples": [
    {"kind": "variable", "label": "counter", "name": "scht16t.counter"},
    {"kind": "memory", "label": "dmaBuf", "address": "0x300224C0", "width": 32, "count": 4}
  ]
}
```

不 halt 持续读取的配置（`memory.json` 已内置 `runtime_stream_watch`）：

```json
"runtime_stream_watch": {
  "action": "watch",
  "intervalMs": 100,
  "maxSamples": 0,
  "haltMode": "running",
  "format": "jsonl",
  "samples": [
    {"kind": "memory", "label": "dtcm0", "address": "0x20000000", "width": 32, "count": 4}
  ]
}
```

`maxSamples: 0` 且不设 `durationMs` 表示一直采样，Ctrl+C 走与正常结束相同的收尾路径。

| 字段 | 含义 |
|---|---|
| `intervalMs` | 采样间隔，最小 50 ms；按绝对时基对齐，避免累计漂移 |
| `durationMs` | 总时长，缺省或 0 表示不限 |
| `maxSamples` | 最大采样次数，缺省或 0 表示不限；与 `durationMs` 先到者为准 |
| `haltMode` | `perSample`（默认）、`hold`、`running`（不 halt 持续读取）、`none`（兼容模式），见下 |
| `format` | `table`（默认）、`csv`、`jsonl` |
| `csvPath` | 提供时强制 CSV 写文件，stdout 只留 summary |
| `changeOnly` | 只输出数值变化的行；第 0 行总是输出 |
| `samples[].label` | 输出列名，同一次 watch 内必须唯一 |
| `samples[].kind` | `variable` 用 `name`；`memory` 用 `address`+`width`+`count` |

### 采样策略与侵入性

历史记录曾认为「目标运行中经 ST-Link 读 AXI SRAM / D2 SRAM 会失败」。
2026-12-02 16:40 在同一硬件、探针与会话正常时复测推翻该结论：`running` 模式下
DTCM（`0x20000000`）、AXI SRAM（`0x2401AE92`）、D2 SRAM（`0x300224C0`）均可
稳定连续读取（10~15 轮、`sampleErrors=0`）。此前的失败更可能与 ST-Link 会话
失联/异常有关，而非「运行中不可读」的物理限制。剩余约束是 D-cache 一致性、
读数撕裂与调试总线争用（见下），不是区域不可达。

| haltMode | 行为 | 适用 |
|---|---|---|
| `perSample` | 每轮采样前 halt，读完 resume | 默认；读数一致，代价是每轮打断内核几十毫秒 |
| `hold` | 整个监控期间保持 halt | 抓故障现场；固件在监控期间不运行 |
| `running` | **不 halt 持续读取**：attach 后若为 halted 才撤销，全程不 halt | 推荐；CPU 一直跑，连续观测 DTCM / AXI SRAM / D2 SRAM |
| `none` | 兼容模式，不主动 halt | 目标已 stopped 时保持停止，见下 |

#### 不 halt 持续读取（`haltMode="running"`）

OpenOCD 的 `init`/`examine` **在部分连接路径下**会把目标 halt（带 `reset halt`、
冷复位后首次 attach 等），`assumeRunningAfterInit` 只是把 `beforeAttach` 记为
「假定原本 running」。热连接到已运行目标时可能仍是 running：2026-12-02 实测
`afterAttach=running`、`initHaltUndone=false`，无需撤销。**旧版 `none` 模式既不
撤销 init halt、也不在收尾 resume**，在确实发生 halt 的路径下是在读一个静止内核
—— 数值自然不变，CPU 也被留在 halted。`running` 模式（以及修正后的 `none`）对
两种情况都做正确处理：

1. attach 后若为 halted，先 `resume()` 撤销附着 halt（记
   `targetState.initHaltUndone=true`）；已 running 则不动（记 `false`）。`none`
   仅在确认是 init 副作用时才撤销，外部调试器持有的 halt 保持不变并标
   `runningRead=false`。
2. 整个采样循环**一次 `halt` 都不发**，读数期间 CPU 持续运行。
3. 结束不做 halt→resume，保持 running（`restoreRequested="running"`）。

单次 `read` / `batch` 的等价开关是 `session.readMode="running"`（或在 profile 里
写 `readMode`），行为同上；`watch` 只看 `haltMode`。

**硬件实测（STM32H743 + ST-Link，2026-12-02）**：`running` 模式下 DTCM
（`0x20000000`）、AXI SRAM（`0x2401AE92`）、D2 SRAM（`0x300224C0`）均可稳定
连续读取；DTCM 归类 `ram` / `DTCMRAM`（`DTCMRAM ORIGIN=0x20000000,
LENGTH=128K`）。`memory.json` 的 `runtime_stream_watch` 与 `dtcm_word` 仍以
DTCM 为默认落点，理由是 DTCM 不经 D-cache、DMA 不可访问，读数最不易受缓存
一致性影响，而**不是**「其它区域运行中不可读」。用 `variable` kind 时首次
DWARF 解析约 600 ms，会拉长首轮 `tMs`；改用裸地址 `memory` kind 可避免
（实测首轮 `tMs=0`、间隔稳定 203 ms）。读 AXI SRAM 失败时错误信息的
`runningReadHint` 仍会提示改放 DTCM 或退回 `perSample`，作为会话异常时的兜底。

**一致性与侵入性口径**：running 读数的 `consistency` 为
`core_running_non_atomic`，并标 `tearingRisk="concurrent_writer"` —— CPU 仍在写
内存，多字节/跨地址读数可能被并发写撕裂；调试总线访问也会与内核争用 AHB 总线，
所以「不 halt」**不等于零侵入**，只是不再有几十毫秒的整核停止窗口。DTCM 不经
D-cache，但 AXI SRAM 的 cache 一致性仍标 `cacheCoherence="unknown"`。实测 AXI
SRAM 上的运行计数器读数随采样持续递增，说明该地址能读到运行时更新值；但不代表
所有 cacheable 变量都如此，`cacheCoherence="unknown"` 口径不变。

**结果披露**：`details.runningRead`、`details.initHaltUndone`、
`context.targetState.runningRead` / `beforeSample` / `final` 可用于确认本次
采样确实没停 CPU；`cpu-regs` 在 running 下返回 `cpu_regs_requires_halt`，
resume 失败返回 `running_read_resume_failed`。

`intervalMs` 过小（接近单轮 halt+读+resume 的耗时）时，实际间隔会被拉长；
`details.actualDurationMs` 与 `requestedIntervalMs` 可用于判断是否被拖慢。
running 模式没有 halt 开销，间隔主要受 SWD 往返与采样项数量限制。

### 输出

- `table`：表头 + 每行一个采样，变化列显示 `<- label`。
- `jsonl`：每行一个 `{"type":"sample","seq","tMs","values","raw","changed","errors"}`，
  结束后再输出一个完整 summary JSON，便于管道处理。
- `csv`：`seq,tMs,<label...>,changed`，配合 `csvPath` 落盘。

单项读取失败不会终止监控：该列记 `null`、错误进入 `errors`、整体 `status=partial`。
Ctrl+C 会走与正常结束相同的收尾路径（`stopReason=interrupted`），按 `session.haltPolicy`
恢复状态后才退出。

### 非 STM32H743 目标

当前仓库主体是 STM32H743，`tool/memory/memory.json` 的变量与地址都绑定 H743 布局。
若探针连的是别的芯片（例如 STM32F103），使用 `tool/memory/memory.f103.json`：

- `firmware.linkerScript` 指向 `tool/memory/f103_layout.ld`（128 KB Flash / 20 KB SRAM），
  并省略 `map`，使区域表只来自 F103 布局；
- `backends.openocd.targetConfig` 为 `target/stm32f1x.cfg`；
- 该配置只支持**按地址**监控（无 F103 符号表），变量名解析仍指向 H743 ELF，不可用。

```bash
python tool/memory/memory.py watch --config tool/memory/memory.f103.json
python tool/memory/memory.py watch --config tool/memory/memory.f103.json --profile f103_watch_jsonl
```

## 输出契约与退出码

JSON 固定包含 `schemaVersion`、`status`、`action`、`summary`、`context`、`details`、
`errors`、`primaryError`、`cleanupErrors`。`context` 记录配置绝对路径、profile、
backend/adapter/target、速度、固件身份、`readMode` 和 `targetState`
（`beforeAttach`/`afterAttach`/`beforeRead`/`beforeSample`/`afterDetach`/`final`/
`haltOwner`/`readMode`/`runningRead`/`initHaltUndone`/`restoreRequested`/
`restoreSucceeded`）。`output.format="json"` 时 stdout 只包含结果，
日志走 stderr。

| 退出码 | 含义 |
|---|---|
| 0 | 成功 |
| 2 | 参数/配置错误 |
| 3 | 镜像错误（缺失、布局冲突） |
| 4 | backend/probe 错误（端口占用、工具缺失、探针不可用） |
| 5 | 读取失败或 partial |
| 6 | 状态恢复/清理失败 |

数值地址输出为十六进制字符串，大小/长度为整数，`rawBytes` 为 hex string，
`typedValue` 保留 JSON 类型。单项批量失败保留其他项结果，`status=partial` 并返回
非零退出码；目标恢复失败使整体 `status=error`，原读数仍保留。
running 模式新增 `cpu_regs_requires_halt`、`running_read_resume_failed`、
`running_read_state_unknown`（按读取失败返回 5）；`readMode`/`haltMode` 与
`haltPolicy=always` 互斥返回 `config_contract`（返回 2）。

## MMIO 语义

MMIO 读取必须显式设置 `allowMmio=true`，且只允许 8/16/32 位、自然对齐和已确认范围。
结果区分 `requestedWidth`、`transfers`、`backendPrimitive` 与
`busSemantics="best_effort"`。读出已知寄存器值只证明结果一致；物理总线宽度/次数需
独立的总线观测证据，无观测条件时标为 `unverified`。读清除/FIFO 等副作用语义未知，
由寄存器手册决定。

## 一致性与缓存限制

- CPU halt 期间 DMA/外设可能继续变化，读数为 `consistency=core_halted_non_atomic`。
- `readMode="running"` / `haltMode="running"` 时 CPU 未停止，读数标
  `consistency=core_running_non_atomic` 与 `tearingRisk=concurrent_writer`；
  多字节/跨地址读数可能被并发写撕裂，调试总线访问仍与内核争用 AHB 总线，
  因此不 halt 不等于零侵入。
- H743 D-cache 中的数据可能与调试总线读取不同，输出 `cacheCoherence="unknown"`；
  工具不做 cache clean/invalidate。
- 64 位值由两个 32 位访问组合，标记 `nonAtomic=true`。
- 异步硬件停止与调试请求之间仍存在无法完全排除的竞态，不能声称全系统原子恢复。

## 后端行为披露

OpenOCD 的 `init`/examine 会执行 vendor cfg 的 DBGMCU 时钟、低功耗调试、watchdog
freeze 和 trace funnel 配置；工具覆盖 `gdb-attach`/`gdb-detach`/`gdb-end` 事件，使
恢复由会话拥有。pyOCD 以 `connect_mode=attach` 打开，打开后立即读取状态；受控 GDB
server 只读 RAM/Flash、拒绝写和断点、detach 后不自动 resume，并在创建前后保存/恢复
vector-catch。两个后端的 `attachEffects` 随结果返回，不能宣称目标完全零写入。

## 能力与验证状态

| backend | adapter | implemented | hardwareValidated |
|---|---|---|---|
| OpenOCD | ST-Link | 是 | 是（2026-11-23，STLink V2J43S7 / STM32H743XIH6） |
| OpenOCD | CMSIS-DAP | 是 | 否（not_tested） |
| pyOCD | ST-Link | 是 | 是（2026-11-23，pyOCD 0.44.1 / STM32H743XIH6） |
| pyOCD | CMSIS-DAP | 是 | 否（not_tested） |

已验收命令：`target-info`、`read`（DWARF 变量、原始 RAM、MMIO CPUID）、`cpu-regs`
（72 个寄存器）、`batch`（3 项）。两个后端对 `0xE000ED00`（CPUID `0x41F1C271`）和
`0x300224C0` 的 32 字节读数逐字节一致；OpenOCD 的 PC/SP/LR 与原生 GDB 一致。

`readMode="running"` / `haltMode="running"` 已通过 25 项离线单元测试（撤销 init
halt、全程无 halt、状态披露、resume 失败中止、读失败 DTCM 提示、默认 halt 回归），
并于 2026-12-02 16:40 在 STM32H743 + ST-Link 上完成硬件验收：单次 `read`
（DTCM）、15 轮 × 200 ms `watch`（DTCM 4 字 + DWT CYCCNT）、AXI/D2 SRAM
10 轮 `watch`、CLI `watch --profile runtime_stream_watch`（100 ms × 16 轮 /
1.5 s）全部 `status=ok`、`sampleErrors=0`，`beforeAttach`/`beforeSample`/`final`
均为 `running`、`haltOwner=none`、`runningRead=true`。DWT CYCCNT 每 200 ms 递增
约 93–102 M 周期（≈478 MHz，与 480 MHz DWT 吻合），独立证明 CPU 全程未被
halt。对照 `perSample`：每轮 halt 使 CYCCNT 增量从 96.8 M 衰减至 76.4 M、
采样间隔由 203 ms 拉长至 234 ms。撕裂未做逐事件判定（DTCM 首字每轮变化，
属并发写正常表现）；`cacheCoherence="unknown"` 口径不变。

### OpenOCD Tcl RPC 与 telnet 后备

部分 OpenOCD 构建（已确认 xPack `0.12.0+dev-01850` win32）会接受 `tcl_port` 连接
但立即丢弃且不返回任何字节。工具在 `open()` 时先探测 Tcl RPC（发送 `echo` 探针），
无响应则自动改用 `telnetPort`（默认 4444）的 Jim Tcl 通道，并在 `attachEffects`
写入 `tcl-rpc-fallback` 事件如实披露。telnet 通道会混入 Info/Warn 日志，工具按行
过滤并在每次命令前清空残留，避免污染读数。

### OpenOCD init 的 halt 语义

在带 `reset halt`、冷复位后首次 attach 等路径下，OpenOCD 的 `init`/examine
会把目标 halt；热连接到已运行目标时可能保持 running（2026-12-02 实测
`afterAttach=running`、`initHaltUndone=false`），且无法在连上之前获知真实前态。
配置 `backends.openocd.assumeRunningAfterInit`（默认 `true`）表示把 init 后的
halted 解释为本次附着造成的 halt：`targetState.beforeAttach` 标记
`{"state":"running","assumed":true,"reason":"openocd_init_halts_target"}`，
会话结束时恢复 running；若 attach 后已是 running，则不撤销、保持原状。若目标
本来就在调试中 halt，应设为 `false`，此时记录 `haltOwner=external` 并保持 halted。

pyOCD 的 GDBServer 适配固定针对 0.44.1：已处理 `read_memory` 无 `count` 参数、
`vector_catch` 不接受 `preserve`、单核目标的 `selected_core` 缺 `.ap` 三处版本差异；
其他 pyOCD 版本需重新通过能力测试。

## 测试

```bash
python -m unittest discover -s tool/memory/tests -p 'test_memory*.py' -v
```

当前共 243 项，全部不连接硬件、不联网。其中 25 项覆盖不 halt 持续读取
（`RunningConfigTests` / `RunningReadTests` / `RunningWatchTests`）：撤销 init halt、
全程无 halt、状态披露、resume 失败中止、读失败 DTCM 提示、默认 halt 行为回归。
Debug/Release 的离线 `image`/`regions`/`symbols`/`resolve` 可与 `readelf`/`nm`
交叉核对；`watch` 的采样循环、变化检测、中断恢复由 FakeSession 覆盖，真实读数
已于 2026-12-02 在硬件上验收（见上节）。`test_resolve_struct_array_and_mmio`
改为断言解析地址落在 AXI SRAM 区间而非硬编码地址，避免固件重编译后符号漂移
导致测试失效。合并为单文件后 5 个测试文件与 243 项用例均**零改动通过**：
兼容入口的别名语义由 `DispatchTests` 的 `sys.modules` 注入与
`mock.patch.object(memory_target, ...)` 用例覆盖，worker 入口的「被 import 不
阻塞」由 `PyocdClientTests` 覆盖。
