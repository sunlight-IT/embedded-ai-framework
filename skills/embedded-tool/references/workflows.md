# 工作流

所有流程共用同一节奏：**绑定工程 → 自检 → 展开计划 → 分步执行 → 分档判读**。跳过前两步的执行不符合本 skill 口径。

## 0. 接入新工程（一次性）

```bash
python <skill>/scripts/init_project.py --root <工程根> --profile stm32h743-example
# 编辑 <工程根>/.embedded-tool/project.json
python <skill>/scripts/init_project.py --root <工程根>
python <skill>/scripts/check_portability.py --root <工程根>
```

渲染产物含本机绝对路径，换机器后重新执行第 2 条命令。工程需自带 `CMakePresets.json` 与工具链文件。

## 1. 每次开工

```bash
python <skill>/scripts/toolchain_route.py --root <工程根> --check
python <skill>/scripts/run_tool.py <能力> --root <工程根> --dry-run
```

自检输出含配置层、母版路径、每个能力展开后的命令与 cwd、依赖、产物时间戳一致性、已知坑。存在 `error` 时停止；`warning` 逐条说明影响面。

## 2. 编译

1. `run_tool.py build --root <工程根> --dry-run` 核对命令与 cwd。
2. 执行；按退出码与产物路径判读。
3. 切换模式用 `--set mode=Release`，大小写由路由归一化为预设允许值。
4. 需要检查编译数据库或生成 `.clangd` 时单独跑 `run_tool.py clangd`（`setup` / `check`），两者都不参与构建，**不要**当构建门禁。代码索引用 `run_tool.py codegraph`。

## 3. 烧录

1. 确认 `probe.defaultAdapter`、`targetConfig`、HEX 产物存在。
2. `run_tool.py flash --root <工程根> --dry-run`。
3. 执行；成功必须同时满足退出码 0 与 `Verified OK` + `Resetting Target`。
4. 无产物输出；报告探针、后端、烧录文件路径。

## 4. 串联验证

1. `run_tool.py verify --root <工程根> --dry-run`，或直接用母版：
   `python <skill>/assets/tool/verify.py --dry-run --config <render>/verify.json`。
2. 确认阶段命令顺序（build → flash → rtt）与 `tool_root` 指向母版。
3. **不要整体无人值守执行**：末阶段是长驻 RTT 采集。优先按第 2/3/5 节分步执行，每步单独判读。
4. 若确需整体执行，须显式给超时或人工在场，并声明 RTT 阶段如何终止。

## 5. RTT 采集

1. `run_tool.py rtt --root <工程根> --dry-run` 核对端口/通道/日志路径。
2. 长驻能力默认拒绝；用 `--timeout <秒>` 或 `--yes-long-running` 授权。
3. `--port` 与 `--channel` 必须成对给出（多通道配置下）。
4. 结束方式：超时或 Ctrl+C。两者都是正常终止，不要判为失败。
5. 日志追加写，长期运行会累积大文件；需要历史片段时按时间窗口截取，不要整文件加载。

## 6. 在线内存读取

1. 确认 ELF/MAP 与板上运行镜像一致（路由自检会比对时间戳）。
2. `run_tool.py memory --root <工程根> --set subcommand=symbols --dry-run`。
3. 执行并按退出码语义判读（0/2/3/4/5/6）。
4. `watch` / `running` 模式属于长时间或 nonAtomic 读取，单独声明。

## 7. 失败排查

1. 重跑 `toolchain_route.py --check`，区分配置层、依赖层、产物层问题。
2. 查 [troubleshooting](troubleshooting.md)。
3. 涉及工具版本差异时跑 `sync_tools.py --from-project <工程根> --check`。

## 8. 分档报告

对每个已执行能力分别陈述：命令与 cwd、退出码、成功/失败标记命中、产物路径、警告。禁止合并成一句「验证通过」。硬件结论必须区分「命令执行成功」与「板上行为已验证」。
