# cmake-scaffold CHANGELOG

本文件随 skill 一起复制、一起打包，是 skill 更新日志的唯一落点。
每次修改 `SKILL.md`、`references/`、`scripts/` 或 `assets/` 时，在顶部新增版本条目，
并用 `scripts/check_skill_log.py --show` 更新 manifest。

## v0.6.1 — 2026-12-22 — flat-cubemx 支持 --ignore-cmake 忽略 vendored 第三方 CMake 入口；盘点要求依赖闭包核对

- Goal: 修复沙盒同步测试（work_task / KG200Z）暴露的两个 P0 问题：① flat-cubemx 的根外 CMake 门禁把 vendored 第三方库（CMSIS-DSP、embedded-cli 等）自带的 CMakeLists.txt/CMakePresets.json 当成阻塞，真实工程无法走 plan/apply；② cmake-builder 推荐模块清单前未做 #ifdef 感知的 include/宏闭包核对，连续三轮推荐了缺依赖/缺宏的模块。
- Changed:
  - `cmake_bootstrap.py`：`Options`/CLI 新增 `--ignore-cmake <工程相对目录或文件>`（可重复，仅 flat-cubemx 生效）；`_filter_ignored_cmake` 在根外 CMake 门禁前过滤 project/unrelated/presets，plan 增记 `ignoredCmake`（被忽略文件列表）；被忽略路径不存在 → `needs_input` 零写入；门禁错误消息提示该选项并列出阻塞文件；被忽略文件不被删除/修改。
  - `SKILL.md`（v0.6.1）、`references/workflow.md` §4.1：记录 `--ignore-cmake` 用法与边界；新增「推荐/确认模块前必须做依赖闭包核对（#if/#ifdef 感知）」硬约束（include 头文件、条件编译宏、证据附文件:行号；缺依赖/缺宏组件列入待确认项）。
  - `agents/cmake-builder.md`：职责与执行约束新增依赖闭包核对要求；未核对完的候选不得标 Recommended。
  - `scripts/cmake_bootstrap.py` 与权威工作台 `tools/cmake_bootstrap.py` 逐字节同步（SHA-256 `300b4ed0d1163b62f345c9175d9ce188e94cfe78a6691fbb1b4b8f03b252b3b8`）。
  - 测试：权威 `tests/test_cmake_bootstrap.py` 新增 `test_flat_cubemx_ignore_cmake_unblocks_vendored_cmake_lists`（未忽略被拒→needs_manual 含提示；忽略后 ready 且 ignoredCmake 列出 3 个文件、原文件仍在；未知路径 needs_input）；打包 `tests/test_packaged_scaffold.py` 新增 `test_flat_cubemx_ignores_vendored_cmake_with_ignore_option`。
- Verified:
  - 权威工作台 `pytest tests/test_cmake_bootstrap.py -q` → **35 passed**；打包 `python -B -X utf8 -m unittest discover -s skills/cmake-scaffold/tests` → **9 passed**（OK，exit 0）；`check_skill_log.py`：v0.6.1 / manifest `9e6686273723451e` OK。
  - 真实 KG200Z 沙盒回放：不带 `--ignore-cmake` → rc 3、needs_manual（消息提示该选项并列出 4 个 unrelated 文件）；带 `--ignore-cmake Drivers/CMSIS/DSP --ignore-cmake Usr/component/lib/embedded-cli` → rc 0、status=ready、mode=flat-cubemx、`ignoredCmake`=19、actions=[]（与已生成文件一致）。
- Open: `--ignore-cmake` 仅作用于 `plan --layout flat-cubemx`；`detect` 仍为通用检测（遇到 vendored CMake 仍可能 ambiguous）。第三方 CMake 文件不会被删除/修改；忽略范围由调用者按磁盘证据显式给出，不自动猜目录。
- manifest: `9e6686273723451e`

## v0.6.0 — 2026-12-22 — 消费 hardware-description 的确认 MCU 能力并数据化 profile

