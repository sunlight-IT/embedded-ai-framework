---
name: cmake-scaffold
description: 当需要为 STM32/Cortex-M 工程搭建或修复 CMake 骨架（无 CMake 的最小骨架、已有 CMake/CubeMX 工程首次适配 workbench_sources.cmake 源清单、判断 CubeMX/自己/独立测试三类 CMakeLists 的归属）时使用；首版不支持 Keil/EIDE/Makefile 转换；不用于日常源文件增删。
description_en: Use when scaffolding or repairing CMake for an STM32/Cortex-M project (new skeleton, first-time adaptation of an existing CMake/CubeMX project to workbench_sources.cmake, or deciding CMake layer ownership); Keil/EIDE/Makefile conversion is out of scope for the first version; not for routine source add/remove.
allowed-tools: Read, Glob, Grep, Bash, Edit, Write, AskUserQuestion
version: "0.6.1"
agent_created: true
---

# CMake Scaffold

## 目的

一次性搭建/首次适配或叠加项目的 CMake 构建层；检测、计划与写入使用共享后端 `scripts/cmake_bootstrap.py`（与工作台同源）。后续源文件清单由独立的 `scripts/cmake_source.py` 维护，本 skill 不负责日常源码增删。

## 何时使用

- 新工程没有 CMake，需要建立可构建的 CMake 骨架。
- 已有平铺源码目录和真实启动/链接文件，不采用 CubeMX 生成的 CMake，需要显式建立 `flat-cubemx` 构建层。
- 已有 STM32CubeMX 工程，需要叠加项目自己的 CMake 层。
- 已有 CMake/CMakePresets 工程，首次接入 `workbench_sources.cmake` 或需要修复构建适配。
- 需要判断一个 CMakeLists 属于 CubeMX 生成层、项目自己的层，还是独立测试工程。

不使用：

- 只给已有工程增删源文件（用 `cmake_source.py` 或 GUI 的源清单窗口）。
- 修改 HAL/核心固件、生成 CubeMX 代码、修改测试工程内容。
- 缺少 MCU/工具链/启动文件/链接脚本时凭经验猜项目配置。
- 自动转换 Keil/EIDE/Makefile 等非 CMake 构建（首版只报告不支持，不写文件）。

## 三层所有权

先判定，再修改。

| 层 | 典型路径 | 规则 |
|---|---|---|
| CubeMX 生成层 | `obj/CMakeLists.txt`、`obj/cmake/stm32cubemx/CMakeLists.txt`、`source/core/**`、`source/stm_hal_ll/**`、`source/main.c`、启动文件 | 只读/不覆盖、不重新生成，不加入 `usr` 源清单；顶层只在缺失时补最小接入 |
| 自己的层 | `obj/cmake/Usr/CMakeLists.txt`、`cmake-source.json`、`obj/cmake/Usr/workbench_sources.cmake`、`obj/CMakePresets.json`、工具链、自己的源码目录 | 可以创建/修改；源清单由 `cmake_source.py` 维护 |
| Test 层 | `obj/cmake/tests/CMakeLists.txt`、`source/test/host/**`、`source/test/onchip/**` | 独立 CMake 工程；不并入固件、不加入 `usr` 清单；板上测试若参与固件则按项目约定处理 |

## 工作流程

1. 先读 `references/workflow.md`，检查工程根与现有 CMake 层。
2. 优先运行共享后端（`scripts/cmake_bootstrap.py` 与工作台 `tools/cmake_bootstrap.py` 同源；若项目有权威版本优先用项目版本）：

   ```bash
   python <skill>/scripts/cmake_bootstrap.py detect --root <project> --json
   python <skill>/scripts/cmake_bootstrap.py plan --root <project> --json [options]
   python <skill>/scripts/cmake_bootstrap.py apply --root <project> --plan <plan.json> --json
   ```

   `detect`/`plan` 只读；plan JSON 保存到工程根之外的临时文件；`apply` 重新校验 `planId`、输入依赖哈希、受保护路径后才会写入。
