# 每日记忆候选模板（daily-review-v2）

> **通用模板，不是候选，不得发布。** `check` 不接受 `templates/` 路径。
> 项目可通过配置的 `candidateTemplate` 指向自己的副本；字段契约以 `docs/SPEC.md` 与 `project_memory.py` 为准。
> 候选是**补丁**：目标为常驻知识文档的 `path#anchor`（锚节 `{#current}` 等），不是摘要。
> 正式正文只在审核 `accepted` 时写一次；写日志/生成候选阶段不得预写正式文档，候选里不得出现「已写入/已更新/已登记」。

## 有候选时

```markdown
# 每日记忆整理：YYYY-MM-DD
- 格式版本：daily-review-v2
- 候选 ID：daily-YYYY-MM-DD
- 修订号：1
- 前一版本：-
- 取代候选：-
- 来源日期：YYYY-MM-DD
- 上下文摘要：sha256:<64 lowercase hex>
- 候选内容摘要：sha256:<64 lowercase hex>
- 文件状态：pending
- 替换确认：pending
- 替换确认人：-
- 替换确认时间：-
- 替换确认字符串：-
- 替换拒绝原因：-

## 条目 MEM-YYYY-MM-DD-01
- 条目状态：proposed
- 分类：<项目规则定义的分类>
- 适用范围：<当前工程 / 板卡 / SDK 版本 / 可复用组件 / 通用方法>
- 证据状态：<项目规则定义的证据等级>
- 来源：[`<worklogRoot>/YYYY-MM-DD.md`](<相对链接>)（HH:MM 条目）
- 关系：新增
- 目标：`<path>.md#<anchor>`
- 目标快照：sha256:<64 lowercase hex>
- 新建：无

### 正文块
<!-- mem:MEM-YYYY-MM-DD-01 -->
（可直接写入目标锚节的正文；关系=重复 时写「无」）

### 处置记录
- 决定：pending
- 确认人：-
- 确认时间：-
- 确认字符串：-
- 正式落点：-
- 处置说明：-
```

## 无候选时（不要创建空条目）

```markdown
# 每日记忆整理：YYYY-MM-DD
- 格式版本：daily-review-v2
- 候选 ID：daily-YYYY-MM-DD
- 修订号：1
- 前一版本：-
- 取代候选：-
- 来源日期：YYYY-MM-DD
- 上下文摘要：sha256:<64 lowercase hex>
- 候选内容摘要：sha256:<64 lowercase hex>
- 文件状态：pending
- 替换确认：pending
- 替换确认人：-
- 替换确认时间：-
- 替换确认字符串：-
- 替换拒绝原因：-

## 无候选结果
- 结果：none
- 说明：当日记录没有值得进入长期知识的新增/修正内容
- 文件级处置：pending
- 确认人：-
- 确认时间：-
- 确认字符串：-
```

## 字段与枚举

| 字段 | 允许值 / 说明 |
| --- | --- |
| `格式版本` | 固定 `daily-review-v2`（历史归档 `daily-review-v1` 只读） |
| `候选 ID` | `daily-YYYY-MM-DD`，与来源日期一致，文件内唯一 |
| `修订号` | 首次 1；改提案正文时递增，填写 `前一版本` 路径与 `取代候选`（`候选 ID@修订号`） |
| `上下文摘要` / `候选内容摘要` | `sha256:<64 lowercase hex>`；算法见 `SPEC.md` §4 |
| `文件状态` | `staged` / `pending` / `reviewed` / `rejected` |
| `条目状态` | `proposed` / `accepted` / `rejected` / `needs-evidence` / `superseded` |
| `替换确认` | `pending` / `accepted` / `rejected`（只批准候选替换，不代表知识采纳） |
| `关系` | `新增` / `修正` / `重复` / `取代`（候选生成时为拟定，审核可改定） |
| `目标` | 单一仓库相对路径 + `#` + 显式锚，如 `<path>.md#pitfalls`；须在 `<memoryRoot>/INDEX.md` 主题路由注册表登记且锚节存在；目标文档**不得**作为证据来源进 `--include`/清单 |
| `目标快照` | 目标锚节的 sha256（与 `prepare --target`/worklog `知识：` 指针生成的「目标快照」节的节哈希一致）；目标节变化即过期，需重新 `prepare`；`新建`≠无 时填 `-` |
| `新建` | `无` / `节` / `文档`；`节`/`文档` 为受审核例外（迁移期首批骨架/锚先登记，日常新主题先在注册表预登记） |
| `正文块` | 可直接落盘的文本；`新增`/`修正`/`取代` 必填且含 `<!-- mem:<条目 ID> -->` 幂等标记；`重复` 只填目标、正文块写「无」且无 mem 标记（不复制正文）；建议 ≤500 字，超出拆条 |
| `决定` | `pending` / `accepted` / `rejected` / `needs-evidence` / `superseded` |

`分类` 与 `证据状态` 的取值由项目 `projectRules` 定义，框架只校验字段存在与并列分隔符语法。
多项并列用 `、`（或 `,` / `;`）；`/` 不是分隔符，因为某些枚举值本身含 `/`。

## 规则要点

- 候选是**可单独决定的原子结论**，以补丁形式指向唯一目标锚节；只采纳一部分时先拆成新修订的原子条目再逐条确认。
- 审核 `accepted` 时按 `正文块` 幂等写入目标锚节，并同步索引/注册表；`重复` 只标唯一落点不写正文。
- 修改提案正文必须递增修订号并写 `staging/`，禁止覆盖 active pending；只有状态、替换确认、
  确认人/时间/确认字符串、处置记录可原位更新。
- 完整确认字符串写入 `- 替换确认字符串：`（文件级替换）或 `- 确认字符串：`（条目级 / 无候选文件级），
  格式 `daily-YYYY-MM-DD@N; context=sha256:<64 lowercase hex>; candidate=sha256:<64 lowercase hex>`。
- `accepted` 必须填 `正式落点`；`rejected` / `needs-evidence` / `superseded` 必须写原因或后续证据要求。
- 无日志、工具失败、AI 未运行是不同结果，不得伪装成「无候选」；无日志不生成新候选，但已存在的 active 候选仍须审核。
- 工具只做结构/引用/摘要/状态/锚/注册表校验，不验证语义真伪；通过 `check` 不等于结论已被验证。
- 审核主体与授权边界由项目 `aiPolicy` / `review.mode` 决定；通用复核步骤见 `docs/AI_REVIEW.md`。