- Goal: 完成 hardware 数据链路的 P0 下游：让 `flat-cubemx` 能语义化读取 `hardware-intake` 的 `target.mcu` 能力事实，并把受支持 target profile 从 Python 硬编码表抽成独立数据文件。
- Changed:
  - 新增 `assets/flat_target_profiles.json`（工作台同源 `tools/flat_target_profiles.json`）：11 个受支持 cpu/fpu/float_abi 组合与 `toolchain_family=arm-none-eabi`；`cmake_bootstrap.py` 启动时从相邻文件/`assets/` 加载校验，不再在代码中硬编码集合。
  - `cmake_bootstrap.py`：`Options`/CLI 新增 `--hardware-description <工程相对路径>`（仅 `flat-cubemx`）。只从 `target.mcu.core/fpu/float_abi` 的 `confirmed` fact 自动补缺失的 `--cpu/--fpu/--float-abi`；显式值与 confirmed 值冲突、文件缺失/JSON 非法、无 `target.mcu`、存在影响 `target.mcu` 的 open blocking issue → `needs_input` 零写入；confirmed `toolchain_family` 非 `arm-none-eabi` → `out_of_scope`。`inferred`/`needs_review`/`conflict` 不自动填，进入 `hardwareProfile.unresolved` 与 warnings，允许显式传参覆盖。
  - `plan` 增记 `hardwareProfile`（path、sha256、documentStatus、toolchainFamily、derived、unresolved）；hardware-description 文件纳入 `inputs.files`，plan 后文件变更使 `apply` 以退出码 4 拒绝。
  - `scripts/cmake_bootstrap.py` 与权威工作台逐字节同步（SHA-256 `7419a09970c48a78b4a36c28d335d351d067d684c321b59adb66030a0327cc6e`）；profile 表两处副本一致（SHA-256 `09c2ff832a1404f4652ed8524ebcd2f5664567019a08c401e8df06760cd48a84`）。
  - `SKILL.md`（v0.6.0）、`references/workflow.md` §4.1/§6/检查清单更新：`--hardware-description` 语义、只消费 confirmed、可选 profile 数据文件及其维护方式。
  - 测试：权威 `tests/test_cmake_bootstrap.py` 新增 confirmed hardware-description 补参+文件哈希失效、inferred 不自动填/显式覆盖/与 confirmed 冲突/相关 blocking 零写入用例；打包 `tests/test_packaged_scaffold.py` 新增从打包布局读取 hardware-description 补参用例。
- Verified:
  - 权威工作台全量 `pytest -q tests` → **96 passed**；`tests/test_cmake_bootstrap.py tests/test_cmake_source_tool.py` → **42 passed**；打包 `python -B -X utf8 -m unittest discover -s skills/cmake-scaffold/tests -p test_*.py -v` → **8 passed**；`check_skill_log.py`：v0.6.0 / manifest `652b758af7660018` OK。
  - 实际 F103 hardware-description 冒烟：`target.mcu.core` confirmed 自动补出 `cpu=cortex-m3`；`target.mcu.fpu=none` 与 `float_abi=soft` 仍为 inferred，因此缺省 plan 为 `needs_input`（missing `fpu`, `float-abi`），显式传 `--fpu none --float-abi soft` 后 `ready` 且 warnings 列出两个未确认 fact；`hardware-description.json` 已进入 `inputs.files`。未用 inferred 值冒充 confirmed。
  - 隔离 F103 副本用新 backend 生成并 Debug/Release 构建通过（详见工程工作日志与验证记录）。
- Open: `hardware-intake` 的 F103 新 `target.mcu` 数据中 `fpu`/`float_abi` 诚实标为 inferred，若要完全免显式参数需由用户确认这两个事实或后续引入“用户确认 inferred”流程；`target.mcu` 仍不提供启动/链接脚本路径，`cmake-scaffold` 不自动生成它们。S1 最小模板仍为 M7/arm-none-eabi/hard-float 兼容配置。
- manifest: `652b758af7660018`

## v0.5.0 — 2026-12-22 — flat-cubemx 支持 Cortex-M3/软浮点并补齐 newlib-nano 链接

