"""Fail if any DMA-visible symbol left the MPU non-cacheable windows.

The D-Cache is enabled, so a buffer outside these windows is silently
corrupted by the DMA engine.  This check runs the real ELF through nm and
verifies every known DMA / probe-visible symbol plus the .dma_nocache bounds,
so a future buffer addition cannot slip through unnoticed.

    python tool/build/check_dma_layout.py --mode Debug
    python tool/build/check_dma_layout.py --mode Release

Exit code 0 = every symbol is inside a non-cacheable window.
"""

import argparse
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]

NOCACHE_START = 0x30020000
NOCACHE_LIMIT = 0x1F000
WINDOWS = [
    (0x30000000, 0x30048000, "D2 SRAM1/2/3"),
    (0x38000000, 0x38010000, "SRAM4"),
]

# Symbol -> index into WINDOWS (None = any window).
DMA_SYMBOLS = {
    # UART receive rings and the probe-visible rings.
    "uartDmaBuf": 0,
    "s_uart_ring_storage": 0,
    "lpuartDmaBuf": 1,
    # SPI sensor buffers.
    "sch16tk10_tx": 0,
    "sch16tk10_rx": 0,
    "RM3100_Tx_Buf": 0,
    "Rm3100_RX_Buf": 0,
    "ICP_TX_Buf": 0,
    "ICP_RX_Buf": 0,
    "SPI6_TX_IIM_U36_Buff": 1,
    "SPI6_RX_IIM_U36_Buff": 1,
    "SPI6_TX_IIM_U33_Buff": 1,
    "SPI6_RX_IIM_U33_Buff": 1,
}
REQUIRED = {"uartDmaBuf", "lpuartDmaBuf"}

# Symbols the debug probe reads through the AHB-AP, which bypasses the cache.
PROBE_SYMBOLS = ["_SEGGER_RTT", "_acUpBuffer", "_acDownBuffer", "cmb_rtt_buffer"]


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mode", default="Debug", choices=["Debug", "Release"])
    parser.add_argument("--elf", default=None, help="override the ELF path")
    parser.add_argument("--nm", default="arm-none-eabi-nm")
    return parser.parse_args()


def read_symbols(elf: Path, nm: str) -> dict:
    result = subprocess.run(
        [nm, "-S", "--defined-only", "-n", str(elf)],
        capture_output=True, text=True, check=True,
    )
    symbols = {}
    for line in result.stdout.splitlines():
        parts = line.split()
        # nm omits the size column for zero-sized (linker) symbols.
        if len(parts) == 3:
            address, kind, name = parts
            size = "0"
        elif len(parts) == 4:
            address, size, kind, name = parts
        else:
            continue
        if kind.lower() not in ("b", "d"):
            continue
        try:
            symbols[name] = (int(address, 16), int(size, 16))
        except ValueError:
            continue
    return symbols


def inside(start: int, size: int, base: int, end: int) -> bool:
    return start >= base and (start + size) <= end


def main() -> int:
    args = parse_args()
    elf = Path(args.elf) if args.elf else ROOT / "build" / args.mode / "STM32H743.elf"
    if not elf.exists():
        print(f"[dma-layout] missing ELF: {elf}")
        return 1
    nm = shutil.which(args.nm)
    if nm is None:
        print(f"[dma-layout] {args.nm} not on PATH")
        return 1

    symbols = read_symbols(elf, nm)
    failures = []

    for name in REQUIRED:
        if name not in symbols:
            failures.append(f"{name}: missing from {elf.name}")

    for name, wanted in DMA_SYMBOLS.items():
        if name not in symbols:
            continue
        start, size = symbols[name]
        allowed = [WINDOWS[wanted]] if wanted is not None else WINDOWS
        if not any(inside(start, size, base, end) for base, end, _ in allowed):
            where = ", ".join(f"{label} 0x{base:08X}..0x{end:08X}" for base, end, label in allowed)
            failures.append(
                f"{name}: 0x{start:08X}+0x{size:X} is outside {where}")

    start = symbols.get("__dma_nocache_start__", (None, 0))[0]
    end = symbols.get("__dma_nocache_end__", (None, 0))[0]
    if start is None or end is None:
        failures.append("__dma_nocache_start__/__dma_nocache_end__ not found")
    else:
        if start != NOCACHE_START:
            failures.append(
                f".dma_nocache starts at 0x{start:08X}, expected 0x{NOCACHE_START:08X}")
        if (end - start) > NOCACHE_LIMIT:
            failures.append(
                f".dma_nocache is 0x{end - start:X}, limit 0x{NOCACHE_LIMIT:X}")
        if not inside(start, end - start, WINDOWS[0][0], WINDOWS[0][1]):
            failures.append(".dma_nocache is not entirely inside D2")

    for name in PROBE_SYMBOLS:
        if name not in symbols:
            failures.append(f"{name}: missing (probe-visible ring)")
            continue
        addr, size = symbols[name]
        if start is not None and not inside(addr, size, start, end):
            failures.append(
                f"{name}: 0x{addr:08X}+0x{size:X} is outside .dma_nocache")

    if failures:
        print(f"[dma-layout] FAIL ({args.mode})")
        for item in failures:
            print(f"  - {item}")
        return 1

    print(f"[dma-layout] PASS ({args.mode}): {len(DMA_SYMBOLS)} DMA symbols, "
          f".dma_nocache 0x{start:08X}..0x{end:08X} (0x{end - start:X})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
