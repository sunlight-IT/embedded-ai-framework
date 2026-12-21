"""HAL -> LL 迁移自检（仅用于迁移任务，不参与日常构建与测试）.

完整规则见 `doc/2026-12-03-hal-to-ll-migration-rules.md`。本脚本只实现其中
**可静态判定且零误报**的子集，用于迁移收尾时快速拦下最常见的几类回退：

    B1  整寄存器拼位写
    B3  自创刷写/同步宏
    A4  第二套关闭函数（收尾路径分裂）
    C1  初始化函数里使能外设
    C2  缺 `USE_FULL_LL_DRIVER` 或未编译 `ll_xxx.c`
    D2  在 close 之外读 `CSTART` 判断启动
    E1  用 DWT 差值做超时比较
    F4  调试变量残留

用法（仅在迁移任务收尾时跑，不接入 build.py / verify.py）：

    python tool/tests/check_ll_migration.py
    python tool/tests/check_ll_migration.py --verbose

退出码：0 全部通过；1 存在违规；2 迁移目标文件缺失。

新增一个外设（如 UART）完成迁移后，在 `TARGETS` 里加一行即可纳入检查。
"""

from __future__ import annotations

import argparse
import re
import sys
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
CMAKE_LISTS = ROOT / "cmake/stm32cubemx/CMakeLists.txt"


@dataclass(frozen=True)
class Target:
    """一个已迁移外设的驱动与其 LL 构建依赖.

    `close_func` is None for peripherals whose start/stop is per-channel and
    has no single shared close (PWM); `start_flag` is the "transfer started"
    bit that must not be used as a success test (SPI only).
    """

    name: str
    source: str
    ll_prefix: str
    init_func: str
    ll_sources: tuple[str, ...]
    close_func: str | None = None
    start_flag: str | None = None
    enable_pattern: str | None = None


# 只登记“已经完成 LL 迁移”的驱动。UART / ADC 迁移完成后再加入。
TARGETS: tuple[Target, ...] = (
    Target(
        name="spi",
        source="Usr/driver/spi_driver.c",
        ll_prefix="LL_SPI_",
        init_func="spiApplyConfig",
        ll_sources=("stm32h7xx_ll_spi.c",),
        close_func="spiClose",
        start_flag="CR1_CSTART",
        enable_pattern="LL_SPI_Enable(",
    ),
    Target(
        name="pwm",
        source="Usr/driver/pwm_driver.c",
        ll_prefix="LL_TIM_",
        init_func="pwmInitTimer",
        ll_sources=("stm32h7xx_ll_tim.c", "stm32h7xx_ll_rcc.c"),
        enable_pattern="LL_TIM_EnableCounter(",
    ),
    Target(
        name="uart",
        source="Usr/driver/uart_driver.c",
        ll_prefix="LL_USART_",
        init_func="uartApplyConfig",
        ll_sources=("stm32h7xx_ll_usart.c", "stm32h7xx_ll_rcc.c"),
        close_func="uartEndRxTransfer",
        enable_pattern="LL_USART_Enable(",
    ),
)

SECOND_CLOSE_NAMES = ("spiHardClose", "spiFastClose", "spiQuickClose", "spiLiteClose",
                      "uartHardClose", "uartFastClose", "uartQuickClose",
                      "uartLiteClose")

# 允许行内/上方注释登记的单点例外，写法 `/* B1-EXEMPT: 原因 */`。
EXEMPT_MARKER = "B1-EXEMPT"
EXEMPT_LOOKBACK = 4