- Goal: 补齐 `flat-cubemx` 因硬编码 Cortex-M7/fpv5-d16/hard-float 而把 STM32F103CB/Cortex-M3/软浮点工程判为 `out_of_scope` 的能力缺口，使已有的平铺 F103 工程仅用 `cmake-scaffold` 就能生成并构建 Debug/Release，而不再依赖同系列旧工程的 CMake 参考。
- Changed:
  - 权威 `tools/cmake_bootstrap.py`：新增 `FLAT_TARGET_PROFILES` 显式白名单（cpu/fpu/float-abi）并替换 M7 硬编码门禁；支持无 FPU 的 `cortex-m0`、`cortex-m0plus`、`cortex-m3`、`cortex-m4`、`cortex-m7` + `--fpu none --float-abi soft`（不输出 `-mfpu`），以及 `cortex-m4/fpv4-sp-d16`、`cortex-m7/fpv5-sp-d16|fpv5-d16` + `softfp`/`hard`。`--fpu softvfp` 仅在 `--float-abi soft` 时作为 `none` 的兼容别名归一化；其他组合或非 `newlib-nano` 仍 `out_of_scope`、零写入，错误消息列出受支持 profile。
  - 权威 `tools/cmake_bootstrap.py`：`_flat_toolchain_text` 仅在有 FPU 时写 `-mfpu`，并在 `newlib-nano` 链接 flags 中加入 `--specs=nosys.specs`；`_flat_cmake_lists_text` 固定添加 `target_link_libraries(<target> PRIVATE m)` 以支持 `sqrt/pow` 等 libm 调用。仍禁止 `-nostdlib`；`nosys` 只提供弱系统调用桩，RTT 的强 `_write/_write_r` 仍可覆盖。
  - `scripts/cmake_bootstrap.py`：与权威工作台逐字节同步（SHA-256 `a21d6d4721642b1487524020a7a15cf9c577d7c320ce4dedda6db9617852a20a`）。
  - `SKILL.md`（v0.5.0）、`references/workflow.md` §4.1/§6/检查清单：记录受支持 target profile 白名单、`--fpu none`/`softvfp` 语义、不输出 `-mfpu` 的软浮点工具链、`nosys` 与 libm 约定，并增加 Cortex-M3 示例。
  - 测试：权威 `tests/test_cmake_bootstrap.py` 新增 Cortex-M3/soft 成功、`softvfp` 归一化、非法 profile 零写入和两种额外有效 FPU profile 用例，并更新既有 flat 断言；打包 `tests/test_packaged_scaffold.py` 新增 Cortex-M3/soft plan/apply 用例并更新链接断言。
- Verified:
  - 权威 `python -B -m pytest -q tests/test_cmake_bootstrap.py tests/test_cmake_source_tool.py` → **40 passed**。
  - 权威工作台全量 `pytest -q tests` → **94 passed**（24.59s）。
  - 打包 `python -B -X utf8 -m unittest discover -s skills/cmake-scaffold/tests -p test_*.py -v` → **7 passed**。
  - 隔离副本端到端：将当前 F103 工程的 `source/`、`lib/` 和现有 GNU 链接脚本复制到临时目录（不带任何旧/现成 CMake 文件），仅调用更新后的 `cmake_bootstrap.py` 对 `--cpu cortex-m3 --fpu none --float-abi soft --mcu STM32F10X_MD --define USE_STDPERIPH_DRIVER --target airspeed_v3.0` 执行 plan/apply，再由 `cmake --preset Debug|Release` + `cmake --build --preset Debug|Release` 两模式均 exit 0；生成 `build/<mode>/airspeed_v3.0.{elf,hex,map}`，Debug 25,640 B Flash / 7,936 B RAM，Release 23,916 B Flash / 7,928 B RAM。
- Open: S1 最小模板仍是 Cortex-M7/arm-none-eabi/hard-float 兼容配置，本次只扩展 `flat-cubemx`；后者仍要求调用者提供真实启动/链接脚本、显式源根/排除/include/宏，不自动生成或选择链接脚本，也不扩展 S1 的模板/启动资产。未运行或改动当前已初始化工程的构建定义；部署到其他 `.agents` 副本需同步更新后的 skill。
- manifest: `3decdea174cf6ea9`

## v0.4.2 — 2026-12-21 — 修正 flat-cubemx 配置 flags 与 DEBUG 宏隔离

