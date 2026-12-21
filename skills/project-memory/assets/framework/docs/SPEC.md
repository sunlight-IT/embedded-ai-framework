# 框架契约：daily-review-v1 / daily-review-v2

本文件说明框架副本的确定性契约。 **`project_memory.py` 是权威实现**；若本文与实现不一致，以实现和单测为准，并应修正本文。
框架不定义项目的知识分类、日志格式、专题结构、目录命名或审核主体——那些由项目配置与项目规则决定。

## 1. 版本

| 项 | 值 |
| --- | --- |
| 框架版本 | 见 `VERSION`（当前 `1.1.0`；兼容配置 `1.0.0`/`1.1.0`） |
| 配置 schema | `configVersion = 1`，见 `CONFIGURATION.md` |
| 候选/上下文格式 | `daily-review-v1` / `daily-review-v2` + `memory-context-v1`（清单行 format-version 与候选一致） |

配置中的 `frameworkVersion` 若存在，必须在 `VERSION` 的 `compatibleFrameworkVersions` 内，否则 `validate-config` 以退出码 3 失败。
历史候选与归档继续按各自 `formatVersion` 校验，格式升级必须显式迁移，不静默重写旧文件。

## 2. 上下文包（prepare 输出）

包正文统一 LF，末尾哨兵区块是清单的唯一权威；解析时从包尾 `END` 向前配对最近的 `BEGIN`（展示区可含示例哨兵，不参与摘要）。

```text
----- BEGIN MEMORY CONTEXT MANIFEST -----
memory-context-v1
source-date=YYYY-MM-DD
format-version=daily-review-v2
<repo-relative-posix-path>\tsha256:<64 lowercase hex>
----- END MEMORY CONTEXT MANIFEST -----
```

- 清单完整字节串 = 两哨兵行之间的字节（不含哨兵行、末尾补一个 LF）。
- `context` 摘要 = 该字节串的 SHA-256；输入文件按仓库相对路径 UTF-8 字节升序排列，每项哈希基于**原始字节**。
- 默认输入由配置推导：`projectRules`、`candidateTemplate`、`formalIndexes[]`、`worklogIndex`、`<worklogRoot>/YYYY-MM-DD.md`，加上显式 `--include`（去重、同样排序）。
- 展示区只是人类可读的副本，不参与摘要；`check` 可独立复算。
- 正文不得出现机器绝对路径、UNC 或 `file://`；命令行路径参数不受此限。

## 3. 候选文件（daily-review-v1 / daily-review-v2）

固定字段按顺序出现，工具只解析代码围栏外、字段名精确匹配的整行。

| 区块 | 字段 |
| --- | --- |
| 文件头（14 行） | 格式版本、候选 ID、修订号、前一版本、取代候选、来源日期、上下文摘要、候选内容摘要、文件状态、替换确认、替换确认人、替换确认时间、替换确认字符串、替换拒绝原因 |
| 条目头（7 行，v1） | 条目状态、分类、适用范围、证据状态、来源、建议正式落点、与现有知识关系 |
| 条目正文（v1） | `### 候选总结`、`### 注意事项` |
| 条目头（9 行，v2） | 条目状态、分类、适用范围、证据状态、来源、关系、目标、目标快照、新建 |
| 条目正文（v2） | `### 正文块`（`重复` 写「无」；`新增/修正/取代` 必填且含 `<!-- mem:<条目ID> -->` 幂等标记）、`### 处置记录` |
| 处置记录（6 行） | 决定、确认人、确认时间、确认字符串、正式落点、处置说明 |
| 无候选结果（6 行） | 结果、说明、文件级处置、确认人、确认时间、确认字符串 |

v2 约定：

- `关系`：`新增` / `修正` / `重复` / `取代`；`新建`：`无` / `节` / `文档`。
- `目标` 为单一仓库相对路径 `#` 显式锚（`^[A-Za-z0-9._/-]+\.md#[A-Za-z0-9_-]+$`）；须在配置 `memoryIndex` 的「主题路由注册表」登记且锚节存在（`新建`≠无 为例外）；目标文档不得出现在 context 清单中（不能当证据来源）。
- `目标快照` 为目标锚节的 SHA-256：对去 BOM、换行为 LF 的文件中从锚标题行（`#`~`######` 且行尾 `{#<anchor>}`）到下一个同级或更高级标题之前（不含）的文本，规范化为末尾单 LF 后求 SHA-256。pending/staging 校验时须等于当前目标锚节哈希，否则报“目标快照过期”；`新建`≠无 时填 `-`。归档 `snapshot_only` 不再对照工作树。
- `正文块` 必填规则：`关系=重复` 须为空或「无」；其余关系必须非空、非「无」并含 `<!-- mem:<条目ID> -->`。建议 ≤500 字（项目规则可约束），超出拆条。

