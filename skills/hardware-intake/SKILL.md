---
name: hardware-intake
description: 把原理图 PDF、板卡图片和文字笔记整理成一份带证据定位的 hardware-description.json（MCU/器件、引脚、网络、总线、电源域、约束、待确认问题），供后续驱动开发消费。核心产物是"外部器件 ↔ MCU 引脚"的映射表。当用户给出原理图、接线表、引脚说明，或写驱动前需要确认"某信号接哪个脚、用哪个外设控制器、CS/INT 怎么接"时使用。只产出第一层硬件描述，不写驱动、不改固件。
description_en: Convert schematic PDFs, images, and text notes into an evidence-backed hardware description JSON whose central artifact is the device-to-MCU pin map. Use before writing a driver, or when pin/bus/net connectivity must be established from board documents.
allowed-tools: Read, Write, Glob, Grep, Bash, Skill, ViewImage, AskUserQuestion
version: "1.4.0"
---

# Hardware Intake

把"人看图看出来"的硬件事实，变成"机器可校验、证据可回溯、下一阶段可消费"的 JSON。本 skill 只做第一层：硬件描述。不生成驱动，不改固件，不做板上验证。

## 在整条链路中的位置

这个仓库的最终目标是"原理图 + datasheet + 编码约束 + 工程约定 → 写驱动 → 编译烧录 → 调试测试"。本 skill 是**第 1 阶段**，只交付其余阶段依赖的硬件事实：

| 阶段 | 输入 | 产物 | 谁消费 |
| --- | --- | --- | --- |
| **1. 本 skill** | `input/sche`（原理图） | 器件↔MCU 引脚映射、总线与电源域、约束、待确认问题 | 阶段 2、3 |
| 2. datasheet | `input/datasheet` | 复用功能、寄存器、时序、电气极限 | 阶段 3 |
| 3. 驱动生成 | 阶段 1 + 2 + `descript/` 的工程约定 | 驱动代码 | 阶段 4 |
| 4. 编译烧录调试 | 驱动代码 | 可运行固件与实测结论 | — |

因此第 1 阶段的准则是"**下游能不能照着接线**"，不是"描述写得全不全"。一条连接如果下游无法据此配置寄存器，就等于没解析。

## 何时用 / 何时不用

用：

- 用户给了原理图（PDF/图片）、接线表、引脚说明、模组手册，要求整理板级硬件事实。
- 写某颗外设的驱动前，需要确认它挂在哪个控制器、哪个片选、哪个中断脚、供电几伏。
- 需要回答"这个板子上 XXX 到底接哪"这类必须靠证据回答的问题。

不用：

- 查外设信号分配到具体引脚、寄存器位域、时序和电气极限 → 仍属于 MCU datasheet / reference manual 的深入阶段；本 skill 只记录构建必需的 MCU 能力摘要 `target.mcu`，不替代引脚复用表和驱动配置。
- 生成或修改驱动代码 → 下游阶段。
- 板上实测、示波器/逻辑分析仪验证 → bring-up 阶段。

## 输入与输出契约

输入是一个用户指定的**总目录**，结构固定为 `input/` 和 `output/` 两棵：

```
<总目录>/
├── input/                 所有输入都放这里，不放别的
│   ├── sche/              原理图：PDF 或图片，可多份（多版本原理图各自独立成 source）
│   ├── datasheet/         器件手册：MCU、传感器、电源芯片…… 可空
│   └── descript/          文字补充与描述：接线说明、引脚表、调试记录、口头需求整理…… 可空
└── output/                本 skill 的产物落这里
```

- **先枚举再分析**：`input/` 下三个子目录都要看，逐个记下相对路径、类型、字节数，不许只挑自己感兴趣的。
- 支持 PDF、PNG、JPEG、BMP、TIFF、WebP、TXT、Markdown；不支持或读不出来的文件要在最终报告里点名，不许静默跳过。
- 三个输入目录都**允许为空**（例如还没有手册），缺哪个就在报告里说清缺哪个、因此哪类事实会停在 `needs_review`。
- `input/` 根部或总目录根部若出现散落文件、或出现约定外的目录，报告里点名，但仍按内容判断类型，不要直接丢弃。
- `sources[].path` 一律写成相对**总目录**的路径，且必须以 `input/sche/`、`input/datasheet/`、`input/descript/` 开头。同一份文件不要重复登记。