- Goal: 修复 `flat-cubemx` 生成的 Release 同时携带 `-Os` 与后置 `-O3`、并继续定义 `-DDEBUG` 的问题，确保各配置的实际编译命令与声明一致。
- Changed:
  - 权威 `tools/cmake_bootstrap.py`：`_flat_toolchain_text` 不再用 `CMAKE_{C,CXX,ASM}_FLAGS_{DEBUG,RELEASE}_INIT` 提供配置 flags（CMake 会在其后追加默认值），改为用 `CACHE STRING ... FORCE` 直接锁定最终值：C/C++ Debug `-Og -g3`、Release `-Os -g0 -DNDEBUG`；ASM Debug `-g3`、Release `-g0`。基础 `TARGET_FLAGS`、`-ffunction-sections -fdata-sections`、newlib-nano 链接参数不变。
  - 权威 `tools/cmake_bootstrap.py`：`_flat_cmake_lists_text` 对名称为 `DEBUG` 的 `--define`（含 `DEBUG=...`）渲染为 `$<$<CONFIG:Debug>:...>`，仅 Debug 配置定义；其他 `--define` 仍全局生效。`DEBUG` 宏不再出现在 Release 的 `C_DEFINES`。
  - `scripts/cmake_bootstrap.py`：与权威工作台逐字节同步（SHA-256 `c94bbc1897a71656399c8f8095d730602db3504433b4eaedf439664b2bc109a9`）。
  - `SKILL.md`（v0.4.2）、`references/workflow.md` §4.1/检查清单：补充最终 flags 锁定、`DEBUG` 宏的配置隔离语义与验收时应检查实际 `flags.make`/`compile_commands.json` 的要求。
  - 测试：权威 `tests/test_cmake_bootstrap.py` 增强 flat 计划文本断言，并新增真实 `cmake --preset Debug|Release` 回归 `test_flat_cubemx_config_flags_isolated_in_generated_build`，检查实际 `flags.make`、`CMakeCache.txt` 与 `C_DEFINES`；打包 `tests/test_packaged_scaffold.py` 同步检查新生成文本。
  - 根 `README.md`：新增「Team 初始化触发提示词」章节，记录本次团队与工程初始化的原始提示词。
- Verified:
  - 工作台 `.venv\Scripts\python.exe -B -m pytest -q tests/test_cmake_bootstrap.py tests/test_cmake_source_tool.py` → **31 passed**（含新真实 configure 回归）。
  - 打包副本 `python -B -X utf8 -m unittest discover -s skills/cmake-scaffold/tests -p test_*.py -v` → **6 passed**。
  - 两份 `cmake_bootstrap.py` SHA-256 一致；临时 flat 工程真实 configure 后，Debug `C_FLAGS` 含 `-Og -g3`、无额外 `-g`/`-O3` 且 `C_DEFINES` 含 `-DDEBUG`；Release `C_FLAGS` 为 `-Os -g0 -DNDEBUG`、无 `-O3`/`-DDEBUG`，ASM flags 同样无默认追加项。
- Open: 既有工程中由旧版生成且已存在的工具链文件不会被静默覆盖；接入新模板需由 `cmake-builder` 显式迁移/重新生成并在目标工程完成构建验证，本次框架修复本身不代表各已接入工程已经重新编译。
- manifest: `070926ccb772ecff`

## v0.4.1 — 2026-12-21 — 新工程编入模块须用户确认；flat 适配默认 newlib-nano