def strip_comments_and_strings(text: str) -> str:
    """把注释与字符串内容替换为空格，保留换行与字符位置。

    不做这一步，规则文档里的示例代码和注释会让正则误报。
    """
    out: list[str] = []
    i = 0
    n = len(text)
    state = "code"
    while i < n:
        ch = text[i]
        nxt = text[i + 1] if i + 1 < n else ""
        if state == "code":
            if ch == "/" and nxt == "/":
                state, i = "line", i + 2
                out.append("  ")
                continue
            if ch == "/" and nxt == "*":
                state, i = "block", i + 2
                out.append("  ")
                continue
            if ch == '"':
                state, i = "string", i + 1
                out.append(" ")
                continue
            if ch == "'":
                state, i = "char", i + 1
                out.append(" ")
                continue
            out.append(ch)
            i += 1
            continue
        if state == "line":
            out.append("\n" if ch == "\n" else " ")
            if ch == "\n":
                state = "code"
            i += 1
            continue
        if state == "block":
            if ch == "*" and nxt == "/":
                state, i = "code", i + 2
                out.append("  ")
                continue
            out.append("\n" if ch == "\n" else " ")
            i += 1
            continue
        if state in ("string", "char"):
            if ch == "\\":
                out.append("  ")
                i += 2
                continue
            if (state == "string" and ch == '"') or (state == "char" and ch == "'"):
                state = "code"
                out.append(" ")
            else:
                out.append("\n" if ch == "\n" else " ")
            i += 1
            continue
        # 不应到达
        out.append(ch)
        i += 1
    return "".join(out)


def _match_brace(stripped: str, open_idx: int) -> int:
    depth = 0
    for k in range(open_idx, len(stripped)):
        if stripped[k] == "{":
            depth += 1
        elif stripped[k] == "}":
            depth -= 1
            if depth == 0:
                return k
    return -1


def find_definitions(stripped: str, name: str) -> list[tuple[int, int]]:
    """返回函数定义的 (body_open, body_close) 字符区间列表；跳过原型声明."""
    spans: list[tuple[int, int]] = []
    for m in re.finditer(rf"\b{re.escape(name)}\s*\(", stripped):
        i = m.end() - 1
        depth = 0
        while i < len(stripped):
            if stripped[i] == "(":
                depth += 1
            elif stripped[i] == ")":
                depth -= 1
                if depth == 0:
                    break
            i += 1
        if i >= len(stripped):
            continue
        j = i + 1
        while j < len(stripped) and stripped[j] in " \t\r\n":
            j += 1
        if j < len(stripped) and stripped[j] == "{":
            close = _match_brace(stripped, j)
            if close > 0:
                spans.append((j, close))
    return spans


def line_of(stripped: str, index: int) -> int:
    return stripped.count("\n", 0, index) + 1


class Report:
    def __init__(self, verbose: bool) -> None:
        self.verbose = verbose
        self.items: list[str] = []

    def add(self, rule: str, path: str, line: int, message: str) -> None:
        self.items.append(f"{path}:{line}: [{rule}] {message}")

    def note(self, text: str) -> None:
        if self.verbose:
            print(f"    {text}")

    def ok(self) -> bool:
        return not self.items


def _exempt(raw: str, line: int) -> bool:
    """该行或其上方几行是否登记了 B1-EXEMPT."""
    lines = raw.splitlines()
    start = max(0, line - 1 - EXEMPT_LOOKBACK)
    return any(EXEMPT_MARKER in lines[i] for i in range(start, min(line, len(lines))))


def check_register_write(stripped: str, raw: str, rel: str, rep: Report) -> None:
    """B1：禁止 `spi->CFG1 = ...` 这类整寄存器写（只允许单点位 SET_BIT/CLEAR_BIT）."""
    pattern = re.compile(r"->\s*([A-Z][A-Z0-9_]{1,})\s*=(?!=)")
    hits = list(pattern.finditer(stripped))
    rep.note(f"B1 扫描整寄存器写：{len(hits)} 处")
    for m in hits:
        line = line_of(stripped, m.start())
        if _exempt(raw, line):
            rep.note(f"B1 例外（已登记）：{rel}:{line} ->{m.group(1)}")
            continue
        rep.add("B1", rel, line,
                f"整寄存器写 ->{m.group(1)}；改用 LL_xxx_Set*/Init，"
                "确需单 bit 时用 SET_BIT/CLEAR_BIT 并在驱动内注明依据"
                f"（确属 LL 未封装时写 `{EXEMPT_MARKER}: 原因` 登记）")