输出（默认写到总目录的 `output/`）：

- `hardware-description.json` —— 按 [schema](references/hardware-description.schema.json) 写，规则见 [parsing-rules](references/parsing-rules.md)，形状参考 [example](references/hardware-description.example.json)（只是形状参考，不是板级数据）。
  - `target.mcu` 是可选但推荐的 MCU 能力块：从 MCU 数据手册/参考手册提取 `vendor`、`core`、`fpu`、`float_abi`、`toolchain_family`、`endianness`、`memory.flash`、`memory.ram`，每项都是带 `status`、`source_refs`、`evidence` 的 fact，供下游构建工具做 profile 判断。只凭商业料号、原理图符号或旧工程而不查手册时不得写成 `confirmed`。
- `review-questions.json` —— 只在需要用户给具体答案时写。没有待问项就不写这个文件。形状参考 [review-questions example](references/review-questions.example.json)。

输出位置：`output/` 不存在就先建；用户另行指定了位置就按用户的，但**不要**写进 `input/`。

硬约束：不修改、不移动、不删除源文件；不往 `input/` 写任何中间产物（提取的 Markdown、渲染的 PNG 一律放临时目录）。

## 产出重点：设备 ↔ MCU 引脚映射

`hardware-description.json` 不是"器件清单"，它的核心是一张映射表：**每个外部器件的每一根信号线，落在 MCU 的哪个物理引脚、用哪个外设控制器**。下游写驱动只认这张表。

### 必须能回答的七列

| MCU 引脚号 | MCU 端口/复用 | 网络名 | 外设信号 | 器件位号 | 器件引脚 | 器件侧信号 |
| --- | --- | --- | --- | --- | --- | --- |
| 24 | PB10 / I2C2_SCL | SCL2 | scl | U2 INA220 | 5 | SCL |

前四列来自原理图 + MCU datasheet 的复用表，后三列来自原理图符号与器件手册。任何一列含糊，这一行就不能算 `confirmed`。

### 硬规则（由 `check_description.py` 强制）

1. `interfaces[].controller` 一旦写了控制器名（`I2C1`、`USART2`、`SPI2` …），该 interface 的**每个信号网络都必须能在同一 net 上找到 MCU 成员，且该成员有 `pin.value`**。缺了直接 `error` —— 声称控制器却说不出引脚，是自相矛盾的描述，下游无法生成配置。
2. `controller` 为 `null` 时视为**点对点链路**（例如 CH340 的 USB D+/D- 直连 USB 座，物理上不经过 MCU），不要求 MCU 成员，只在该 interface 的 `kind` 属于 spi/i2c/uart/can/pwm/adc/gpio 时给一条 warning（"没有控制器，无法核对设备↔MCU 链路"）。
3. 一个 net 的某个成员不确认，这条 net 就不能是 `confirmed`，依赖它的 interface 自动降级。

### 报告里必须出现这张表

`status != completed` 时也要打表，把 `needs_review` 的行照样列出并说明缺哪一列。**不要把不确定的行悄悄省略**——下游看不到行就会误以为那根线不存在。

## 依赖：解析工具链（可配置，用现成的，不要自造）

解析器**不写死**在 skill 里。`config/parsers.json` 用声明式配置描述"哪个工具、提供哪些能力、命令模板怎么拼"；本工程 `active` = `workbuddy-pdf`（内置、官方、已实测于 CAD 原理图与 ST/TI 手册）。搬到别的 AI 工程时改配置即可，不要改本文件，详见 [parser-config](references/parser-config.md)。

### 0. 开工先解路由（每次都要）

```bash
python "<skill_dir>/scripts/parser_route.py" --root <总目录> --check
```

