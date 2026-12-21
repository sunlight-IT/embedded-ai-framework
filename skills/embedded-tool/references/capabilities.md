# 自带工具能力契约

能力是 `run_tool.py` 的第一个位置参数，也是 `config/defaults.json` 里 `capabilities` 的键。所有命令的工作目录都是 `<skill>/assets/tool/`；`<render>` 表示 `<工程>/.embedded-tool/`。本节给出**可直接使用的 CLI 契约**，供 AI 在没有工程先验时调用工具。

## 通用调用形式

```bash
python <skill>/scripts/run_tool.py <能力> --root <工程根> --dry-run
python <skill>/scripts/run_tool.py <能力> --root <工程根> --set mode=Release
python <skill>/scripts/run_tool.py <能力> --root <工程根> --timeout 10
python <skill>/scripts/run_tool.py <能力> --root <工程根> --json
```

`--set KEY=VALUE` 覆盖渲染值（如 `mode`、`adapter`、`port`、`channel`、`log`、`subcommand`）。`--dry-run` 只展开命令。`--json` 输出结构化判读结果。

现有能力：`build` / `clangd` / `codegraph` / `flash` / `verify` / `rtt` / `memory`（`dma_layout` 默认禁用）。

## build — 构建

```bash
python build/build.py all --mode Debug --config <render>/build.json
```

- 子命令：`configure` / `build` / `clean` / `rebuild` / `all` / `help`。索引类工具已剥离为独立能力，见下两节。
- `--mode` 接受 `Debug|Release|debug|release`（内部 `capitalize()`）。
- 内部执行 `cmake --preset <preset>` 与 `cmake --build --preset <preset>`，工作目录为配置里的 `project_root`。
- 成功：退出码 0。产物 `<工程>/build/<mode>/*.elf|*.hex|*.map|*.bin`。
- 失败首查：工程是否提供 `CMakePresets.json` 与工具链文件；`cmake` / `arm-none-eabi-gcc` 是否在 PATH。

## clangd — 编译数据库与 `.clangd`（独立能力）

```bash
python <skill>/scripts/run_tool.py clangd --root <工程根> --set subcommand=setup
python <skill>/scripts/run_tool.py clangd --root <工程根> --set subcommand=check
```

- 子命令：`setup` / `check` / `help`；失败退出码 2 表示配置或工具错误。
- `setup` 按 `clangd.json` 的 `paths.clangd_file` 写出 `.clangd`，`CompilationDatabase` 由 `paths.build_dir` 与 `.clangd` 所在目录**相对推导**，不再硬编码 `build/<preset>`。内容已是最新时不覆盖。
- `check` 用 `clangd --check <main_file>` 加 `--compile-commands-dir`，**忽略 clangd 自身返回码，绝不能当构建门禁**。
- 依赖 `clangd` 在 PATH（可选依赖，`appliesTo: ["clangd"]`）。

## codegraph — 代码索引（独立能力）

```bash
python <skill>/scripts/run_tool.py codegraph --root <工程根> --set subcommand=init
python <skill>/scripts/run_tool.py codegraph --root <工程根> --set subcommand=status
python <skill>/scripts/run_tool.py codegraph --root <工程根> --set subcommand=sync
```

- 子命令：`init` / `status` / `files` / `sync` / `help`；默认 `status`。
- 工作目录与 `.codegraph` 位置取 `codegraph.json` 的 `paths.workspace_root`（工程清单根，可与 `projectRoot` 不同）。
- 依赖 `codegraph` 在 PATH（可选依赖，`appliesTo: ["codegraph"]`）。

## flash — 烧录

```bash
python flash/flash.py --mode Debug --adapter stlink --config <render>/flash.json
```

- `--mode` 只接受 `Debug|Release`；`--adapter` 取配置 `adapters` 中的键；`--file` 可显式指定 HEX。
- 通过 OpenOCD 执行 `program ... verify reset exit`。
- 成功：退出码 0 **且** stdout 同时含 `Verified OK` 与 `Resetting Target`。零退出码单独不构成成功。
- 失败首查：OpenOCD 与探针连接、HEX 是否存在、cfg 名是否能在 OpenOCD scripts 路径解析。

## verify — 串联流程

```bash
python verify.py --mode Debug --adapter stlink --config <render>/verify.json --dry-run
python verify.py --mode Debug --adapter stlink --config <render>/verify.json
```

- 阶段由渲染后的 `verify.json` 定义：build → flash → rtt；`--dma-layout` 可加入可选阶段（母版模板已移除该阶段，因其为单芯片专用）。
- 所有子进程 `cwd` 为 `paths.tool_root`（母版绝对路径），阶段脚本与配置相对该目录。
- 成功：`Workflow finished`。
- **长驻**：最后一阶段是 RTT 采集，需人工停止；`verify.py` 未捕获 KeyboardInterrupt，不作为无人值守阶段。
- 先跑 `--dry-run` 确认阶段命令，再决定分步执行还是整体执行。

## rtt — 日志采集

```bash
python rtt/rtt.py start --mode Debug --adapter stlink --config <render>/rtt.json
```

- `--port` 必须同时给 `--channel`（配置启用多个通道时否则报冲突）。
- 控制块定位优先用 ELF 符号 `_SEGGER_RTT`；`search_base` / `search_size` 是回退扫描窗口，必须与当前固件一致。
- 成功：`Listening on port`。
- 日志以 `ab` 追加写，长期运行会累积大文件；离线解码用 `--last` 限定窗口。
- Ctrl+C 是正常结束并记为成功（退出码 0），不是失败。

## memory — 在线内存读取

```bash
python memory/memory.py read --config <render>/memory.json
python memory/memory.py symbols --config <render>/memory.json
```

- 位置子命令见工具内 `COMMANDS`；常用 `image` / `regions` / `symbols` / `resolve` / `read` / `cpu-regs` / `target-info` / `batch` / `watch`。
- **没有 `--mode`**；`--config` 是整份替换；`--profile NAME` 选择命名任务。
- 退出码语义：0 成功；2 配置错误；3 镜像错误；4 连接错误；5 目标错误；6 超时。
- 符号地址必须从与当前运行镜像一致的 ELF/MAP 解析，禁止复用旧 `.map`。
- `running` 读模式须标注 `nonAtomic`；源码内的适配器/后端白名单见 [porting](porting.md)。

## dma_layout — 产物布局检查（默认禁用）

```bash
python build/check_dma_layout.py --mode Debug
```

- 硬编码单芯片的非缓存 SRAM 窗口与 DMA 符号名，换项目必然失效。
- `config/defaults.json` 中 `enabled: false`；启用前必须按 [porting](porting.md) 替换常量。

## 判读规则

`run_tool.py` 对每个能力统一执行三重判据：

1. 退出码 ∈ `successExitCodes`；
2. `successMarkers` 全部出现在合并输出中；
3. `failureMarkers` 均未出现。

三者同时满足才判成功。退出码 0 但标记缺失 → 返回 2 并列出 `markerMisses`。长驻能力默认拒绝启动，须 `--timeout SECONDS` 或 `--yes-long-running`；超时结束记为预期终止（退出码 124），须结合输出尾段判断采集是否有效。

`--json` 结果含 `command`、`cwd`、`exitCode`、`success`、`markerMisses`、`failureHits`、`reason`、`outputTail`（末 40 行）、`durationMs`、`exitCodeMeanings`。