- Goal: 固化新工程复用框架时的两条交互契约：编入固件的模块必须先向用户列出候选并获得确认；真实工程适配默认使用 `newlib-nano`。
- Changed:
  - 权威 `tools/cmake_bootstrap.py`：`Options` 新增 `modules_confirmed`（默认 `False`），序列化/`options_from_plan` 往返保留；CLI `plan` 新增 `--confirm-modules`。`_plan_flat_cubemx` 在用户未确认时返回 `needs_input`、`missingInputs` 含 `modules-confirmation`、`actions=[]`、零写入，并提示先向用户确认候选模块；确认后才允许继续。该门禁仅证明确认已发生，不代替调用者按确认范围显式给出源根、排除项、宏与 include。
  - 权威 `tools/cmake_bootstrap.py`：`flat-cubemx` 省略 `--libc` 时以 `newlib-nano` 为默认值（`DEFAULT_FLAT_LIBC`），计划记录生效的 `libc` 与 `modulesConfirmed`，工具链仍为 `--specs=nano.specs` 且无 `-nostdlib`；显式其它 libc 继续 `out_of_scope`。S1 minimal 裸骨架仍按原模板显式输入 libc，不把 nano 默认套入未支持 nano/启动/syscall 的 S1 路径。
  - `scripts/cmake_bootstrap.py`：与权威工作台逐字节同步（SHA-256 `7f7cb8132cb59913b95a288f0be4cadac056c7755a7ae2b09f91b6283fbdecb3`）。
  - `SKILL.md`（v0.4.1）、`references/workflow.md` §4.1/§6/检查清单：补充候选模块盘点、用户确认与 `--confirm-modules` 的先后条件、`modules-confirmation` 失败语义、`libc` 省略默认 nano，以及已确认模块对应输入仍需显式提供。
  - `agents/cmake-builder.md`、`agents/README.md`、根 `README.md`：新工程接入先盘点并请用户确认编入模块；未经确认不生成/`apply`；真实工程适配默认 `newlib-nano`。
  - 测试：权威 `tests/test_cmake_bootstrap.py` 新增 2 项（未确认模块 → `needs_input` 零写入；省略 `--libc` → 生效 `newlib-nano` 且工具链为 nano）并更新 `FLAT_ARGS`；`tests/test_packaged_scaffold.py` 传 `--confirm-modules` 并省略 `--libc`，同时验证打包副本默认路径。
- Verified:
  - 红：权威 flat 用例在实现前因 `unrecognized arguments: --confirm-modules` 失败（6 项）；打包副本 1 项同样报未识别参数。
  - 绿：工作台 `.venv\Scripts\python.exe -B -m pytest -q tests/test_cmake_bootstrap.py tests/test_cmake_source_tool.py` → **30 passed**；打包 skill `python -B -X utf8 -m unittest discover -s skills/cmake-scaffold/tests -p test_*.py` → **6 passed**；权威与 skill 副本 SHA-256 一致。
- Open: 模块确认是交互门禁，不自动识别或决定模块边界；用户未回答前须停在候选清单。当前 `work_task` 不重跑构建、不修改既有 CMake/源清单；`S1` 裸骨架的 `none` 与 `flat-cubemx` 的真实工程 nano 默认仍区分报告。
- manifest: `89eb5228e5da84d2`

## v0.4.0 — 2026-12-21 — 新增显式平铺工程 `flat-cubemx` 适配（newlib-nano / 根级产物契约）

- Goal: 为已有平铺源码、真实启动/链接脚本且不采用 CubeMX 生成 CMake 的 STM32H743 工程提供可审计的首次适配路径：显式接收源根/exclude/include/宏/target，根级生成 CMake 与预设，不修改业务源码、启动文件或链接脚本。
- Changed:
  - 权威 `tools/cmake_bootstrap.py`：`Options` 新增 `layout`、`defines`；CLI 新增 `--layout`、可重复 `--define`；`plan --layout flat-cubemx` 进入独立 `_plan_flat_cubemx`，不复用 S1 minimal 路径。仅支持 Cortex-M7/fpv5-d16/hard-float/newlib-nano；拒绝非法 target/mcu/define、缺失/越界 source-root/include-dir/startup/linker-script，返回相应 `needs_input`/`out_of_scope` 且零写入。
  - 新适配生成且仅生成：根 `CMakeLists.txt`（root target、真实 startup、显式编译宏、HEX post-build）、根 `CMakePresets.json`（Unix Makefiles，`build/<presetName>`，Debug/Release）、`cmake/arm-none-eabi.cmake`（nano specs、FPU/CPU flags、`-T<linker>`、`-Wl,-Map=.../<target>.map`，无 `-nostdlib`）、`cmake-source.json`、由 `cmake_source.render_manifest` 生成并 include 的 `cmake/workbench_sources.cmake`。既有不同内容的 CMake/预设/工具链/冲突源清单不覆盖，返回 `needs_manual`；startup/linker 列入 `protectedPaths`；不创建 `workbench.json`/`tool/build.py`。
  - `scripts/cmake_bootstrap.py` 与权威工作台逐字节同步；`scripts/cmake_source.py` 无改动（已支持 `.c/.s/.S` 扫描、exclude、includeDirs/includeVisibility）。
  - 文档更新 `SKILL.md` 版本 0.4.0、用途/限制/目录与契约；`references/workflow.md` 新增 §4.1（CLI、生成范围、失败边界、验证交 `toolchain`）及 §6/§7 检查项。
  - 测试：权威 `tests/test_cmake_bootstrap.py` 新增 4 项 flat 用例（plan/apply/重复 plan、缺真实启动链接、冲突根 CMake 不覆盖、libc/define 校验）；`tests/test_packaged_scaffold.py` 新增 1 项打包副本 flat apply 用例。