它打印：命中的配置文件、provider、可执行文件、探测结果、每种能力的命令模板、该 provider 已知的坑。**探测失败就停手**——不要用跑不通的配置去抽文本，然后误判文件坏了。

配置顺序：`--config` > `<总目录>/.hardware-intake.json` > skill 自带默认。覆盖文件可以只写 `{"active": "docling"}`。

`workbuddy-pdf` 这个 provider 的两个已知坑（配置里也记着）：

- 二进制搬家时 `run.sh` 会报 `CLI not found`，此时设 `WORKBUDDY_PDF` 指向 `~/.workbuddy/external-packages/pdf-cli/workbuddy-pdf.exe` 即可，**不要重装组件、不要改 `run.sh`**。
- 非 ASCII 路径下 `render_pages` 会失败而 `text` 正常，先复制到 ASCII 临时路径。

### 1. 按能力选格式（选错等于白跑）

| 源里是什么 | 用哪个能力 | 为什么 |
| --- | --- | --- |
| CAD 原理图（嘉立创 / Altium / KiCad 导出） | `vector_geometry` → `-f dxf` | 拿到每个文字的插入坐标 + 折线。**这是判定"网络标签贴在哪根引脚"的唯一可靠依据**，整页目视在缩略图级别读不出小字 |
| 原理图里的纯文本、网络名清单 | `text` → `-f md` | 顺序基本正确，用来通读有哪些器件与网络名 |
| 手册里的引脚表、复用表、地址表、寄存器表 | `text_tables` → `-f md-plain` | `md` 会丢表格，表格会以空行返回；`md-plain` 才保留 Markdown 表 |
| 只要某张表且要程序化处理 | `tables_json` → `-f table --table-format json` | 一表一文件，输出到目录 |
| 版面/阅读顺序 | `structure` → `-f structure` | **对 CAD 原理图无效**：整图会被识别成一个表格，cell 的 `paragraphs` 全空。只对手册类 PDF 有意义 |
| 无文字层 / 扫描件 / 局部截图 | `render_pages` → `-f png --dpi 150` + `ViewImage` | 渲染整份、无页范围参数；看出来的数值一律 `needs_review` |

换了 provider 之后，"用哪个格式"要按它 `capabilities` 重新判断；缺 `vector_geometry` 就等于做不了引脚级解析，那时不要硬上，直接把相关事实降为 `needs_review` 并写进 issue。

### 2. 图片与 OCR 的边界（能力可配，但不要临时装依赖）

- `ocr` 是一项**可选能力**：配置里没有 provider 实现它，就是没有。本机现状是 `pypdf` 有、`fitz`/`pdfplumber`/`docling`/`Pillow` 全无，也没有 poppler/ImageMagick，外部 OCR 类 skill 在本机市场目录里装不上。
- 所以：**扫描件不要指望 OCR 通吃**。先用 `text` 能力判断有没有文字层；没有就渲染 `render_pages` 交 `ViewImage` 看大结构，靠目视得到的事实一律 `needs_review`，阻塞项进 `review-questions.json`。
- 需要放大某个局部而本机没有裁切工具时：**不要写裁切脚本**，改用 `vector_geometry` 坐标定位（坐标能回答的就不靠眼睛）。
- 换到别的工程后如果那边有 OCR provider，把 `ocr` 加进 `capabilities_required` 让它成为硬性要求；没有就别在报告里假装做过 OCR。

### 3. 其余能力

| 要做的事 | 用什么 | 注意 |
| --- | --- | --- |
| 看图片 / 看原理图 | `ViewImage` | 一次只问一件具体的事，问题要自包含（模型看不到本对话） |
| 读文本 / 笔记 | `Read` | 左侧行号就是 one-based，直接用 |
| 算文件摘要 | `sha256sum <file>`（Windows 备选 `certutil -hashfile <file> SHA256`） | 命令不存在就写 `null`，不要为此装依赖 |
| 交付前自查 | `python "<skill_dir>/scripts/check_description.py" <json> --layout <总目录> --questions <review-questions.json>` | 无 `error` 才算过；`--strict` 把 warning 也当失败 |

