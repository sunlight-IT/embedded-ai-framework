# embedded-ai-framework

嵌入式工程的 AI 开发框架：把 **角色卡（agents）** 与可独立调用的 **能力 skills** 放在一个独立仓库中。需要使用框架的工程把本仓库拉取到自己的 `.agents/`，再由拉取框架的 AI 根据工程内容完成初始化。

本仓库不包含任何具体工程的源码、构建目录、项目规则、工程记忆或本机 AI 配置，也不提供一键安装/初始化脚本。

## 仓库内容

```text
agents/                 角色卡与 lead 编排规则
skills/                 可独立调用的能力 skills
├─ cmake-scaffold/      首次建立或适配 CMake 构建工程
├─ embedded-tool/       构建、烧录、RTT、目标内存、clangd 与 codegraph
├─ hardware-intake/     原理图/硬件资料 → hardware-description.json
└─ project-memory/      工程记忆系统
.gitattributes          文本统一 LF，保证 skill manifest 跨平台一致
```

## 角色卡

| 文件 | 职责 |
| --- | --- |
| `agents/README.md` | lead 编排规则、角色派发与协作约束 |
| `agents/hardware-intake.md` | 原理图与硬件解析 |
| `agents/cmake-builder.md` | 首次建立、适配或修复 CMake 构建工程 |
| `agents/driver.md` | 驱动与组件代码、日常源清单维护 |
| `agents/toolchain.md` | 构建、烧录与 RTT 验证 |
| `agents/project-memory.md` | 工程记忆系统的整理与审核 |

## 在工程中拉取

在目标工程根目录执行：

```powershell
git submodule add git@github.com:sunlight-IT/embedded-ai-framework.git .agents
git submodule update --init --recursive
```

拉取后，目标工程会得到：

```text
<目标工程>/
├─ AGENTS.md                  工程自己的规则与角色指针
└─ .agents/                   本仓库作为 submodule 的内容
   ├─ agents/
   └─ skills/
```

本仓库根目录就是目标工程 `.agents/` 的内容，因此 submodule 路径使用 `.agents`，不需要额外映射。

- 如果目标工程不是 Git 仓库：把本仓库内容复制为 `<目标工程>/.agents/`，后续手动更新即可。
- 如果目标工程的 `.gitignore` 忽略了 `.agents/`：为 submodule 路径添加例外，或按团队约定提交 `.gitmodules` 与 gitlink。

## 初始化

框架不附带初始化脚本。拉取后由 AI 根据目标工程的实际情况完成初始化：

1. 阅读目标工程的 `AGENTS.md`；如果不存在，按工程实际情况建立，只把本框架的角色卡指针写入，不要把其他工程的规则或配置整份复制过来。
2. 阅读 `.agents/agents/README.md`，由 lead 按任务需要派发角色；需要哪个角色就读对应角色卡。派发遵守其中的「派发预算与复用」：默认少派、同角色复用、多场景串行。
3. 角色按角色卡的“必须加载的 skill”说明，使用 `skill` 工具加载对应能力 skill，并按该 skill 的说明工作。
4. 如果目标工程需要工程记忆系统，按 `.agents/skills/project-memory/SKILL.md` 初始化记忆目录、配置与规则。
   `project-memory init` 的统一默认布局是根 `project-memory.json` + `memory/` + `logs/`；实际路径只读该项目配置，角色卡不假定 `doc/`、`docs/` 或固定工具目录。
5. 目标工程自己的构建定义、源码目录、文档索引和配置文件由对应 skill 按该工程实际情况创建；本框架仓库不预置这些内容。
6. 初始化中凡需项目方/用户决定的事项（至少包括构建层接入路线与参数、参与编入的模块范围），由 lead 按 `.agents/agents/README.md` 的「初始化确认提问（lead → 用户）」发起结构化选项提问；未获用户明确选择前保持 `needs_input` 与零写入。

新工程接入 CMake 构建层时，`cmake-builder` 先只读盘点候选模块，并按 `.agents/agents/README.md` 的「初始化确认提问（lead → 用户）」准备建议材料；由 lead 发起结构化选择，取得用户对参数与编入模块的明确确认后才生成构建文件。未经确认不生成构建文件。真实工程适配默认使用 `newlib-nano`（`cmake-scaffold` 的 `flat-cubemx` 在省略 `--libc` 时默认生效，生成 `--specs=nano.specs` 且不使用 `-nostdlib`）；用户明确选择其他 libc 超出当前路径范围时报告 `out_of_scope`，不静默替换。

## Team 初始化触发提示词

在目标工程根目录启用 Agent Teams 后，向 lead 发送：

```text
克隆git@github.com:sunlight-IT/embedded-ai-framework.git，并且初始化这个team和工程
```

本次团队与工程初始化即由该提示词触发；后续由 lead 按 `.agents/agents/README.md` 的「初始化确认提问（lead → 用户）」向用户确认构建参数与编入范围，再按角色卡流程推进。

初始化过程中的多角色派发同样遵守 `.agents/agents/README.md` 的「派发预算与复用」：小任务 lead 直接做，同角色复用同一 teammate，重复测试串行，不按场景批量新建 teammate。

## 更新

在目标工程中更新到框架的较新提交：

```powershell
git submodule update --remote .agents
```

确认后提交目标工程的 submodule 指针变化即可。也可以显式检出某个 tag 或 commit，让工程固定使用该版本。

## 校验 skill

在仓库根目录可以运行各 skill 自带的日志校验：

```powershell
python -B skills/cmake-scaffold/scripts/check_skill_log.py
python -B skills/embedded-tool/scripts/check_skill_log.py
python -B skills/project-memory/scripts/check_skill_log.py
```

## 边界

- 本仓库只维护角色卡与 skills，不维护任何具体工程。
- 不包含 firmware 源码、`CMakeLists.txt`/链接脚本、`.embedded-tool/`、`project-memory.json`、`doc/`/`docs/` 工程文档、工作台配置或记忆归档。
- 不包含安装器、初始化脚本或模板文件；初始化由 AI 阅读本仓库和目标工程内容后完成。
- 具体工程的状态留在各自的仓库中，不要反向写入本仓库。