- Verified:
  - 红：权威新增 flat 用例因尚无 `--layout/--define` 全部失败；打包副本新增用例同步前因旧后端 `unrecognized arguments` 失败。
  - 绿：工作台 `.venv\Scripts\python.exe -B -m pytest -q tests/test_cmake_bootstrap.py tests/test_cmake_source_tool.py` → 28 passed；打包 skill `python -B -X utf8 -m unittest discover -s tests -p test_*.py -v` → 6 passed；两份 `cmake_bootstrap.py` SHA-256 一致（`a62a268cd75b1f76…`）。
  - 用当前工程源码的临时副本（未写当前工程）按显式宏 `STM32H743xx/USE_HAL_DRIVER/USE_PWR_LDO_SUPPLY/DEBUG/CMB_USER_CFG/USE_FULL_LL_DRIVER`、33 includeDirs、排除测试/CLI/缺 libcanard 的 DSDL 与 `dronecan_rx_app.c`/缺头文件的 `ll_bdma.c` 后，共 219 源文件；`cmake --preset Debug`、`cmake --build --preset Debug -- -j2` 均 exit 0，产出 `build/Debug/STM32H743.elf|.hex|.map`，链接用量 FLASH 77928 B/2 MiB、RAM 114824 B/512 KiB、RAM_D2 173248 B/288 KiB、RAM_D3 8320 B/64 KiB。
- Open: `flat-cubemx` 只实现本次确认的 flat/newlib-nano/RTT 可行路径；它不接受任意 CPU/FPU/libc，也不替调用者选择业务排除项或补 third-party 依赖。缺失的 `embedded_cli.h`/`canard.h` 及被排除文件没有被创建、删除或修改；当前工程实际写入与构建验证在工程侧记录。
- manifest: `40fa73146b15afbb`

## v0.3.1 — 2026-12-21 — 修复打包模板缺失/错误根路径、自定义 target 与模板错误处理

- Goal: 修复 `skills/cmake-scaffold` 作为独立副本使用时，S1 兼容配置在 plan 阶段因模板根路径错误而抛出 `FileNotFoundError` 的问题；同步修复自定义 target 被静默渲染为 `app`、不安全 target 名未校验、缺失模板直接 traceback、打包模板资产不完整等缺陷。
- Changed:
  - 权威来源 `D:\workspace\Project\embedded-tool-workbench`：`tools/cmake_bootstrap.py` 新增 `_resolve_template_root(base)`，优先 `<workbench>/templates/cortex-m7-minimal`，回退 skill 布局 `<base>/assets/minimal`；模板读取前检查普通文件并将 OSError/UnicodeError 转为受控 `ParseUnsupported`；`obj/CMakeLists.txt` 按已校验 target 渲染（`[A-Za-z_][A-Za-z0-9_.+-]*`），同步 project/add_executable/target_sources/TARGET_FILE 及 HEX/BIN 名；`_add_template_files` 先渲染全部、拒绝目标路径为目录等非普通文件。
  - `templates/cortex-m7-minimal/obj/CMakeLists.txt`：`project(embedded_app C ASM)` 改为 `project(app C ASM)`，使默认 S1 的 ELF、MAP、HEX、BIN 均围绕同一 target/project 命名；后端渲染自定义 target 时据此得到一致产物。
  - `skills/cmake-scaffold/scripts/cmake_bootstrap.py`：与权威工作台 `tools/cmake_bootstrap.py` 逐字节同步（CLI `apply --plan` 校验逻辑不变）。
  - `skills/cmake-scaffold/assets/minimal/`：从权威 `templates/cortex-m7-minimal/` 完整同步 11 个模板文件，补齐此前缺失的 `template.json`、`workbench.json`、`tool/build.py`，并更新 `cmake-source.json` 为 `sourceRoots/includeDirs/includeVisibility` 规范形状与 `obj/workbench_sources.cmake` 头/正文。`assets/overlay/cmake-source.json` 同步 `sourceRoots` 与空 `includeDirs/includeVisibility`。
  - `SKILL.md`、`references/workflow.md`：版本升 0.3.1；补充模板定位顺序/必需资产全集、target 渲染与合法字符、受控错误零写入、S1 产物 `obj/build/<mode>/<target>.elf|.hex|.bin|.map` 与 `embedded-tool` 清单对齐要求。
  - 测试：权威 `tests/test_cmake_bootstrap.py` 新增 4 项（必需模板全集、缺模板受控失败零写入、自定义 target 渲染、非法 target 拒绝）；skill 新增 `tests/test_packaged_scaffold.py` 5 项覆盖打包布局资产、双布局定位、S1 自定义 target plan/apply、幂等 apply、受控失败。