def check_custom_flush(stripped: str, raw: str, rel: str, rep: Report) -> None:
    """B3：禁止自创的刷写/同步宏（HAL 里没有对应机制的）."""
    hits = [m for m in re.finditer(r"#\s*define\s+([A-Za-z_][A-Za-z0-9_]*)", raw)
            if "FLUSH" in m.group(1).upper()]
    rep.note(f"B3 扫描自创刷写宏：{len(hits)} 处")
    for m in hits:
        rep.add("B3", rel, line_of(raw, m.start()),
                f"自创刷写宏 {m.group(1)}；HAL 无对应机制，"
                "删掉或先在规则文档 G 节登记并给出实测依据")


def check_single_close(stripped: str, rel: str, target: Target, rep: Report) -> None:
    """A4：正常/超时/错误/abort 必须共用同一个关闭函数."""
    if target.close_func is None:
        rep.note("A4 无统一关闭函数（按通道启停），跳过")
        return

    spans = find_definitions(stripped, target.close_func)
    rep.note(f"A4 {target.close_func} 定义数：{len(spans)}")
    if len(spans) != 1:
        rep.add("A4", rel, 1,
                f"{target.close_func} 定义出现 {len(spans)} 次，应只有 1 个统一收尾"
                "（原型声明不计）")

    for name in SECOND_CLOSE_NAMES:
        m = re.search(rf"\b{re.escape(name)}\s*\(", stripped)
        if m:
            rep.add("A4", rel, line_of(stripped, m.start()),
                    f"发现第二套关闭函数 {name}；所有出口必须走 {target.close_func}")


def check_enable_in_init(stripped: str, rel: str, target: Target, rep: Report) -> None:
    """C1：LL 的 Init 只配参数，使能必须是独立显式步骤（C1）."""
    if target.enable_pattern is None:
        return

    spans = find_definitions(stripped, target.init_func)
    rep.note(f"C1 {target.init_func} 定义数：{len(spans)}")
    for start, close in spans:
        body = stripped[start:close]
        m = re.search(re.escape(target.enable_pattern), body)
        if m:
            rep.add("C1", rel, line_of(stripped, start + m.start()),
                    f"{target.init_func}() 内出现 {target.enable_pattern}；"
                    "使能应放在传送/启动路径，LL_Init 不置使能位")


def check_cstart_scope(stripped: str, rel: str, target: Target, rep: Report) -> None:
    """D2：不得用“启动位仍置位”判断启动成功；该位只允许出现在 close 内."""
    if target.start_flag is None:
        rep.note("D2 无启动位（按通道启停），跳过")
        return

    spans = find_definitions(stripped, target.close_func) if target.close_func else []
    allowed: list[tuple[int, int]] = [(s, c) for s, c in spans]

    hits = list(re.finditer(rf"\b[A-Z0-9_]*{re.escape(target.start_flag)}\b", stripped))
    rep.note(f"D2 扫描 {target.start_flag}：{len(hits)} 处")
    for m in hits:
        pos = m.start()
        if any(a <= pos <= b for a, b in allowed):
            continue
        rep.add("D2", rel, line_of(stripped, pos),
                f"{target.start_flag} 出现在关闭路径之外；启动成功与否不能用该位判断"
                "（H7 需 TXDR 写入后硬件才自清）")


def check_dwt_timeout(stripped: str, rel: str, rep: Report) -> None:
    """E1：超时必须用 HAL_GetTick，禁止用 DWT 差值比较."""
    hits = list(re.finditer(r"dwtElapsedCycles\s*\([^()]*\)\s*(>=|>)", stripped))
    rep.note(f"E1 扫描 DWT 超时比较：{len(hits)} 处")
    for m in hits:
        rep.add("E1", rel, line_of(stripped, m.start()),
                "用 dwtElapsedCycles() 与预算比较做超时；改为 "
                "(HAL_GetTick() - startTick) >= timeoutMs")