`workbuddy-pdf` 的两个状态码：`69` = 组件还在后台下载，隔几秒重试同一条命令；`127` = 本机没有该能力，此时才换读取方式。

**非 ASCII 路径会踩坑**：路径含中文、方括号时 `-f png` 报 `cannot read the input PDF`，而 `-f md` 正常。先复制到纯 ASCII 临时路径。

禁止：自写 PDF 解析器、DXF 解析器、OCR 流水线、图像处理器、文字配对脚本、MCP server、新 CLI。

## 工作流

1. **枚举源目录。** 依次看 `input/sche/`、`input/datasheet/`、`input/descript/`，记下每个文件的相对路径、类型、可用摘要；缺哪个目录、哪个是空的，先记下。判断哪份是原理图、哪份是笔记、有没有多个版本。此时不写 JSON。顺手跑一次 `check_description.py --layout <总目录>`，先确认结构本身没问题（有些文件要等 JSON 存在后才能查引用）。
2. **定 MCU。** MCU 缺失、或不同源指向不同型号，先报告冲突（`target` 可以留 candidates 之外的 `conflict`），不要挑一个继续。`target.part_number` 必须是证据支持的型号字符串，不要从"看起来像 H7"推。若 `input/datasheet/` 有 MCU 手册，再按 `parsing-rules.md` 的 MCU capability 规则填写 `target.mcu`；没有手册或无法读出时保留空缺，不要根据型号猜测 `core`/`fpu`/`memory`。
3. **抽文字层。** PDF 走 `-f md`；需要表格数值（引脚清单、地址表）时走 `-f table`；笔记直接 `Read`。文字层只给"写了什么"，不给"连没连上"。
4. **看几何。** 对 CAD 导出的原理图，先 `-f dxf` 取每个文字的插入坐标：引脚名与引脚号同排、网络标签与引脚名同一 y、横坐标相邻，就是同一根引脚的候选。判不准再渲染成 PNG 用 `ViewImage` 目视。线是否连续、有没有 junction 点只能看图；肉眼含糊的一律进 `needs_review`。**不要**用自写的线段连通追踪去"算"网表——密集图纸很容易把整张并成一个网络，错的连通性比 `needs_review` 有害得多。

   **没有网络标签不等于没连接。** 地址脚、模式脚、WP/EN 这类 strap 通常用一根裸导线直接连到 GND/3.3V 符号，图上根本没有网络名。判断方式是看引脚末端（符号外那一小段）有没有后续线段、走向哪个电源符号。典型形态：
   - 一根竖线穿过多个引脚的末端，再接到 GND 符号 → 这些脚全部接地（A0/A1 常见）。
   - 引脚末端画一个 **X 叉号** → 不接（no-connect），不是"接某网络"。符号上的名字可能只是库里的名字（例如 INA220 的 pin3 标 Alert 但实际是 NC）。
   - 电源符号就是导线端点 + 旁边的 `GND`/`3.3V` 文字，短横线只是符号图形，不要当成元件。
   把这类事实标 `confirmed` 并在 excerpt 里写清"从引脚到 GND 符号的连续导线"，不要因为"没有网络名"就写 `needs_review`。
5. **建事实。** 按 [parsing-rules](references/parsing-rules.md) 把 MCU 物理引脚、MCU 外设信号、器件侧引脚、网络身份拆成各自独立的事实，再组装 `nets` → `interfaces`。同一个 SPI/I2C/UART 总线是一个 interface 带多个 device 端点，每个 device 的 CS/RESET/INT/EN 是独立网络。

   **先建引脚映射，再补其它。** 顺序是：器件信号脚 → 网络名 → MCU 物理引脚 → 该引脚在本型号上的可用外设（查 datasheet 复用表）。前两步只靠原理图，第三步靠坐标对齐，第四步必须回到 datasheet；四步都齐了这一行才算落地。先做全器件的映射，再做电源域和约束——映射缺行时，电源域再准也没用。
