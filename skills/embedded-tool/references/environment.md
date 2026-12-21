# 环境与依赖

工具母版位于 skill 的 `assets/tool/`，不加载进上下文、直接执行。依赖按**能力**绑定（`appliesTo`），缺失的必需依赖只禁用对应能力，并在路由自检中报出修复命令。

## 依赖类别

| 类别 | 典型项 | 绑定能力 | 必需性 |
|---|---|---|---|
| 构建工具 | `cmake` | build / verify | 必需 |
| ARM 工具链 | `arm-none-eabi-gcc`、`arm-none-eabi-nm`、`arm-none-eabi-gdb` | build / rtt / memory | gcc 必需；nm/gdb 视能力 |
| 调试后端 | `openocd`、`pyocd` | flash / rtt / verify / memory | openocd 必需；pyocd 可选 |
| Python 包 | `pyelftools`（`elftools`）、`pygdbmi` | memory | 必需 |
| 索引工具 | `clangd`、`codegraph` | clangd / codegraph | 可选（各自能力） |

`assets/tool/memory/requirements-memory.txt` 列出内存工具的三方包版本：`pyelftools==0.32`、`pygdbmi==0.11.0.0`、`pyocd==0.44.1`（可选）。其余 Python 工具只用标准库。

## 解释器一致性

`run_tool.py` 用 `values["python"]` 执行母版脚本，缺省为 `sys.executable`（即调用 skill 的解释器）。工程若把依赖装在另一个 venv，须在 `project.json` 里显式设置 `python` 为绝对路径；否则 `toolchain_route.py` 的 Python 包探测（在**实际执行工具的解释器**中运行 `importlib.util.find_spec`）会与运行时不一致。

`memory.py` 的 pyOCD worker 另有 `pythonExecutable`，渲染时取清单的 `python`；`verify.json` 的 `python` 同理。

## 路径与工作目录

- 所有工具配置由 `init_project.py` 渲染成**绝对路径**，因此母版可以位于任意目录，不必在目标工程下。
- 能力 `cwd` 统一为 `@toolRoot` → `<skill>/assets/tool/`；`build.py` / `flash.py` 的 `SCRIPT_DIR` 基准被绝对路径配置覆盖。
- `verify.py` 的 `paths.tool_root` 指向母版，子进程统一在该目录启动；`stages[].script` 相对该目录。

## 平台特性（Windows）

- `.cmd` / `.bat` 可执行文件在 `build.py` 中强制 `shell=True`（`os.name == "nt"` 判定）。
- HEX 路径在 `flash.py` 中把反斜杠转为正斜杠后传给 OpenOCD。
- RTT 日志可能含 ANSI 转义序列；采集脚本在 Windows 上做 ANSI 使能处理。
- xPack OpenOCD 的 Tcl RPC 不通时，内存工具回退到 telnet 通道。
- 目录软链在 Windows 无权限时用目录联接（Junction）；本 skill 的 `.workbuddy/skills/embedded-tool` 即为 Junction，指向 `.agents/skills/embedded-tool`。

## 端口

GDB 3333、OpenOCD TCL 6666 / telnet 4444、RTT TCP 9091 / 9093 均为**示例默认值**，全部来自 `project.json`，不是硬编码契约。多工程并行时先确认端口未被占用，并在清单中改值。

## 环境探测失败时

路由自检输出 `MISS` 与 `hint`。不要降级硬跑：按提示安装依赖或设置 `python`，再重跑自检。工程既有主机测试若因缺 `pyelftools` / `pygdbmi` 失败，属环境状态，不是 skill 缺陷，报告中需如实区分。