- Verified:
  - 红：权威测试新增 3 项失败（缺模板 FileNotFoundError、自定义 target 仍为 app、非法 target 返回 ready）；打包 skill 在同步前 `5 tests` 全部失败/报错。
  - 绿：`D:\workspace\Project\embedded-tool-workbench\.venv\Scripts\python.exe -B -m pytest -q tests/test_cmake_bootstrap.py tests/test_cmake_source_tool.py` → 24 passed（含 `test_s1_workbench_build_action_actually_builds` 实际使用 arm-none-eabi-gcc 构建）；skill `python -B -X utf8 -m unittest discover -s tests -p test_*.py -v` → 5 passed。
  - 打包副本临时工程实测：`--target STM32H743` 经 plan/apply 后 `cmake --preset Debug` 与 `cmake --build --preset Debug` 均 exit 0，产物为 `obj/build/Debug/STM32H743.elf|.hex|.bin|.map`。
  - 权威 `tools/cmake_bootstrap.py` 与 skill 副本 SHA-256 一致，`cmake_source.py` 两份仍一致；`templates/cortex-m7-minimal/` 与 skill `assets/minimal/` 11/11 文件逐字节一致。
- Open: 本次修复的是 S1 既有最小模板链路与打包缺陷，没有把真实平铺 CubeMX 工程伪装成模板兼容，也没有自动决定其源集合、include、宏、newlib/nano 或现有根级工具契约；当前 H743 工程仍需项目方确认这些输入后才能进入构建层接入。权威工作台改动已本地提交，框架仓库同步提交并推送单独记录。
- manifest: `c1c7ffe5f1ff0a13`

## v0.3.0 — 2026-12-21 — 同步 cmake-bootstrap 首次建立/适配后端

- Goal: 让 skill 与工作台共享 `cmake_bootstrap.py` 后端，覆盖 S1 无构建文档建立、S2 已有 CMake/CubeMX 首次适配，并明确构建验证归 `toolchain`。
- Changed:
  - 新增 `scripts/cmake_bootstrap.py`（与工作台 `tools/cmake_bootstrap.py` 同源）：`detect` / `plan` / `apply`，含 `planId`/输入哈希校验、受保护路径、回滚与 fail-closed CMake 解析。
  - 同步 `scripts/cmake_source.py` 到工作台权威版本：`sourceRoots` 列表、`includeVisibility`、旧单数 `sourceRoot` 兼容读取；旧 minimal 清单用当前渲染器重生成，统一 `_CMAKE_PROJECT_ROOT`。
  - `SKILL.md`、`references/workflow.md` 更新 S1/S2/CubeMX 流程、S2 源清单所有权切换、已有文件权威/覆盖规则、工作台配置配对规则、构建验证交 `toolchain`、首版不支持 Keil/EIDE/Makefile；`SKILL.md` 版本升到 `0.3.0`。
- Verified: `scripts/check_skill_log.py` 校验通过（15 files，manifest `a228466289d733c6`）；工作台 `pytest -q` 74 passed（含新增 `tests/test_cmake_bootstrap.py`）。
- Open: 工作台/主工程改动未提交 Git；S1 仅支持模板兼容 Cortex-M7/arm-none-eabi/hard-float 配置，其他 MCU 后续扩展。
- manifest: `a228466289d733c6`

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
