# 解析器配置（可移植）

hardware-intake 不绑定任何特定的 PDF/图片工具。它通过一份声明式配置决定"用哪个工具、怎么调用"，所以同一份 skill 搬到别的 AI 工程时，只需换配置，不用改 skill 正文。

## 为什么要有这层

同一件事在不同宿主里由不同工具承担：

| 宿主 | 原理图拿坐标 | 手册抽表格 | 扫描件 OCR |
| --- | --- | --- | --- |
| 本工程（WorkBuddy） | `workbuddy-pdf -f dxf` | `workbuddy-pdf -f md-plain` | 无（降级目视） |
| 自带 PyMuPDF 的工程 | 自己写的 `fitz` 脚本 | 自己写的脚本 | 无 |
| 装了 Docling 的工程 | 无 | `docling --to md` | `docling` |
| 装了 MinerU 的工程 | 无 | `mineru` | `mineru` |
| 宿主自带解析 skill | 由该 skill 提供 | 由该 skill 提供 | 由该 skill 提供 |

把这些差异写进配置后，skill 的工作流、判定规则、状态语义都不用变。

## 解析顺序

`scripts/parser_route.py` 按这个顺序找配置，先命中先用：

1. `--config <文件>` 显式指定
2. `<总目录>/.hardware-intake.json` —— 单个 intake 工程的覆盖文件
3. `<skill_dir>/config/parsers.json` —— skill 自带默认值

覆盖文件与默认配置**按键合并**：同名 provider 的字段逐项覆盖，其它 provider 保留，`active` 以覆盖文件为准。因此覆盖文件可以只写三行：

```json
{ "active": "pymupdf" }
```

## 开工前先跑一次

```bash
python "<skill_dir>/scripts/parser_route.py" --root <总目录>
python "<skill_dir>/scripts/parser_route.py" --root <总目录> --check   # 严格：探测不通过即失败
python "<skill_dir>/scripts/parser_route.py" --capability vector_geometry --json
```

输出会告诉你：命中的配置文件、provider、可执行文件路径、探测结果、每种能力的命令行模板、以及该 provider 已知的坑。**探测失败就停手**——不要带着一个跑不通的配置去抽文本，然后以为是文件坏了。

## 配置字段

```json
{
  "schema_version": 1,
  "active": "workbuddy-pdf",
  "capabilities_required": ["text", "vector_geometry"],
  "providers": {
    "<名字>": {
      "kind": "cli | python-cli | agent-skill",
      "description": "一句话说明适用范围",
      "locate": ["按顺序尝试的路径，可用 <skill_dir> <HOME> ~ 与 * 通配"],
      "probe": ["argv", "数组", "或字符串"],
      "capabilities": ["提供哪些能力"],
      "commands": { "能力": "命令模板" },
      "quirks": ["已知问题与处置"],
      "skill_name": "kind=agent-skill 时填宿主里的 skill 名"
    }
  }
}
```

- `locate`：第一项命中即用。`$VAR` 走环境变量，`<skill_dir>` 是本 skill 目录，`<HOME>` 是用户目录，含 `*` 时按 glob 展开，裸命令名走 `PATH`。
- `probe`：**推荐写成 argv 数组**。字符串形式在 Windows 上对 `python -c "..."` 这类带引号的命令解析不稳定。探测返回非 0 就判定该 provider 不可用。
- `commands`：模板占位符 `{cli} {in} {out} {out_dir} {dpi}`。`{in}`/`{out}` 调用方自己加引号，模板里不要再加。

## 能力清单

| 能力 | 用途 | 缺了会怎样 |
| --- | --- | --- |
| `text` | 抽文字层 | 无法通读，只能看图，几乎所有事实降为 `needs_review` |
| `text_tables` | 抽表格（引脚表、复用表、地址表、寄存器表） | 引脚复用与地址只能靠正文猜，禁止；相关事实一律 `needs_review` |
| `structure` | 版面/阅读顺序 | 对手册帮助有限，对 CAD 原理图本就无效 |
| `vector_geometry` | 拿文字坐标与线段（判定"标签贴哪根脚"） | **这是本 skill 的核心能力**；缺了就只能目视，密度高的图纸基本解析不出引脚↔网络 |
| `render_pages` | 页面渲染成图 | 只能放弃目视复核 |
| `tables_json` | 表格程序化输出 | 退化为 `text_tables` |
| `ocr` | 扫描件文字识别 | 无文字层的源只能降级目视，事实一律 `needs_review` |

缺失能力是**允许**的：按 `capabilities` 判断，不能用就走 `needs_review` 并写进 issue，绝对不要为了"看起来完整"硬跑一个错的命令。

## 三种改法

### 换现成 provider（最常见）

```json
{ "active": "docling" }
```

### 往工程里加一个新 provider

例如工程里已经有 `scripts/pdf_extract.py`：

```json
{
  "providers": {
    "my-fitz": {
      "kind": "python-cli",
      "locate": ["python"],
      "probe": ["python", "-c", "import fitz"],
      "capabilities": ["text", "vector_geometry", "render_pages"],
      "commands": {
        "text": "python \"{script}\" text \"{in}\" \"{out}\"",
        "vector_geometry": "python \"{script}\" drawings \"{in}\" \"{out}\"",
        "render_pages": "python \"{script}\" render \"{in}\" \"{out_dir}\" --dpi {dpi}"
      },
      "quirks": ["{script} 需替换为工程内实际脚本路径"]
    }
  }
}
```

### 交给宿主的解析 skill

```json
{
  "active": "external-skill",
  "providers": {
    "external-skill": {
      "kind": "agent-skill",
      "skill_name": "universal-doc-reader",
      "capabilities": ["text", "text_tables", "structure", "ocr"]
    }
  }
}
```

`kind=agent-skill` 没有命令行：由 agent 直接调用那个 skill 拿结果。此时**证据页码必须由该 skill 明确给出**，否则 locator 无法落在具体页，证据链就断了——这种情况把事实降为 `needs_review`。

## 移植时的检查清单

- [ ] `parser_route.py --check` 退出码为 0
- [ ] `capabilities_required` 覆盖了本工程真正需要的两项（`text` 与 `vector_geometry`）
- [ ] 新 provider 的 `quirks` 写清已知坑，否则下一个用它的人会重踩
- [ ] 配置里没有把某个 provider 的绝对路径写死在 `commands` 里（应放 `locate`）
- [ ] 若换成 `agent-skill`，确认它能给出页码级 locator

## 一条红线没变

配置解决的是"**用哪个现成工具**"，不是"允许自己写解析器"。往 skill 里加 PDF/DXF 解析代码、OCR 流水线、图像裁切脚本仍然禁止——要新工具就在 `providers` 里声明，而不是在 `scripts/` 里实现。