枚举（**框架只校验本契约的字段语法，不定义项目分类取值**）：

- 文件状态：`staged` / `pending` / `reviewed` / `rejected`
- 条目状态：`proposed` / `accepted` / `rejected` / `needs-evidence` / `superseded`
- 替换确认：`pending` / `accepted` / `rejected`（只批准候选替换，不代表知识采纳）
- 决定：`pending` / `accepted` / `rejected` / `needs-evidence` / `superseded`
- 多项并列用 `、`（或 `,` / `;`）；`/` 不是分隔符（枚举值本身可含 `/`）

命名：首次 `pending/YYYY-MM-DD.md` + 配对 `YYYY-MM-DD.context.md`；同日修订写 `staging/YYYY-MM-DD.rN.md`，归档保留带 `.rN` 的 basename。
`pending` 至少一条 `proposed`；`reviewed` 不得有 `proposed` 且每条处置记录必须终态完整。

## 4. 摘要与确认字符串

- **上下文摘要**：见 §2。
- **候选内容摘要**：先去 BOM、CRLF/CR 统一为 LF、恰好一个末尾 LF；把下列「生命周期字段」整行替换为固定 ASCII 占位符 `<LIFECYCLE>`：文件头的 `上下文摘要`、`候选内容摘要`、`文件状态`、`替换确认*` 八个字段；每个条目的 `条目状态`；每个 `### 处置记录` 整块；无候选块的文件级处置字段。再对规范化 UTF-8 字节串求 SHA-256。
  → 改提案正文必变摘要；只改状态/确认/处置记录不变，因此 `staged → pending` 与填写确认信息保持摘要恒定。
- **确认字符串**：`daily-YYYY-MM-DD@N; context=sha256:<64 hex>; candidate=sha256:<64 hex>`，必须完整写入 `- 替换确认字符串：`（文件级替换）或 `- 确认字符串：`（条目级 / 无候选文件级）。这是内容绑定，不是数字签名或身份认证。
- 来源变化使 `pending` / `staged` 失效（`check` 报告 stale）；归档依配对 context 快照校验，不对照工作树。

## 5. 状态机与事务

- `active.json` 是唯一 active pending 指针；目录名不能用来推断 active。
- 事务类型：`INITIAL_PUBLISH`、`REPLACE`、`REJECT_STAGED`、`ARCHIVE`；journal 的 committed step 是唯一提交点，`recover` 按 step 幂等补完。
- 提交点前崩溃回滚并保持旧状态；提交点后由 `recover` 完成成对迁移。任何阶段出现冲突、摘要不匹配、指针损坏或未完成 journal，一律失败关闭。
- 归档不覆盖同名文件；旧版被替换时逐条标 `superseded` 并补全处置记录。
- 指针丢失时从版本化 `pending/` 候选头重建，无法唯一定位则失败关闭并等待人工裁决。
- 运行态（`active.json`、txn、journal、临时副本）写在项目 `memoryRoot/.runtime/`，由项目忽略；框架副本目录不保存运行态。

## 6. 退出码（所有命令共用）

| 码 | 含义 |
| --- | --- |
| 0 | 通过 |
| 2 | 参数错误 / 输入不存在 / 当日无日志 / 配置缺失 |
| 3 | 格式、字段、引用、摘要、状态或配置校验失败 |
| 4 | 目标已存在 / 受保护 / 指针缺失或损坏 / 事务未恢复 / 包不完整（失败关闭） |
| 5 | 内部错误（JSON、编码、IO；含测试注入的崩溃） |

## 7. 路径安全契约

- 配置中的路径全部是仓库相对 POSIX 路径，相对 `--repo-root` 解析，与 shell 当前目录和 harness 会话目录无关。
- 拒绝空值、非字符串、反斜杠、绝对路径、盘符、UNC、`file://`、`..` 段、空段、`.` 段、结尾斜杠；已存在路径经符号链接 / junction 指向仓库外同样拒绝。
- 配置文件自身必须位于仓库根之内。
- 候选正文的相对证据链接不得越出仓库，且必须映射到清单内来源。

## 8. 明确不在框架契约内

模型推理、向量库、跨项目知识汇总、外部模型 API、调度服务、Git 提交、固件修改，以及项目专属的分类体系、日志格式、索引命名、审核授权和正式知识落点。