6. **定状态。** 每条事实和每条关系给 `confirmed` / `inferred` / `needs_review` / `conflict`，附 `source_refs` 和 `evidence`。定位不到具体页/区域/行的事实不算有证据。
7. **记问题。** 阻塞下游决策的缺失或冲突写进 `issues`（`severity: blocking`），并在 `review-questions.json` 里给出候选值和影响面。不要为了"看起来完整"猜一个值填进去。
8. **写盘并自查。** 写 `hardware-description.json` → 跑 `check_description.py` → 修到无 `error`。脚本查不出来的（比如"这条 excerpt 真的在那一页吗"）自己回看一遍。
9. **报告。** 输出路径、分析了哪些源、哪些没读成、开放问题、以及一句明确结论：能否交给下游。`status != completed` 时不许说"硬件已确认"。

## 定位约定（三个容易踩的坑）

- **页号统一 1-based。** schema 里 `page >= 1`。但 `workbuddy-pdf -f structure` 的 `source.page` 是 **0-based**，`-f png` 产出的 `page-0001.png` 是 **1-based**。写 JSON 一律换成 1-based；印刷页码和文件页序不一致时，在 `excerpt` 里注明（例如 `printed P3 / file page 5`）。
- **`region` 要有参照系。** 参照"该源在固定 DPI 下渲染出的像素图"，原点左上，`[left, top, right, bottom]`，必须 `right > left`、`bottom > top`。同一 source 用同一 DPI，把 DPI 写进 `source.description`。给不出坐标就省略 `region`，并把该事实降为 `needs_review`。
- **行号用 Read 给的。** `locator.line_start` / `line_end` 是 one-based，`line_end >= line_start`。

## 状态语义与传播

| 状态 | 含义 |
| --- | --- |
| `confirmed` | 源里明写，或"连续导线 + 网络标签 + 视觉上下文一致"这种无歧义连接 |
| `inferred` | 有证据支持的推理，但源没明说；必须在 `reason` 里写清怎么推出来的 |
| `needs_review` | 源缺失、看不清、需要假设，或者要靠 datasheet 才能定 |
| `conflict` | 两个以上源给出不兼容结论；候选值和各自证据都保留，不许私下选一个 |

传播规则：网络的某个成员不确认，这条 net 就不是 `confirmed`；interface 缺 `configuration` 的实值（mode/频率/位序/字长/CS 极性），就是 `needs_review`，不要用总线名填空。状态只降不升——`inferred` 不能因为"很合理"写成 `confirmed`。

## 交付前检查

- [ ] `parser_route.py --check` 退出码为 0（解析器路由通了才开工，通不了先修配置）
- [ ] `check_description.py` 没有 `error`（有 `review-questions.json` 时一并传 `--questions`，并带上 `--layout`）
- [ ] **每个 interface 的信号网络都能追到 MCU 引脚**：`controller` 非空的必须有 MCU 成员且 `pin.value` 有值；`controller` 为空的点对点链路在报告里说明为什么不经过 MCU
- [ ] **报告里打出了设备↔MCU 引脚表**，含 `needs_review` 的行，不省略
- [ ] 布局合规：`sche/`、`datasheet/`、`descript/` 都在报告里交代过；没被任何 source 引用的输入文件要么补引用、要么在报告里说明为什么不用
- [ ] 每条 fact 的 `source_refs` 与其 `evidence` 的 `source_id` 一致，且都存在于 `sources`
- [ ] 所有 `severity: blocking` + `status: open` 的 issue，要么在 `review-questions.json` 里有对应问题（`issue_id` 对上），要么在报告里说明为什么不用问
- [ ] `status` 与 issue 不矛盾：存在 open 的 blocking issue 时不能是 `completed`
- [ ] 只读来源；源目录里没多出任何文件
- [ ] 报告里点明了未读成 / 不支持的源文件

## 交接契约

下游（驱动生成）只消费这些：`target`、`components[id, reference, part_number]`、`interfaces[controller, signals → net → members(component, pin, signal)]`、`constraints`，以及所有非 `confirmed` 的清单。

