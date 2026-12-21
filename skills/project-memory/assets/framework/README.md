# project_memory：工程记忆系统通用工具

仅使用 Python 3 标准库，不绑定任何 harness、不调用模型 API、不持有密钥、不修改固件。
通用配置契约见 `docs/CONFIGURATION.md`；候选字段、摘要与状态机由框架 CLI 与项目候选模板共同定义。
项目规则、候选模板、AI 策略及全部路径由 `project-memory.json` 指向；框架不假定任何项目的
`doc/`、`docs/`、工具目录或 harness 专属路径。

**统一默认布局：** 新项目运行 `init` 时默认在仓库根写入 `project-memory.json`，并创建
`memory/`（`memoryRoot`，含 `RULES.md`、`AI_POLICY.md`、`templates/daily-review.md`、
`INDEX.md`、`STATUS.md`、`pending/`、`staging/`、`reviewed/`、`.runtime/`）与
`logs/`（`worklogRoot`，含 `INDEX.md`）。`formalIndexes` 默认为空数组；实际路径一律以配置为准。

## 1. 职责边界

| 命令 | 确定性职责 | 不做什么 |
| --- | --- | --- |
| `prepare` | 收集上下文包（输入清单 + 摘要） | 不写候选、不选 pending/staging、不发布 |
| `check` | 校验结构/字段/状态/摘要/路径引用 | 不验证语义真伪、不执行迁移 |
| `publish` | 首次发布事务（INITIAL_PUBLISH） | 不采纳知识 |
| `replace` | 替换授权后的两阶段事务 | 不代表知识采纳 |
| `reject` | 拒绝 staged 草稿（REJECT_STAGED） | 不动 active pending |
| `archive` | 知识审核完成后，将 candidate/context 成对事务归档到 `reviewed/` | 不改正式专题、不同步索引 |
| `recover` | 崩溃恢复 / 重建 active 指针 | 不生成结论 |
| `status` | 打印 active 与目录状态 | 只读 |
| `validate-config` | 校验项目配置并输出规范化结果 | 不执行审核策略、不调度 |
| `verify-package` | 校验固定版本框架副本（`VERSION` + `MANIFEST.sha256`） | 不读写项目数据 |
| `init` | 幂等生成项目配置模板与目录骨架（`--dry-run` 可预览） | 不覆盖已有文件、不写项目事实、不建定时任务 |

本目录整体即**固定版本框架发布包**（项目可直接使用随 skill 的副本，只有明确需要时才整体
vendor 到项目选定目录），发布文件以 `MANIFEST.sha256` 为准，
完整包结构、复制清单与升级步骤见 `docs/PORTING.md` / `docs/UPGRADE.md`；AI 调用入口见 `docs/USAGE.md`。
排除 `__pycache__/` 与 `*.pyc`。

语义归纳（生成候选）、逐条证据审核、正式专题与索引的修改，均由调用它的 AI/harness 完成；
审核主体与授权边界由项目 AI 策略文件（配置的 `aiPolicy`）决定。本工具不做语义判断，
因此 `check` 通过不构成知识审核通过。

## 2. 命令与参数

```text
python <framework>/project_memory.py verify-package [--package-dir <framework-dir>]
python <framework>/project_memory.py init --repo-root <path> --dry-run
python <framework>/project_memory.py init --repo-root <path>

python <framework>/project_memory.py validate-config \
    --repo-root <path> --config project-memory.json

python <framework>/project_memory.py prepare \
    --repo-root <path> --date YYYY-MM-DD [--include <repo-relative-path>]... \
    [--target <path>.md#<anchor>]... [--output <path>]

python <framework>/project_memory.py check \
    --repo-root <path> --context <context.md> <candidate.md>

python <framework>/project_memory.py publish \
    --repo-root <path> --candidate <path> --context <path>

python <framework>/project_memory.py replace \
    --repo-root <path> --candidate <staged.md> --context <staged.context.md>

python <framework>/project_memory.py reject \
    --repo-root <path> --candidate <staged.md> --context <staged.context.md> \
    --reason <text> --confirmer <text> --confirm-time <text>

python <framework>/project_memory.py archive --repo-root <path>
python <framework>/project_memory.py recover --repo-root <path>
python <framework>/project_memory.py status  --repo-root <path>
```

所有命令均可附加 `--config <path>`：相对路径按 `--repo-root` 解析，配置文件须在仓库根之内；
未提供时自动读取 `<repo-root>/project-memory.json`。两者都不存在时普通命令在**显式弃用期**内
回退内置 legacy 布局（stderr 有提示，弃用周期见 `docs/CONFIGURATION.md` §1），
`validate-config` 则直接以退出码 2 失败。

`replace` 与 `reject` 仅接受配置 `memoryRoot` 下 `staging/` 的候选和配对 context；目标必须位于
同一 staging 目录。拒绝、替换与归档均不得覆盖 `reviewed/` 已存在的记录。

- `--repo-root` / `--config` / `--output` / `--context` / `--candidate` 是本地路径参数，可以是绝对路径；
  **上下文包与候选文件正文内**不得出现机器绝对路径、UNC 或 `file://`。
