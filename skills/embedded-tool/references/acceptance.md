# 验收与报告口径

本 skill 的验收对象是**自带工具母版、配置渲染层与调度层**，不是固件本身。固件行为仍由工程自身测试与板上验证负责，两者不得混为一谈。

## 分层验收

| 层 | 检查 | 是否需要硬件 |
|---|---|---|
| 资产完整性 | 母版与源 `tool/` 文本字节一致、无 `__pycache__` | 否 |
| 渲染层 | `init_project.py --check` 预览 8 份合法 JSON；新工程无既有清单时配合 `--profile` 仍退出 0 且零写入 | 否 |
| 配置/调度层 | `toolchain_route.py --check --config-only`：配置合并、命令展开、cwd、依赖与产物提示正确；不要求构建定义 | 否 |
| 构建就绪 | 默认 `toolchain_route.py --check`：`buildReady: true`、`blocking: []`、无 error，即 CMakeLists、CMakePresets、所需预设与引用的工具链文件满足静态前置条件 | 否 |
| 执行层 | `run_tool.py --dry-run` 与 `verify.py --dry-run` 计划一致 | 否 |
| 环境层 | 依赖探测、产物存在性与时间戳一致性 | 否 |
| 构建层 | clean Debug build、产物 `.elf/.hex/.map` | 否（需工具链） |
| 硬件层 | flash、在线 RTT、内存读取 | 是 |
| 可移植性 | `check_portability.py` 锚点、`sync_tools.py --check` 漂移 | 否 |

## 主机验收命令

```bash
SC="D:/APP/WorkBuddy/resources/app.asar.unpacked/resources/plugins/workbuddy-builtin/skills/skill-creator/scripts"
S="<skill_dir>"
R="<工程根>"

python -m py_compile "$S"/scripts/*.py
python "$SC/quick_validate.py" "$S"
python "$SC/package_skill.py" "$S" "$S/.."

python -B "$S/scripts/init_project.py" --root "$R" --check
python -B "$S/scripts/init_project.py" --root "$R"
python -B "$S/scripts/toolchain_route.py" --root "$R" --check --config-only
python -B "$S/scripts/toolchain_route.py" --root "$R" --check
python -B -m unittest discover -s "$S/tests" -p "test_*.py" -v
python -B "$S/scripts/run_tool.py" build --root "$R" --dry-run
python -B "$S/scripts/run_tool.py" clangd --root "$R" --dry-run
python -B "$S/scripts/run_tool.py" codegraph --root "$R" --dry-run
python -B "$S/assets/tool/verify.py" --dry-run --config "$R/.embedded-tool/verify.json"
python -B "$S/scripts/check_portability.py" --root "$R"
python -B "$S/scripts/sync_tools.py" --from-project "$R" --check

cd "$R" && git diff --check
```

工程既有主机测试（与 skill 改动无关，按工程口径单独记录）：

```bash
python -m unittest discover -s tool/build/tests
python -m unittest discover -s tool/rtt/tests
python -m unittest discover -s tool/memory/tests
python -m unittest discover -s tool/tests
```

## 报告模板

```text
能力：<build|clangd|codegraph|flash|verify|rtt|memory>
命令：<展开后的完整命令>
cwd ：<assets/tool 绝对路径，或工程根>
退出码：<值>（含义按 exitCodeMeanings）
判据  ：成功标记 [命中/缺失 ...]，失败标记 [无/命中 ...]
产物  ：<路径>；时间戳一致性 <OK/警告>
警告  ：<逐条>
结论  ：<命令执行成功 / 失败 / 长驻预期终止>；板上行为 <已验证/未验证>
```

## 已知非 skill 缺陷

- 目标机缺 `pyelftools` / `pygdbmi` 时，路由自检报 2 个 error、`memory` 相关主机测试失败。这是环境状态，报告时如实区分，并给出 `pip install pyelftools pygdbmi`。
- 工程既有合约测试可能仍期望旧的 DMA 版符号（如 `SpiDmaTxRx`），与 skill 无关，单独跟踪。
- 渲染产物含本机绝对路径：迁移工程或换机器后必须重新渲染，不要把旧产物当作可移植资产。

## 分档口径

构建、烧录、实时采集、在线读取、离线解码分别陈述，禁止合并成一句「验证通过」。硬件相关结论必须区分「命令执行成功」与「板上行为已验证」。长驻阶段超时或 Ctrl+C 结束属预期终止，须结合输出尾段判断采集是否有效，不判为失败。

## 首次接入新工程的额外要求

1. 确认新工程提供 `CMakeLists.txt`、`CMakePresets.json` 与工具链文件；可用 `--check --config-only` 单独检查配置层，但不能据此宣称可构建。
2. 默认 `toolchain_route.py --check` 必须在构建前返回 0 且 `buildReady: true`；`run_tool.py build --dry-run` 的 `blocking` 必须为空，再做一次真实 clean Debug build。缺少构建定义或必需产物时，实际执行会被预检拒绝，不能绕过。
3. 烧录与在线读取分别做硬件确认；迁移类任务另需 HAL 基线 A/B。
4. 记录本次接入使用了哪些源码锚点豁免（例如禁用 `dma_layout`、保留探针白名单），写入该工程自身的配置说明（如 `.embedded-tool/README.md`）；这是工程事实，不写 skill 日志。