3. 根据 `state` / `status` 处理：
   - `no_cmake`（S1）：首版只支持与 `assets/minimal` 模板兼容的 Cortex-M7 / arm-none-eabi / hard-float 配置；缺 MCU/工具链/启动文件/链接脚本等先问，不猜。`target` 仅接受安全 CMake 名称（字母/数字/`_`/`.`/`+`/`-`，字母或下划线开头），并渲染到 `project(<target>)`、`add_executable(<target>)`、源清单及 ELF/HEX/BIN/MAP 名，不再固定为 `app`。不得覆盖已有 `source/main.c`/启动/链接文件；模板缺失的启动/链接文件必须在计划 `allowedWrites` 中并经确认；启动/链接文件不得自动进入 `workbench_sources.cmake`。
   - `existing_cmake`（S2）：已有 CMake 为权威。必须完成源清单所有权切换（移除原 target 源枚举、保留非源配置、在 target 创建后 include manifest），或对 CubeMX 生成层新增/适配自有 `Usr` 层；不能证明安全时返回 `ambiguous` / `needs_manual` 且零写入；不迁移已有 `target_include_directories`。
   - `--layout flat-cubemx`：为已有平铺源码工程显式生成根级 `CMakeLists.txt`、`CMakePresets.json`、`cmake/arm-none-eabi.cmake`、`cmake-source.json` 与 `cmake/workbench_sources.cmake`。支持显式校验过的 Cortex-M profile：`cortex-m0`/`cortex-m0plus`/`cortex-m3`/`cortex-m4`/`cortex-m7` 的 `none/soft`（无 FPU，`--fpu none --float-abi soft`，工具链不输出 `-mfpu`）；`cortex-m4` 的 `fpv4-sp-d16`（`softfp`/`hard`）；`cortex-m7` 的 `fpv5-sp-d16`/`fpv5-d16`（`softfp`/`hard`）。`--fpu softvfp` 仅在 `--float-abi soft` 时作为 `none` 的兼容别名。其他 CPU/FPU/ABI 组合或其它 libc 一律 `out_of_scope`、零写入。target/mcu/source-root/include-dir/define/startup/linker-script 由调用者按项目证据显式传入，不套 minimal 模板、不推断项目事实。新工程接入必须先盘点候选模块并让用户确认参与编入的模块，确认后才可传 `--confirm-modules`；`libc` 省略时默认 `newlib-nano`。生成产物位于 `build/<mode>/<target>.{elf,hex,map}`；详见 `references/workflow.md` §4.1。工程内 vendored 第三方库自带的 `CMakeLists.txt`/`CMakePresets.json`（如 CMSIS-DSP、embedded-cli）默认仍会被根外 CMake 门禁拦下；确认它们只是第三方自带的构建入口、不参与本次固件时，用 `--ignore-cmake <工程相对目录或文件>`（可重复）显式忽略，plan 的 `ignoredCmake` 记录被忽略的文件，忽略不修改这些文件。
   - `--hardware-description <相对工程根的 JSON 路径>`（仅与 `--layout flat-cubemx` 同用）：读取 `hardware-description.json` 的 `target.mcu`，只对状态为 `confirmed` 的 `core`/`fpu`/`float_abi` 自动填充缺失的 `--cpu`/`--fpu`/`--float-abi`；已显式给出的参数与 confirmed 值冲突、缺 `target.mcu`、JSON 不可读、存在影响 `target.mcu` 的 open blocking issue 时返回 `needs_input`、零写入。`inferred`/`needs_review`/`conflict` 的字段不自动填，列入 `hardwareProfile.unresolved` 与 warnings；可显式传参覆盖这些提示。`toolchain_family` 为 confirmed 且不是 `arm-none-eabi` 时 `out_of_scope`。成功读取后 plan 记录 `hardwareProfile`（路径、哈希、derived/unresolved），该 JSON 纳入 `inputs.files` 哈希校验；详见 `references/workflow.md` §4.1。
   - `unsupported` / `out_of_scope`：仅报告 Keil/EIDE/Makefile 不支持，不创建或修改文件；`ambiguous` 只报告待确认项。