def check_debug_leftover(stripped: str, rel: str, rep: Report) -> None:
    """F4：临时调试变量/标记必须删除."""
    names = {m.group(0) for m in re.finditer(r"\b[A-Za-z_][A-Za-z0-9_]*[Dd]bg[A-Za-z0-9_]*\b",
                                            stripped)}
    rep.note(f"F4 扫描调试标识：{len(names)} 个")
    for name in sorted(names):
        m = re.search(rf"\b{re.escape(name)}\b", stripped)
        assert m is not None
        rep.add("F4", rel, line_of(stripped, m.start()),
                f"调试标识 {name} 残留；根因确认后删除并重跑全部验证")


def check_build_prereq(stripped: str, rel: str, target: Target, rep: Report) -> None:
    """C2：用到 LL_xxx_Init 就必须有 USE_FULL_LL_DRIVER 且编译 ll_xxx.c."""
    if f"{target.ll_prefix}Init(" not in stripped:
        return
    if not CMAKE_LISTS.is_file():
        rep.add("C2", "cmake/stm32cubemx/CMakeLists.txt", 1, "构建清单缺失")
        return
    text = CMAKE_LISTS.read_text(encoding="utf-8", errors="replace")
    rep.note(f"C2 检查 {', '.join(target.ll_sources)} 与 USE_FULL_LL_DRIVER")
    if "USE_FULL_LL_DRIVER" not in text:
        rep.add("C2", "cmake/stm32cubemx/CMakeLists.txt", 1,
                "未定义 USE_FULL_LL_DRIVER；LL_xxx_InitTypeDef/Init/StructInit 会编译失败")
    for source in target.ll_sources:
        if source not in text:
            rep.add("C2", "cmake/stm32cubemx/CMakeLists.txt", 1,
                    f"未把 {source} 加入编译；会 undefined reference")


def run(verbose: bool) -> int:
    rep = Report(verbose)
    missing: list[str] = []

    for target in TARGETS:
        source = ROOT / target.source
        if not source.is_file():
            missing.append(target.source)
            continue
        raw = source.read_text(encoding="utf-8", errors="replace")
        stripped = strip_comments_and_strings(raw)
        if verbose:
            print(f"  [{target.name}] {target.source}")

        check_register_write(stripped, raw, target.source, rep)
        check_custom_flush(stripped, raw, target.source, rep)
        check_single_close(stripped, target.source, target, rep)
        check_enable_in_init(stripped, target.source, target, rep)
        check_cstart_scope(stripped, target.source, target, rep)
        check_dwt_timeout(stripped, target.source, rep)
        check_debug_leftover(stripped, target.source, rep)
        check_build_prereq(stripped, target.source, target, rep)

    for path in missing:
        print(f"迁移目标缺失：{path}", file=sys.stderr)

    if rep.items:
        print("HAL -> LL 迁移自检发现问题：")
        for item in rep.items:
            print(f"  {item}")
        print()
        print("规则原文：doc/2026-12-03-hal-to-ll-migration-rules.md")
        return 1

    if missing:
        return 2

    names = ", ".join(t.name for t in TARGETS)
    print(f"HAL -> LL 迁移自检通过（{names}）")
    print("已检查：B1 B3 A4 C1 C2 D2 E1 F4；其余条款为人工/硬件验证项，见规则文档")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="HAL -> LL 迁移自检（仅迁移任务使用）")
    parser.add_argument("-v", "--verbose", action="store_true",
                        help="打印逐项扫描计数")
    args = parser.parse_args(argv)
    return run(args.verbose)


if __name__ == "__main__":
    raise SystemExit(main())