其中 `interfaces` + `nets.members` 合起来就是驱动阶段唯一的接线真相：**控制器实例 → 信号 → 网络 → MCU 引脚 + 器件引脚**。阶段 2（datasheet）在这个骨架上补复用功能、寄存器与时序；阶段 3 不再回头读原理图。所以第 1 阶段漏一行，后面整条链路就缺一根线。

本层**不**证明电气正确、不证明生成代码正确、不证明板上行为。`status != completed` 时，下游必须先回答 `review-questions.json` 或书面接受该风险。

## 边界与反模式

- 网名像就合并网络 → 禁止。别名只在源明确表示等价时记录。
- 把交叉线当连接 → 禁止。没有 junction 标记或连续导线就是 `needs_review`。
- 从总线名推 SPI mode / 频率 / 位序 / 字长 / 电压 / 时序 → 禁止。取值未知就 `null` + issue。
- 从原理图引脚标签推 MCU 复用能力 → 禁止。那是 datasheet 的结论，本层只记"标签这么写"。
- 把 OCR 结果当 `confirmed` → 禁止。
- 为了好看补数据 → 禁止。缺就是缺，缺了写 issue 比编一个值成本低。

## 常见失败与处置

| 现象 | 处置 |
| --- | --- |
| `-f md` 报错、页面无文字 | 多半是扫描件且本机无 OCR 引擎；改用 `-f png` + `ViewImage` 目视，凡是靠目视读出的数值一律 `needs_review` |
| `-f png` 报 `cannot read the input PDF`，但 `-f md` 正常 | 输入路径含非 ASCII 字符。复制到纯 ASCII 临时路径再渲染 |
| 引脚/复用表抽出来是空的 | `md` 不保留表格。改用 `-f md-plain`，表格会以 Markdown 表出现 |
| `sh: workbuddy-pdf: CLI not found` | 新版 skill 目录下没有 `bin/`，二进制搬到了 `~/.workbuddy/external-packages/pdf-cli/workbuddy-pdf.exe`。设 `export WORKBUDDY_PDF=<该路径>`（PowerShell：`$env:WORKBUDDY_PDF=...`）后照常调用，不要重装组件 |
| `-f structure` 只返回几十段文字，或表格 cell 的 `paragraphs` 全空 | CAD 原理图的文字多是矢量图形，结构导出抓不全。改用 `-f dxf` 取坐标 |
| 想给每个位号自动配型号 | 禁止。重复图块（电机驱动、LED 阵列）里位号与型号的位置关系会串位，自动配对会给出看似合理的错值。按文字层顺序读，读不准就留空 |
| 需要放大某块电路，但本机没有 Pillow/ImageMagick/poppler | 不要自造裁切工具。用 DXF 文字坐标定位，坐标能回答的就别靠眼睛；确实要看的，渲染整页交 `ViewImage` 并接受"只能看大结构"的局限 |
| 多版本原理图 | 各自作为独立 `source`；同一位号不同接法 → `conflict`，不许按日期"用新版覆盖旧版" |
| 引脚清单是 PDF 表格 | `-f md-plain` 或 `-f table --table-format json` 提出来，再抽代表性几页核对原页，行列合并容易错 |
| 原理图页数很多 | 先用 `-f md` 搜型号/位号定位命中页，再只对必要页做目视；`-f png` 会渲染整份 |
| 用户只给了一张局部截图 | 明确写出"只有局部证据"，整体网络拓扑标 `needs_review`，不要外推 |
| 符号上的引脚名与器件手册不一致 | 这是真实发现，写 `issue`：可能是换用了同封装型号，也可能符号库用错。不要按符号名继续往下推 |
| `parser_route.py` 报某能力 `missing` | 该能力在当前 provider 下没有实现。先换 provider 或补配置，**不要**临时写解析代码；确实补不了就把依赖该能力的事实降为 `needs_review` |
| `parser_route.py` 探针失败 | 配置指向了本机没装的东西。改 `active` 或改 `locate`/`probe`，不要在 skill 里加回退逻辑 |
