# 项目配置契约（configVersion 1）

本文件属于框架副本，定义 `project-memory.json` 的 schema、路径解析、安全约束和接入方式。
它不承载任何项目的知识分类、板级事实或 AI 授权规则；那些内容属于项目自己的
`projectRules` / `aiPolicy`（当前工程暂由 `doc/memory/RULES.md` 与
`doc/memory/AI_REVIEW.md` 承担，阶段 B 再拆分）。

**实施状态：**阶段 A（配置化 + `validate-config` + 路径安全 + 不同目录布局验证）与
固定版本完整包（`VERSION` / `MANIFEST.sha256` / 通用 `docs/` / 通用模板 / `verify-package` /
幂等 `init`）已实施；复制清单见 `PORTING.md`，升级见 `UPGRADE.md`，AI 调用见 `USAGE.md`。
阶段 B（项目规则与 AI 策略正式分层）、D（harness 接入与第二项目真实试用）尚未实施；
仍不启用框架级策略执行，不改变候选格式或现有自动化任务。

## 1. 配置发现顺序

所有命令接受 `--repo-root` 与 `--config`；`--date` 必须显式传入，不从当前目录或主机时区推断。

1. 提供 `--config` 时：绝对路径直接使用；相对路径按 `--repo-root` 解析（**不是** shell 当前目录）。
   配置文件必须位于仓库根之内；文件不存在时以退出码 2 失败，**不**回退 legacy。
2. 未提供 `--config` 时：若 `<repo-root>/project-memory.json` 存在则自动加载。
3. 两者都没有时：普通命令回退内置 legacy 布局并向 stderr 输出弃用提示；
   `validate-config` 以退出码 2 失败（它必须校验真实配置）。

`--config` 是可选的，但推荐所有 harness 显式传入。legacy 回退的**弃用周期**：阶段 A~C
（自 2026-12-10 起）；阶段 D 起配置成为必需，内置 legacy 路径移除。legacy 布局与当前工程
配置逐字节等价，仅用于兼容尚未迁移的调用方与既有测试夹具。

## 2. Schema

顶层为 JSON 对象；**未知字段一律拒绝**（fail-closed），避免拼写错误被静默忽略。

| 字段 | 类型 | 必填 | 默认 | 语义 |
| --- | --- | --- | --- | --- |
| `configVersion` | int（非 bool） | 是 | — | 必须为 `1` |
| `formatVersion` | string | 是 | — | 必须为 `daily-review-v1` 或 `daily-review-v2`（候选与 context 清单格式一致） |
| `frameworkVersion` | 非空 string | 否 | — | 阶段 C 起用于校验框架副本兼容性；本阶段仅做类型校验 |
| `paths` | object | 是 | — | 见下表 |
| `review` | object | 否 | 见 §4 | 项目审核策略，阶段 A 只校验/记录，不执行 |
| `schedule` | object | 否 | 见 §5 | harness 调度提示元数据，框架不调度 |

`paths` 字段（全部为仓库相对 POSIX 路径）：

| 字段 | 类型 | 必填 | 默认 | 用途 |
| --- | --- | --- | --- | --- |
| `memoryRoot` | string | 是 | — | `pending/` / `staging/` / `reviewed/` / `.runtime/` 的父目录 |
| `worklogRoot` | string | 是 | — | 当日日志目录；日志为 `<worklogRoot>/YYYY-MM-DD.md` |
| `worklogIndex` | string | 是 | — | 工作日志时间线索引 |
| `formalIndexes` | string[] | 是 | — | 项目正式知识索引，可多个，也可为空数组 |
| `projectRules` | string | 否 | `<memoryRoot>/RULES.md` | 项目规则文件，进入 `prepare` 输入清单 |
| `candidateTemplate` | string | 否 | `<memoryRoot>/templates/daily-review.md` | 候选模板，进入 `prepare` 输入清单 |
| `aiPolicy` | string | 否 | `<memoryRoot>/AI_POLICY.md` | 项目 AI 策略（审核主体与授权边界），不进入输入清单；与框架内通用 `docs/AI_REVIEW.md` 不是同一文件 |
| `memoryIndex` | string | 否 | `<memoryRoot>/INDEX.md` | 分类导航，阶段 A 不进入输入清单 |
| `status` | string | 否 | `<memoryRoot>/STATUS.md` | 当前状态视图，阶段 A 不进入输入清单 |

`validate-config` 不要求上述文件都已存在（新项目可先建骨架再补内容）；`prepare` 会检查它
实际需要的输入文件。

## 3. 路径解析与安全

- 所有配置路径相对**仓库根**解析，与调用方工作目录、harness 会话目录无关。
- 拒绝：空值、非字符串、反斜杠、绝对路径、盘符（`C:`）、UNC、`file://`、`..` 段、
  空路径段、`.` 段、结尾斜杠。
- 已存在路径及其祖先若经符号链接 / Windows junction 指向仓库根之外，
  `safe_path()` 以退出码 3 拒绝；`prepare` 的 `--include`、清单内来源文件同样经过该检查。
- 配置文件自身也必须位于仓库根之内。
- 运行态（active 指针、journal、事务副本）写入 `<memoryRoot>/.runtime/`，
  由项目自行忽略；框架副本目录不写任何运行状态。

`prepare` 的默认输入集由配置推导，按仓库相对路径 UTF-8 字节升序写入清单：

```text
projectRules, candidateTemplate, formalIndexes[], worklogIndex,
<worklogRoot>/YYYY-MM-DD.md
```

