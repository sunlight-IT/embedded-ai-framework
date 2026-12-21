# Skill 安装、独立性与维护源

## 独立性边界（必须遵守）

- 本 skill 与 `embedded-tool` **完全独立**：不读取其 `assets/tool/`、`config/`、
  `.embedded-tool/project.json`，不并入 `embedded-tool.zip`，不共用版本线或 CHANGELOG。
- 不依赖 `tool/memory/`（固件目标内存读取工具）、`tool/tlm/`、任何构建/烧录/RTT 工具。
- 不依赖 Git submodule、中央服务、在线安装、模型 API 或特定调度器。
- 目标工程只需 Python 3 标准库与从本 skill 复制过去的框架副本。

## Skill 安装位置

| 范围 | 路径 | 效果 |
| --- | --- | --- |
| User skill（推荐） | `~/.codebuddy/skills/project-memory/` | 跟随用户，在任意工程都能触发，满足跨工程搭建 |
| Project skill | `<repo>/.codebuddy/skills/project-memory/` | 只在该仓库内可触发，适合团队共享 |

分发包 `project-memory.zip` 内为 `project-memory/<rel>` 结构；解压到上述任一目录即可安装。
把 skill 复制到别的机器时，连同 `assets/framework/` 与 `CHANGELOG.md` 一起带走。

## 单一维护源与快照

- **维护源**：迁移来源工程内的 `tool/project_memory/`（框架代码与文档唯一编辑位置）。
- **安装快照**：本 skill 的 `assets/framework/`，由 `scripts/sync_framework.py` 生成，
  不是第二个维护源；安装到目标工程后，目标工程副本独立固定，升级走框架 `docs/UPGRADE.md`。

同步与校验（维护源路径必须显式提供，因为 user skill 与工程目录无关）：

```text
python <skill>/scripts/sync_framework.py --source <repo>/tool/project_memory            # 只校验
python <skill>/scripts/sync_framework.py --source <repo>/tool/project_memory --sync     # 重建快照
```

脚本逐字节比对源文件与快照，并调用快照自身的 `verify-package`；不一致返回非 0。
每帧框架版本变化都要执行 `--sync`，随后按下方流程升级 skill 版本。

## 版本与日志护栏

`CHANGELOG.md` 随 skill 一起分发，是 skill 本体演进的**唯一**落点。改动 `SKILL.md`、
`references/`、`scripts/`、`assets/framework/` 后：

1. 在 `CHANGELOG.md` 顶部追加 `## vX.Y.Z` 条目（倒序），写 Goal / Changed / Verified / Open。
2. 运行 `python <skill>/scripts/check_skill_log.py --show`，把 manifest 填入该条目。
3. 把 `SKILL.md` frontmatter 的 `version` 同步为新版本号。
4. 运行 `python <skill>/scripts/check_skill_log.py`；通过后再打包。
5. 用 `scripts/package_skill.py <skill-dir> <output-dir>` 打包，再运行
   `python <skill>/scripts/check_skill_log.py --zip <zip>` 校验分发包。

manifest 是除 `CHANGELOG.md` 外全部 skill 文件的内容摘要；改了文件却没写新条目会报错。
**工程侧不设 skill 日志**：接入新工程、生成配置、覆盖工具目录等事实留在目标工程自己的
配置说明与工作日志中，不写进本 skill 的 CHANGELOG，也不写进来源工程的 `doc/worklog/`
（来源工程的 skill/command 维护规则）。

## 升级框架副本时

1. 在维护源修改框架并重新生成 `MANIFEST.sha256`，确认 `verify-package` 通过。
2. 运行 `sync_framework.py --sync` 更新快照。
3. 按框架 `docs/UPGRADE.md` 检查 `VERSION` 的兼容范围与 `frameworkVersion` 字段。
4. 提升 skill 版本、写 CHANGELOG、重新打包。

不要把项目事实、候选、归档、运行状态或 harness 配置放进 `assets/framework/`；
该目录只含 `MANIFEST.sha256` 列出的 14 个发布文件。