4. 写入只通过 `apply --plan <plan.json>`；已有 `cmake-source.json` 是权威，不静默重写；已有权威生成器拥有的 manifest 可按计划重渲染并记录哈希，手改/非权威 manifest 不覆盖；禁止计划外覆盖。
5. `cmake-builder` 只做静态自检（文件存在、schema/路径一致、manifest 与 target 一致、include 位置、protected 路径）。在 agent 团队中，首次 configure/build 统一交 `toolchain` 串行执行；非团队场景可由使用者按 `references/workflow.md` 的验证说明运行。
6. Test 层保持独立：不改 `obj/cmake/tests`，不把它 `add_subdirectory` 进固件。

## 资产

| 路径 | 用途 |
|---|---|
| `assets/minimal/` | 无 CubeMX 时的纯最小 Cortex-M7 骨架：完整同步工作台 `templates/cortex-m7-minimal/`（含 `template.json`、`workbench.json`、`tool/build.py`、`cmake-source.json`、`obj/`、`source/`，共 11 文件）；仅首版模板兼容配置可用 |
| `assets/overlay/` | CubeMX 工程上叠加自己的层：`cmake-source.json`、`Usr/CMakeLists.txt` 模板 |
| `assets/flat_target_profiles.json` | `flat-cubemx` 的受支持 Cortex-M profile 数据表（cpu/fpu/float-abi 白名单与 toolchain family）；后端从相邻文件或 `assets/` 加载，更新 profile 只改数据与测试，不把列表硬编码进判断分支 |
| `scripts/cmake_source.py` | 权威源清单后端同步副本；配置使用 `sourceRoots`（非空列表）与 `includeVisibility`，旧单数 `sourceRoot` 仅兼容读取；若目标工程已有权威版本，优先使用工程版本 |
| `scripts/cmake_bootstrap.py` | 共享 `detect` / `plan` / `apply` 后端同步副本（与工作台同源）；用于 S1/S2/CubeMX 首次建立或显式 `flat-cubemx` 平铺工程适配，不用于日常 add/remove |
| `scripts/check_skill_log.py` | 本 skill 的 CHANGELOG/manifest 校验 |
| `references/workflow.md` | 完整步骤、失败处理和检查清单 |

## 硬约束

