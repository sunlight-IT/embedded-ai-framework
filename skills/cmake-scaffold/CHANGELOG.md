# cmake-scaffold CHANGELOG

本文件随 skill 一起复制、一起打包，是 skill 更新日志的唯一落点。
每次修改 `SKILL.md`、`references/`、`scripts/` 或 `assets/` 时，在顶部新增版本条目，
并用 `scripts/check_skill_log.py --show` 更新 manifest。

## v0.3.0 — 2026-12-21 — 同步 cmake-bootstrap 首次建立/适配后端

- Goal: 让 skill 与工作台共享 `cmake_bootstrap.py` 后端，覆盖 S1 无构建文档建立、S2 已有 CMake/CubeMX 首次适配，并明确构建验证归 `toolchain`。
- Changed:
  - 新增 `scripts/cmake_bootstrap.py`（与工作台 `tools/cmake_bootstrap.py` 同源）：`detect` / `plan` / `apply`，含 `planId`/输入哈希校验、受保护路径、回滚与 fail-closed CMake 解析。
  - 同步 `scripts/cmake_source.py` 到工作台权威版本：`sourceRoots` 列表、`includeVisibility`、旧单数 `sourceRoot` 兼容读取；旧 minimal 清单用当前渲染器重生成，统一 `_CMAKE_PROJECT_ROOT`。
  - `SKILL.md`、`references/workflow.md` 更新 S1/S2/CubeMX 流程、S2 源清单所有权切换、已有文件权威/覆盖规则、工作台配置配对规则、构建验证交 `toolchain`、首版不支持 Keil/EIDE/Makefile；`SKILL.md` 版本升到 `0.3.0`。
- Verified: `scripts/check_skill_log.py` 校验通过（15 files，manifest `4a9b2c7ddb073d65`）；工作台 `pytest -q` 74 passed（含新增 `tests/test_cmake_bootstrap.py`）。
- Open: 工作台/主工程改动未提交 Git；S1 仅支持模板兼容 Cortex-M7/arm-none-eabi/hard-float 配置，其他 MCU 后续扩展。
- manifest: `4a9b2c7ddb073d65`

## v0.2.2 — 2026-12-17 — sourceRoot 支持工程根目录

- Goal: 支持源码分散在多个顶层目录的工程（如 airspeed_v22）以 `.` 作为 `sourceRoot`。
- Changed: `scripts/cmake_source.py` 同步工作台后端：`sourceRoot` 可为 `.`/`./`，路径仍相对工程根；`references/workflow.md` 补充说明；`SKILL.md` 版本升到 `0.2.2`。
- Verified: `scripts/check_skill_log.py` 校验通过（14 files，manifest `f8c956f59c9b23b5`）。
- manifest: `f8c956f59c9b23b5`

## v0.2.1 — 2026-12-17 — 缺少 sources 字段时按空数组处理

- Goal: 修复 `cmake-source.json` 省略 `sources` 时报 `sources must be a list of paths` 的问题。
- Changed: `scripts/cmake_source.py` 同步工作台后端：`sources` 缺失或为 `null` 时按 `[]` 处理；其他字段校验不变。
- Verified: `scripts/check_skill_log.py` 校验通过（14 files，manifest `4e3d372053483806`）。
- manifest: `4e3d372053483806`

## v0.2.0 — 2026-12-17 — 同步源清单后端的头文件路径支持

- Goal: 与 `embedded-tool-workbench` 的 `tools/cmake_source.py` 保持同源，让 skill 自带脚本同样支持追加头文件搜索路径。
- Changed:
  - `scripts/cmake_source.py`：同步工作台版本，新增 `includeDirs`、`add-include` / `remove-include` / `list-includes`，清单在需要的 target 上追加 `target_include_directories(... PUBLIC ...)`，`clean-missing` 同时清理失效 include 目录。
  - `references/workflow.md`：补充 include 路径命令与配置字段。
  - `SKILL.md`：版本号升到 `0.2.0`，资产表同步命令范围。
- Verified: `scripts/check_skill_log.py` 校验通过（14 files，manifest `a2a0ccd2a40206b7`）。
- Open: 工作台 GUI 与模板已改用 `cmake-source.json`；skill 的 minimal/overlay 资产仍可用，未重新打包 zip。
- manifest: `a2a0ccd2a40206b7`

## v0.1.0 — 2026-12-17 — 初始版本

- Goal: 固化 STM32/Cortex-M 新工程 CMake 搭建与三层所有权规则，避免覆盖 STM32CubeMX 生成层、把测试工程混入固件，或把日常源文件增删塞进 CMake 生成流程。
- Changed:
  - 新建 `SKILL.md`：三层所有权（CubeMX 生成层、工程自己的层、独立 Test 层）、何时使用与硬约束。
  - 新建 `references/workflow.md`：检测、CubeMX 叠加、纯最小工程骨架、测试层处理、源清单工具用法与失败处理。
  - 新增 `assets/overlay/`：CubeMX 工程叠加用的 `cmake-source.json` 与 `obj/cmake/Usr/CMakeLists.txt` 模板。
  - 新增 `assets/minimal/`：无 CubeMX 工程时的最小 Cortex-M7 骨架（CMakeLists、Presets、工具链、startup、linker、main.c、初始源清单）。
  - 内置 `scripts/cmake_source.py`（与工作台源清单工具同源的副本）和 `scripts/check_skill_log.py`。
- Verified: `scripts/check_skill_log.py` 校验通过（14 files，manifest `86d0828e7bfaddb7`）；`assets/minimal/` 在临时目录经 `cmake --preset Debug` / `cmake --build --preset Debug` 成功构建（arm-none-eabi-gcc 14.3.1）。
- Open: 与工作台 GUI 的源清单切换尚未进行；当前 skill 只负责 CMake 骨架搭建。
- manifest: `86d0828e7bfaddb7`