- 配置内所有路径都是仓库相对 POSIX 路径；拒绝绝对值、盘符、UNC、`..` 段与符号链接越界，
  `prepare` 的 `--include` 与清单内来源文件同样经过该检查。
- `prepare` 默认输入集由配置推导：`projectRules`、`candidateTemplate`、`formalIndexes[]`、
  `worklogIndex`、`<worklogRoot>/YYYY-MM-DD.md`；所有输入（含 `--include`）统一按仓库相对路径
  UTF-8 字节升序排列；输入完全由配置推导，不依赖某个工程的固定文档目录。
  当日日志不存在时以退出码 2 报「无日志」，不生成上下文。
- `formatVersion=daily-review-v2` 时：`prepare` 另解析当日日志的 `- 知识：<path>#anchor`
  指针（及显式 `--target`），在展示区输出「目标快照（非证据）」（锚节内容 + 节哈希，不进清单）；
  `formalIndexes` 与 `worklogIndex` 只在清单列路径+哈希，正文不嵌入（仍参与来源哈希对照）；
  上下文清单行 `format-version=` 与候选 `格式版本` 须一致（v1/v2 均可被 `check` 读取）。
- `init` 默认创建 `memory/` + `logs/` 布局（见开头）并只创建不存在的文件/目录，可重复运行；
  `--dry-run` 输出计划且不写任何字节。
  不创建当日日志、候选或项目事实，不改已有规则/归档，并把 `<memoryRoot>/.runtime/` 追加到项目 `.gitignore`。
  配置中的 `frameworkVersion`（可选）必须落在 `VERSION` 的兼容范围内。
- `verify-package` 校验 `VERSION` 与 CLI 版本一致、MANIFEST 每行哈希匹配、无未登记发布文件；
  包不完整时以退出码 4 失败关闭，`init` 也会先执行该校验。`--package-dir` 可指向任意副本。
- `prepare` 默认写标准输出；`--output` 独占创建，目标已存在以退出码 4 失败。
  上下文包正文统一 LF，但**清单哈希基于输入文件原始字节**，因此 Windows CRLF 输入不会破坏摘要。

### 共用退出码表

| 码 | 含义 |
| --- | --- |
| 0 | 通过 |
| 2 | 参数错误 / 输入不存在 / 当日无日志 / 配置文件缺失 |
| 3 | 格式、字段、引用、摘要、状态或配置校验失败 |
| 4 | 目标已存在 / 受保护 / active 指针缺失或损坏 / 事务未恢复（一律失败关闭） |
| 5 | 内部错误（JSON、编码、IO；含测试注入的崩溃） |

## 3. 上下文包物理格式

格式版本行取 `daily-review-v1` 或 `daily-review-v2`（须与候选一致）。上下文包末尾的固定哨兵区块是清单的唯一权威：

```text
----- BEGIN MEMORY CONTEXT MANIFEST -----
memory-context-v1
source-date=YYYY-MM-DD
format-version=daily-review-v2
<repo-relative-posix-path>\tsha256:<64 lowercase hex>
----- END MEMORY CONTEXT MANIFEST -----
```

哨兵行之间的字节即「清单完整字节串」，`context` 摘要对其计算 SHA-256；展示区不参与摘要。
`check` 从该区块重算摘要、核对来源文件哈希（pending/staging 对照工作树，`reviewed/` 归档依配对快照），
并拒绝清单外证据引用。

## 4. 候选摘要与确认字符串

- `candidate` 摘要按 `<LIFECYCLE>` 占位规则计算：文件头摘要/状态/替换确认字段、条目状态、
  整个 `### 处置记录` 块与无候选块的文件级处置字段整行替换为固定占位符后，对规范化 UTF-8 字节串
  求 SHA-256。改提案正文必变摘要；只改状态/确认/处置记录不变。
- reviewed 条目与无候选结果的完整确认字符串必须逐字等于当前日期、修订号、context 摘要和 candidate 摘要计算出的确认串；`superseded` 项保留触发替换事务时的授权确认串，并单独校验其格式。
- 完整确认字符串 `daily-YYYY-MM-DD@N; context=sha256:<...>; candidate=sha256:<...>`
  必须写入 `- 替换确认字符串：`（文件级替换）或 `- 确认字符串：`（条目级 / 无候选文件级）。
- 证据状态多项并列用 `、`（或 `,` / `;`）分隔；枚举值 `用户/日志报告` 本身含 `/`，
  `check` 不把 `/` 当作并列分隔符，不要写成 `源码分析/主机测试`。
- 候选文件名的 `.rN` 是路径版本标识：带 `.rN` 时文件头 `修订号` 必须等于 N；
  canonical `pending/YYYY-MM-DD.md` 不带修订号，替换事务复用该路径后允许逻辑修订号 > 1。
