# 框架副本升级与回滚

框架副本是**固定版本**。升级由项目维护者显式执行并审查差异，第一阶段不做自动在线升级。
本文只描述「替换项目内框架副本」这一动作，**不涉及项目数据迁移**。

## 1. 兼容范围

`VERSION` 记录 `frameworkVersion`、`configVersion`、`formatVersion`、`compatibleFrameworkVersions` 与来源修订。

- 配置中的 `frameworkVersion`（若填写）必须落在目标副本的兼容范围内；`validate-config` 会拒绝不兼容组合。
- `configVersion` 或 `formatVersion` 若有不兼容变化，必须附带显式迁移命令、dry-run 报告、
  备份/回滚路径和旧格式读取兼容策略；**默认升级只更换代码包**，不自动改配置或重写历史归档。
- 已发布的 `daily-review-v1` 候选与归档必须能被新副本继续校验；`daily-review-v2` 用于新候选，
  切换由项目配置 `formatVersion` 显式决定，不自动重写旧文件或旧归档。

## 2. 升级步骤

1. 运行旧版本 `status`，确认 `active` 状态与 `journals` 为空；有 active 候选时先按现行项目策略处置或明确保留。
2. 对目标完整包运行 `verify-package`，确认 `MANIFEST.sha256` 完整且 `VERSION` 兼容范围满足项目配置。
3. 审查新旧 `VERSION` 与差异清单；确认没有把项目配置、规则或数据混进新包。
4. 把现有 `tool/project_memory/` 备份到独立位置（**不要**用移动/备份项目知识来代替事务保护）。
5. 只替换框架目录内 `MANIFEST` 列出的发布文件；不覆盖下列内容：
   - 根 `project-memory.json`；
   - 项目规则、`aiPolicy`、日志、正式知识及索引；
   - `pending/` `staging/` `reviewed/` 中的候选与历史归档；
   - `memoryRoot/.runtime/` 下的 active 指针、journal、临时文件；
   - harness 的 skill、automation 或调度配置。
6. 在新副本上执行：框架单测、`verify-package`、`validate-config`、`status`，并对一份历史格式归档运行 `check`。
7. 全部通过后才更新项目配置里的 `frameworkVersion`（若使用），并在项目自己的变更记录中注明升级版本、命令与验证结果。

## 3. 回滚

- 任一检查失败即恢复第 4 步的旧框架副本，然后重跑 `verify-package` / `validate-config` / `status`。
- 项目数据、候选、归档与运行态在整个过程中保持原样；若发现它们被改动，先停止并按项目事务规则裁决，不继续升级。
- 回滚后用旧副本对同一份历史归档再跑一次 `check`，确认格式读取兼容未受影响。

## 4. 禁止事项

- 不自动提交 Git、不改固件、不调用外部模型 API。
- 不静默重写旧配置或旧归档，不把旧格式候选批量转成新格式。
- 不在升级流程里创建/修改定时任务或 harness 配置。
- 不用「目录名看起来对」代替 manifest 校验；包不完整时 `verify-package` 以退出码 4 失败关闭。

## 5. 版本与来源

当前工程即迁移来源兼首个兼容项目，维护源为项目内 `tool/project_memory/` 就地演进。
后续若拆出独立维护仓库，`VERSION.source` 应改为上游来源与发布修订；项目侧副本仍保持固定版本，
通过 `MANIFEST.sha256` 校验完整性。
