# 新工程记忆系统搭建流程（详细版）

本文件是 `SKILL.md` 主流程的详细执行规范。占位符：`<framework>` = 目标工程内框架副本目录
（通常为 `<repo>/tool/project_memory/`），`<repo>` = 目标仓库根，`<skill>` = 本 skill 目录。

## 前置条件

- 确认 Python 3 可用（框架仅依赖标准库）。
- 确认 `<repo>` 的绝对路径；路径不明确时先询问，不猜测。
- 确认目标工程是否已有 `project-memory.json` 或 `doc/memory/`、`tool/project_memory/`；
  已有则按「只创建不覆盖」原则处理，绝不覆盖项目数据。
- 确认本 skill 的 `assets/framework/` 是完整发布包（第 2 步校验）。

## 步骤 1 — 复制框架副本

把 `<skill>/assets/framework/` 完整复制到 `<repo>/tool/project_memory/`，排除
`__pycache__/`、`*.pyc`、临时文件。

禁止复制：当前工程或任何工程已有的 `project-memory.json`、`doc/` 下的日志/候选/归档/专题、
`.workbuddy/memory/`、定时任务配置、`tool/memory/`。
`tool/memory/` 是 ELF/DWARF/MAP + OpenOCD/pyOCD 的固件目标内存读取工具，与记忆系统无关。

## 步骤 2 — 校验完整包

```text
python <framework>/project_memory.py verify-package --package-dir <framework>
```

期望退出码 0、输出 `ok: true` 与 `files: 14`。非 0 时停止，不继续安装。

## 步骤 3 — 预览初始化计划

```text
python <framework>/project_memory.py init --repo-root <repo> --dry-run
```

阅读 `create` / `existing` 列表；确认不会覆盖任何已有文件。`--dry-run` 不写任何字节。

## 步骤 4 — 执行初始化

```text
python <framework>/project_memory.py init --repo-root <repo>
```

`init` 幂等、只创建不覆盖；生成中立 `memory/` + `logs/` 配置模板、规则/策略/索引/状态占位文件、
`pending/` `staging/` `reviewed/` `.runtime/` 空目录，并追加 `<memoryRoot>/.runtime/` 到 `.gitignore`。
它不创建当日工作日志、候选、项目事实，也不创建定时任务。

## 步骤 5 — 按项目习惯调整配置与规则

编辑 `<repo>/project-memory.json`（字段见 `configuration.md`），补写 `projectRules` 与 `aiPolicy`。
目录布局可自由改成 `knowledge/memory`、`notes/logs` 等，无需改框架源码。

## 步骤 6 — 把写日志规则写入目标工程规则文件

在 `<repo>/AGENTS.md`（或等价的项目规则文件）加入「substantial 任务写日志 + 同轮同步双索引」
的规则，模板见 `configuration.md`。**缺少这一步，目标工程的 AI 不会主动记录，整套系统会空转。**

## 步骤 7 — 校验配置并跑通首轮整理

```text
python <framework>/project_memory.py validate-config --repo-root <repo> --config project-memory.json
python <framework>/project_memory.py status --repo-root <repo>
```

首轮整理交由 AI 按 `<framework>/docs/USAGE.md` 执行：
`prepare`（v2 可带 `--target`，从当日日志 `知识：` 指针生成目标锚快照）→ 生成候选
（v2 为带目标锚节/关系/正文块的补丁）→ `check` → `publish` → 第二轮证据复核 →
更新唯一正式落点（v2 按 `<!-- mem:ID -->` 幂等写入目标锚节）与索引 → `archive` → `status`。
手动命令序列与字段契约见 `<framework>/docs/SPEC.md`。

## 步骤 8 — 报告

列出：创建/跳过文件清单、上述命令及退出码、`status` 结果（正常应为 `active=null`、
`journals=[]`）、以及仍需项目方决定的四件事（目录布局、项目规则、AI 策略、调度）。

## 共用退出码

| 码 | 含义 | 处理 |
| --- | --- | --- |
| 0 | 通过 | 继续 |
| 2 | 参数错误 / 输入或配置缺失 / 当日无日志 | 补齐输入；无日志按 `noLogBehavior` 只跳过生成新候选（已有 active 仍审），不伪造候选 |
| 3 | 格式、字段、引用、摘要、状态或配置无效 | 按报错字段修正，不手改摘要绕过 |
| 4 | 目标冲突、受保护、指针损坏、事务未恢复、包不完整 | 失败关闭；先 `recover` 或人工裁决，不手工移动文件 |
| 5 | 内部错误 | 保留现场并报告 |

## 失败与禁止

- 包不完整、`init` 报冲突、`validate-config` 失败时立即停止，不继续后续步骤。
- 禁止修改固件、Git commit/push、调用外部模型 API、覆盖已有文件、跳过 `--dry-run`、
  自动创建定时任务、把框架文件写进项目数据目录。
- 禁止把 harness 会话状态、机器绝对路径或 secret 写进候选或上下文包。

## 验收清单

- `verify-package` exit=0；`validate-config` exit=0。
- `init` 第二次运行 `create: []`，已有规则/归档字节不变。
- `prepare → check → publish → archive → status` 全通，`status` 为 `active=null`、`journals=[]`。
- 目标工程当天日志有 substantial 任务条目，且 `worklogIndex` 与 `formalIndexes` 与之对应。
- `.gitignore` 含 `<memoryRoot>/.runtime/`；`.runtime/` 未入库。