- 不覆盖 CubeMX 生成的 `stm32cubemx/CMakeLists.txt`、HAL 源或启动文件；顶层 `obj/CMakeLists.txt` 只做必要集成。
- 不把 `source/main.c`、`source/core`、`source/stm_hal_ll` 加入 `usr` 清单；`main.c` 应留在 CubeMX 层。
- 不把 host/onchip 测试加入固件清单，也不把测试工程作为固件 CMake 子目录。
- 缺少 MCU、工具链、启动文件、链接脚本或目标名时先询问，不凭目录结构猜。
- 模板资产缺失、不可读或目标路径已被非普通文件占用时按 `needs_manual` 零写入报告，不泄漏 traceback、不生成半成品。打包副本的 `assets/minimal/` 必须与工作台模板全集一致；`cmake_bootstrap.py` 先找工作台 `templates/cortex-m7-minimal/`，再回退打包布局 `assets/minimal/`。
- S1 构建产物位于 `obj/build/<mode>/<target>.elf|.hex|.bin|.map`。接入 `embedded-tool` 时，`.embedded-tool/project.json` 的 `paths.cmakeLists`（`obj/CMakeLists.txt`）、`paths.buildDir` 与各模式 `artifacts` 必须显式对齐这些路径，不能用根级 `CMakeLists.txt` 或 `build/` 的默认假设替代。
- `flat-cubemx` 只在根级输出 `CMakeLists.txt`、`CMakePresets.json`、工具链文件、`cmake-source.json` 与 `cmake/workbench_sources.cmake`；真实启动与链接脚本是受保护只读输入，已存在的不同 CMake/预设/工具链一律 `needs_manual` 零覆盖。它不修改源码、不创建 `workbench.json`/`tool/build.py`、不编入缺失第三方依赖的组件；可选模块/测试/其它工具链变体的排除项由调用者按当前工程证据显式给出。根外/意外 CMake 文件（含 vendored 第三方库自带的）默认 `needs_manual` 拒绝；只有调用者用 `--ignore-cmake <路径>` 显式忽略的路径才放行（`ignoredCmake` 记录被忽略文件），忽略不删除/修改这些文件。
- 编入模块必须先向用户确认：只读盘点当前工程可选的第三方库、模块、工具链变体和测试目录，列出候选及证据后由用户决定哪些编入；不得因目录存在就自动全部纳入，也不得以默认值代替用户选择。未确认时 `plan` 必须返回 `needs_input`（`missingInputs` 含 `modules-confirmation`）、零写入；获得用户明确确认后才传 `--confirm-modules`，并同步传入已确认模块对应的源根、排除项、宏与头文件路径。
- 推荐/确认模块前必须先做依赖闭包核对（`#if`/`#ifdef` 感知）：逐个候选源核对 include 的头文件在工程内或已确认 include 目录中存在、条件编译所需的宏在已确认 `--define` 中；不能只看 `#include` 字面行（例如 `stm32_assert.h` 常被 `#ifdef USE_FULL_ASSERT` 包住、`LL_*` 类型被 `#if defined(USE_FULL_LL_DRIVER)` 包住）。结论附文件:行号证据；无法确认的标 needs-review，不写成推荐事实；缺依赖/缺宏的组件列入待确认项（补齐依赖或排除），不得以"推荐"名义把缺依赖组件塞进清单。
- `flat-cubemx` 默认并使用 `newlib-nano`：省略 `--libc` 时默认生效；显式其它 libc 返回 `out_of_scope`。工具链使用 `--specs=nano.specs --specs=nosys.specs` 并固定 `target_link_libraries(<target> PRIVATE m)`，不得使用 `-nostdlib`；`nosys` 仅提供 newlib 的弱系统调用桩，是否走 RTT `_write/_write_r` 仍由已确认源清单与调用者宏决定，生成器不擅自新增或替换 syscall/启动源码。
- `flat-cubemx` 必须显式锁定各配置的最终编译 flags，不依赖会被 CMake 追加默认值的 `*_FLAGS_*_INIT`：C/C++ 的 Debug 为 `-Og -g3`、Release 为 `-Os -g0 -DNDEBUG`；ASM 的 Debug 为 `-g3`、Release 为 `-g0`。`--define DEBUG`（含 `DEBUG=...`）仅对 Debug 生效，Release 不定义 `DEBUG`；其他 `--define` 仍对所有配置生效。验收应查看实际 `flags.make` / `compile_commands.json`，不能把 Release 写成后置 `-O3` 覆盖 `-Os` 或继续带 `-DDEBUG`。
- 不为日常 add/remove 修改 CMakeLists；源文件增删交给 `cmake_source.py`。
- 只做 CMake 搭建，不生成 CubeMX 核心代码、不修改固件功能。
- 不运行构建、烧录、RTT/verify/内存读取；agent 团队中构建验证交 `toolchain`（`embedded-tool`），本 skill 的生成/补丁流程只做静态自检。
- 首版不自动转换 Keil/EIDE/Makefile，不创建/修改这些构建的文件。
- 不写死工作台本机绝对路径；脚本/工作台根由任务输入或随工程副本决定。

## 参考

完整流程、每层检查点和失败处理见 `references/workflow.md`。
