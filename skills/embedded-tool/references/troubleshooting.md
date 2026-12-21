# 排障

按**现象**组织。先跑 `toolchain_route.py --root <工程根> --check` 区分构建就绪、配置层、依赖层、产物层；若工程尚未接入构建定义，配置阶段可用 `--check --config-only` 隔离排除构建就绪项，再查下表。所有具体路径以渲染产物与 `project.json` 为准。

| 现象 | 根因类别 | 处置 |
|---|---|---|
| 自检报 `unbound`、所有能力 disabled | 未运行 `init_project.py`，工程层缺失 | 先 `--profile` 复制示例清单并渲染，生成 `<工程>/.embedded-tool/toolchain.json` |
| 默认自检报 `buildReady: false` / `[err] build: ...` | 缺少 `CMakeLists.txt`、`CMakePresets.json`、所需 configure/build preset，或预设引用的工具链文件缺失 | 默认自检失败是真实构建阻塞；用 `--config-only` 只排查配置层，不能把配置自检通过当可构建。补齐并确认构建定义后再跑默认自检 |
| `--dry-run` 退出 0 但 `blocking` 非空 | 预检只展示计划，未满足项尚未修复 | 先消除 `blocking`；此时直接执行会被 `run_tool.py` 以 `preflight blocked` 拒绝（退出 1），不会启动底层脚本 |
| `init_project.py --check --profile <示例>` 报清单不存在 | v2.6.1 已修复：预览应在内存读取示例；若仍出现，核对实际脚本版本 | 升级 embedded-tool；预览应退出 0、`would write 8 config file(s)` 且不创建 `.embedded-tool/` |
| `missing-script` | `toolRoot` 指错，或母版 `assets/tool/` 不完整 | 核对 `toolchain.json` 的 `toolRoot`；用 `sync_tools.py --to-project --check` 检查母版完整性 |
| 配置里路径指向 skill 内部而非工程 | 手工编辑了渲染产物，或用了母版原始 JSON 的 `../..` | 改 `project.json` 后重新渲染；不要编辑渲染产物 |
| `build.py` 找不到 `CMakeLists.txt` | `paths.cmakeLists` 错，或工程缺 `CMakePresets.json` / 工具链文件 | 核对清单路径；确认工程自带 `CMakePresets.json` 与 `cmake/<toolchain>.cmake` |
| `--mode` 大小写报错 | `build.py` 接受小写，`flash.py` / `check_dma_layout.py` 只接受 `Debug\|Release` | 用 `--set mode=Release`，由路由归一化为允许值 |
| flash 退出码 0 但判失败 | `Verified OK` / `Resetting Target` 未出现 | 判据是三重：退出码 + 成功标记 + 失败标记；查 OpenOCD 输出文本是否被重定向 |
| RTT 报多通道冲突 | 给了 `--port` 未给 `--channel` | 两者成对传递，或改 `rtt.channels` |
| RTT 控制块找不到 | 复用旧 `.map` 或搜索窗口与当前固件不符 | 从与运行镜像一致的 ELF 解析；核对 `rtt.symbol` / `searchBase` / `searchSize` |
| RTT 日志巨大 | 日志以 `ab` 追加写，历史累积 | 按时间窗口截取需要的片段；清理旧日志前先确认无人正在采集 |
| `memory.py` 报 `nonAtomic` 或读值异常 | `running` 模式或 ELF/MAP 与板上镜像不一致 | 标注 nonAtomic；重新构建并用同一份 ELF |
| `memory.py` 拒绝新探针 | 源码内 `ADAPTERS` / `BACKENDS` 白名单 | 按 [porting](porting.md) 放宽白名单 |
| 自检报 `elftools` / `pygdbmi` MISS | 当前解释器未装三方包 | `pip install pyelftools pygdbmi`；或把 `project.json` 的 `python` 指向已装依赖的 venv |
| `clangd check` 结果不可信 | 该能力按设计忽略 clangd 返回码 | 不当构建门禁；只作编译数据库参考 |
| `.clangd` 的 `CompilationDatabase` 路径错 | 清单 `paths.buildDir` 或 `clangd.clangdFile` 与工程布局不符 | 改 `.embedded-tool/project.json` 后重新渲染，再跑 `run_tool.py clangd --set subcommand=setup` |
| `codegraph` 报未初始化 | 工程清单根下无 `.codegraph` | 先跑 `run_tool.py codegraph --set subcommand=init` |
| `verify` 跑不完 / 无法收尾 | 末阶段是长驻 RTT 采集，`verify.py` 未捕获 KeyboardInterrupt | 先 `--dry-run`；分步执行或给超时；Ctrl+C 记为成功 |
| verify 阶段命令找不到脚本 | `paths.tool_root` 指向工程目录而非母版 | 渲染后的 `verify.json` 中 `tool_root` 必须是 `<skill>/assets/tool/` 绝对路径 |
| 母版与工程 `tool/` 行为不一致 | 两份代码漂移 | `sync_tools.py --from-project/--to-project --check`，确认后 `--apply` |
| 换工程后契约测试大量失败 | `tool/tests/*contract*` 与 `check_ll_migration.py` 读 `Usr/` / `cmake/` | 不要在别的工程运行这些测试；替换为该工程自己的契约 |
| ELF 与 MAP 时间戳差 >120s | 产物来自不同构建 | 重新 clean build；禁止混用旧 `.map` 解析符号地址 |
| 迁移工程后所有绝对路径失效 | 渲染产物含本机路径 | 在新机器重新执行 `init_project.py`；渲染产物不入库 |

## 定位顺序

1. `init_project.py --check`（新工程可加 `--profile <示例>`）：确认清单、模板、`$include` 引用可解析且零写入。
2. `toolchain_route.py --check --config-only`：先确认配置合并、命令展开、cwd、依赖、产物提示；再跑默认 `toolchain_route.py --check` 确认 `buildReady: true`、`blocking: []`。
3. `run_tool.py <能力> --dry-run`：确认单条命令、参数与空 `blocking`；非空时先修前置条件，实际执行会被预检拒绝。
4. 母版工具自身的 `--dry-run`（`verify.py` 支持）或直接看工具输出。
5. `check_portability.py`：确认是否为源码锚点导致的芯片差异。

## 不要做的事

- 不要为了「让它跑起来」去改母版源码里的相对路径；路径问题一律通过绝对路径配置解决。
- 不要手工编辑渲染产物；改清单后重新渲染。
- 不要提交含本机绝对路径的渲染产物。
- 不要用单一退出码宣称成功，也不要把长驻采集的非零结束当成失败。