- `daily-review-v2` 条目为补丁：字段 `关系`（新增/修正/重复/取代）、`目标`（`path#anchor`）、
  `目标快照`（目标锚节 sha256，`新建`≠无 时为 `-`）、`新建`（无/节/文档），正文在 `### 正文块`；
  取消「候选总结/注意事项」。目标须在配置的 `memoryIndex` 主题路由注册表登记且锚节存在
  （`新建` 声明例外）；目标文档不得作为证据来源进入清单；pending/staging 的 `目标快照`
  须等于当前锚节哈希（变化即报过期，需重新 `prepare`）。`新增/修正/取代` 的正文块必须含
  `<!-- mem:<条目ID> -->` 幂等标记；`重复` 正文块须为「无」且不写正文。`daily-review-v1`
  旧归档仍按原字段只读校验，项目新候选使用配置的 `formatVersion`。

## 5. 事务与崩溃恢复

`.runtime/active.json` 是本机运行态（`.gitignore` 忽略），保存唯一 active pending 的
`path / candidateId / revision / ctxHash / candHash`。`.runtime/txn/<id>/journal.json` 记录事务阶段。

- `INITIAL_PUBLISH`：`prepared`（journal + txn 副本）→ `committed`（active 原子创建，唯一提交点）
  → candidate / context 两次 rename → `done` → 清理。**提交点前崩溃回滚并保持无 active**；
  提交点后崩溃由 `recover` 补完 rename。
- `REPLACE`：`prepared`（副本 + 授权校验）→ `committed`（journal 持久化为唯一提交点，随后 active 切到新版）→ `archived_old`
  （旧版逐条置 `superseded`、补全处置记录后归档）→ `published_candidate` → `published_context`
  → `done`。candidate/context 迁移不覆盖既有文件，旧版归档复核通过后才移除旧源。**提交点前崩溃回滚，旧 active 不变**；之后按 step 幂等补完，绝不把已发布的新版误当旧版归档。
  事务副本在发布前已由 `promote_staged()` 转为 `pending` 形态（只改生命周期字段，摘要不变）。
- `REJECT_STAGED`：独立 journal，active 不变；先把文件级 `rejected` 的候选/context 写入事务快照，再以不覆盖方式成对归档、校验并删除 staging 源。崩溃后由快照幂等补完。
- `ARCHIVE`：先检查 reviewed 目标不存在，再把已审核 candidate/context 和其摘要写入事务副本；`committed` 后以不覆盖方式创建 reviewed 成对文件，复核归档快照，再移除 pending 源文件并将 active 原子设为零。每一步记录 journal，崩溃由 `recover` 幂等续做；若目标被其他内容占用、源文件或事务副本不匹配则以退出码 4 失败关闭，不覆盖已有数据且保留可用副本。`prepared` 阶段崩溃回滚，active 保持不变。
- `recover`：按 journal step 补完；无 journal 且 active 缺失、但版本化 `pending/` 有候选时，
  从候选文件头重建唯一 active 指针（换机/清理 `.runtime/` 场景）。无法唯一定位、日志损坏或
  事务未恢复时一律以退出码 4 失败关闭，不按目录名推断。
- `archive`：前置校验与归档视角均依配对 context 快照（`snapshot_only`），不对照工作树；
  因此「AI 证据审核/采纳 → 同步正式索引 → 归档」的闭环不会因索引文件变化而失败关闭。
  日常 `check`（external）仍对照工作树，来源变化依旧会使 pending 失效。

测试专用崩溃注入：设置环境变量 `PROJECT_MEMORY_CRASH_AT=<step>`（如 `initial.pointer`、
`replace.commit_recorded`、`replace.old_candidate_moved`、`replace.publish_context`、`reject.candidate_moved`、
`archive.context_moved`）会在该步抛出；随后运行 `recover` 验证幂等恢复。
该变量仅用于离线单测，生产调用不应设置。

## 6. 跨 harness 调用契约

1. harness 解析 `--repo-root` 与项目配置，先运行 `validate-config` 确认路径与策略。
2. 按项目规则检查当日日志；`noLogBehavior=silent` 且无日志时只表示不生成新候选，已有 active 候选仍按项目 `AI_REVIEW` 审核。
3. 运行 `prepare` 得到上下文包，保存为 `<basename>.context.md`。
4. harness 按项目 RULES/模板生成候选 `<basename>.md`，与 context 同目录、basename 配对。
5. 运行 `check`；通过后才可 `publish`（首次）或 `replace` / `reject`（已有 active 时）。
6. 对候选逐条进行证据复核并写入明确终态；不确定或冲突内容标 `needs-evidence`。
7. 对 `accepted` 条目按项目规则写入唯一落点（v2 为正文块幂等写入目标锚节）及其正式索引，再运行 `archive` 归档候选与 context。

任何 harness 专属规则副本都不构成规范；工具不读取 harness 会话存储，也不假定项目
索引或日志的固定路径。阶段 A 的 `review` 策略仅记录，实际审核主体与授权由项目
`AI_POLICY.md` / 规则文件决定。

## 7. 测试

```text
python -m unittest discover -s <framework>/tests
```

测试使用临时仓库夹具（含空格路径与 Unicode），不读写用户现有 `pending/` 或工作日志，不访问网络。