加上显式 `--include` 的额外来源（去重）。不打包完整仓库 diff，也不递归收集知识库。
当前工程配置推导出的集合与改造前的硬编码集合完全相同，因此 v1 上下文包输出逐字节不变。
`formatVersion=daily-review-v2` 时，`prepare` 额外解析当日日志的 `- 知识：<path>#anchor`
指针与显式 `--target`，在展示区输出「目标快照（非证据）」（锚节内容 + 节哈希，不进清单）；
`formalIndexes` 与 `worklogIndex` 仍列入清单并参与哈希对照，但展示区不嵌入其正文（只列一行说明）。

## 4. review（阶段 A 只记录）

| 字段 | 默认 | 允许值 |
| --- | --- | --- |
| `mode` | `human_required` | `ai_authorized` / `human_required` / `ai_then_human` |
| `noLogBehavior` | `silent` | `silent` / `report` |
| `allowFormalKnowledgeUpdate` | `false` | bool |
| `allowFirmwareChanges` | `false` | bool |
| `allowGitCommit` | `false` | bool |

三个 `allow*` 默认关闭；需要扩大权限必须由项目策略显式允许。阶段 A 的 CLI **不执行**这些
策略：它不改变审核主体、不写正式知识、不改固件、不提交 Git。当前工程配置为
`ai_authorized` + `allowFormalKnowledgeUpdate: true`，只是记录 2026-12-09 已生效的既有授权，
不扩大授权范围。精确状态转换与人工确认留痕属于方案 §12 待细化项。
`noLogBehavior=silent` 的框架语义只约束“当日无日志时不生成新候选”；`review.mode`
与项目 `AI_REVIEW` 仍要求先审核已有的 active 候选（2026-12-17 起；v1 旧流程曾整次跳过）。
`verify-package` 校验 `VERSION` 与 CLI 版本一致；配置的 `frameworkVersion` 必须在
`compatibleFrameworkVersions` 内（当前框架 `1.1.0` 兼容 `1.0.0`/`1.1.0`）。

## 5. schedule（提示元数据）

`timezone`（非空字符串，默认 `UTC`）、`time`（`HH:MM` 24 小时制，默认 `21:00`）、
`owner`（非空字符串，默认 `harness`）。框架不读取时钟、不创建任务；实际触发日期与时间由
harness 适配器决定并显式传入 `--date`。当前工程记录的是仓库外 Codex 本地任务的既有约定，
阶段 A 不修改该任务。

## 6. 命令

```text
python tool/project_memory/project_memory.py verify-package [--package-dir <framework-dir>]
python tool/project_memory/project_memory.py init --repo-root <new-repo> --dry-run
python tool/project_memory/project_memory.py init --repo-root <new-repo>
python tool/project_memory/project_memory.py validate-config --repo-root . --config project-memory.json
python tool/project_memory/project_memory.py prepare --repo-root . --config project-memory.json --date YYYY-MM-DD
```

`validate-config` 输出补全默认值后的规范化 JSON（含 `configSource` 与 `legacyMode`）。
`verify-package` 校验框架副本完整性；`init` 校验包后只创建不覆盖地生成配置模板与目录骨架，
`--dry-run` 不写任何字节。退出码沿用共用表：0 通过；2 配置缺失/文件不存在；
3 schema、枚举或路径无效；4 包不完整（失败关闭）；5 JSON/编码/IO 内部错误。
任何命令在配置无效时都失败关闭，不会静默改用另一套路径。

配置中的 `frameworkVersion`（可选）必须落在框架 `VERSION` 的 `compatibleFrameworkVersions`
内，否则 `validate-config` 以退出码 3 拒绝；升级时的兼容检查见 `UPGRADE.md`。

## 7. 新项目最小接入

1. 复制整个 `tool/project_memory/` 目录（离线、仅标准库），排除 `__pycache__/` 与 `*.pyc`。
2. 运行 `verify-package` 确认完整包，再运行 `init --dry-run` 预览、`init` 生成配置模板与骨架。
3. 按项目习惯编辑 `project-memory.json`（例如 `knowledge/memory`、`notes/logs`），补写项目规则与 AI 策略。
4. 运行 `validate-config`；开发时按项目规则追加当日日志（`init` 不创建日志）。
5. 由任一 harness 按 `USAGE.md` 跑 `prepare` → 候选 → `check` → `publish` →（审核）→ `archive` / `status`。
   `pending/` / `staging/` / `reviewed/` / `.runtime/` 全部落在项目自己的 `memoryRoot` 下。

阶段 A 的验收基线：项目 A（当前 `doc/` 布局）与项目 B（完全不同布局）使用同一份框架副本，
仅改变配置即可跑通全流程；不同 harness 的合法候选由同一个 `check` 接受。

## 8. 未决事项

对应 `doc/plans/2026-12-09-project-memory-portable-framework.md` §12。已初步落地：
维护源暂取「当前工程 `tool/project_memory/` 就地演进」，发布版本以 `VERSION` +
`MANIFEST.sha256` 标识；未知字段策略本阶段取严格拒绝。

仍待定案：`reviewMode` 精确状态转换与人工确认留痕、`.runtime` 锁与并发、
`--config` 兼容周期结束点、项目 RULES/模板字段向框架/项目双层规范的正式迁移、
harness 读取项目配置如何避免 prompt 与文件规则漂移，以及是否拆出独立维护仓库。
这些事项不因阶段 A / 完整包实施而视为已定案。
