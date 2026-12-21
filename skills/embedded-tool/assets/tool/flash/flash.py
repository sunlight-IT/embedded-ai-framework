#!/usr/bin/env python3
"""STM32H743 flash script (cross-platform, OpenOCD).

依赖 flash.json 配置文件，支持多调试器配置。
配置文件必须存在，否则脚本报错退出。
"""

import argparse
import json
import sys
import subprocess
from pathlib import Path

RED = "\033[31m"
GREEN = "\033[32m"
CYAN = "\033[36m"
YELLOW = "\033[33m"
RESET = "\033[0m"

SCRIPT_DIR = Path(__file__).resolve().parent
DEFAULT_CONFIG_FILE = SCRIPT_DIR / "flash.json"


def load_config(config_path: Path) -> dict:
    """加载配置文件，文件不存在时报错退出。"""
    if not config_path.exists():
        print(f"{RED}[FLASH] FAILED: Config file not found: {config_path}{RESET}")
        print(f"  Please create {config_path.name} with the following structure:")
        print(f"  Please refer to tool/flash/flash.json for the correct format.")
        print(f"  Required fields: adapters, default_adapter, modes")
        sys.exit(1)

    with open(config_path, "r", encoding="utf-8") as f:
        return json.load(f)


def get_adapter_config(cfg: dict, adapter_name: str | None) -> dict:
    """获取指定调试器的配置，不存在时报错。"""
    adapters = cfg.get("adapters", {})

    if not adapters:
        print(f"{RED}[FLASH] FAILED: No 'adapters' section found in config file{RESET}")
        sys.exit(1)

    # 如果未指定 adapter，使用默认
    if adapter_name is None:
        adapter_name = cfg.get("default_adapter", "")
        if not adapter_name:
            print(f"{RED}[FLASH] FAILED: No adapter specified and no 'default_adapter' in config{RESET}")
            print(f"  Available adapters: {', '.join(adapters.keys())}")
            sys.exit(1)

    if adapter_name not in adapters:
        print(f"{RED}[FLASH] FAILED: Adapter '{adapter_name}' not found in config file{RESET}")
        print(f"  Available adapters: {', '.join(adapters.keys())}")
        sys.exit(1)

    return adapters[adapter_name]


def resolve_path(cfg: dict, key: str) -> Path:
    """从配置中解析路径，基于 project_root"""
    paths = cfg.get("paths", {})
    project_root = paths.get("project_root", "..")
    path_value = paths.get(key)
    if path_value:
        return (SCRIPT_DIR / project_root / path_value).resolve()
    return Path()


def find_firmware(cfg: dict, mode: str) -> Path:
    """查找固件文件路径"""
    modes = cfg.get("modes", {})
    mode_cfg = modes.get(mode, {})
    firmware_path = mode_cfg.get("firmware")
    if firmware_path:
        paths = cfg.get("paths", {})
        project_root = paths.get("project_root", "..")
        return (SCRIPT_DIR / project_root / firmware_path).resolve()
    return Path()


def find_elf(cfg: dict, mode: str) -> Path:
    """查找 ELF 文件路径"""
    modes = cfg.get("modes", {})
    mode_cfg = modes.get(mode, {})
    elf_path = mode_cfg.get("elf")
    if elf_path:
        paths = cfg.get("paths", {})
        project_root = paths.get("project_root", "..")
        return (SCRIPT_DIR / project_root / elf_path).resolve()
    return Path()


def flash(hex_path: Path, adapter_cfg: dict):
    hex_str = str(hex_path).replace("\\", "/")
    interface = adapter_cfg["interface"]
    target = adapter_cfg["target"]
    speed_khz = adapter_cfg["speed_khz"]
    extra_args = adapter_cfg.get("extra_args", [])

    print(f"{CYAN}[FLASH] Starting flash ...{RESET}")
    print(f"  HEX:       {hex_str}")
    print(f"  Interface: {interface}")
    print(f"  Target:    {target}")
    print(f"  Speed:     {speed_khz} kHz")

    cmd = [
        "openocd",
        "-f", f"interface/{interface}.cfg",
        "-f", f"target/{target}.cfg",
    ]

    cmd.extend([
        "-c", f"adapter speed {speed_khz}",
    ])

    if extra_args:
        cmd.extend(extra_args)

    cmd.extend([
        "-c", f'program "{hex_str}" verify reset exit',
    ])

    result = subprocess.run(cmd, capture_output=True, text=True)
    all_output = result.stdout + result.stderr
    print(all_output)

    if result.returncode == 0 and "Verified OK" in all_output and "Resetting Target" in all_output:
        print(f"\n{GREEN}[FLASH] SUCCESS - Verified OK, Target Reset{RESET}")
        return 0
    else:
        print()
        if "open failed" in all_output:
            print(f"{RED}[FLASH] FAILED: Debugger not connected (check USB){RESET}")
        elif "target not halted" in all_output:
            print(f"{RED}[FLASH] FAILED: Target not halted (try hardware reset){RESET}")
        elif "flash write failed" in all_output:
            print(f"{RED}[FLASH] FAILED: Flash write error (check Option Bytes / RDP level){RESET}")
        elif "timeout" in all_output:
            print(f"{RED}[FLASH] FAILED: Connection timeout (check SWD wiring / power){RESET}")
        elif "init mode failed" in all_output:
            print(f"{RED}[FLASH] FAILED: Cannot connect to target (check SWD wiring / target power){RESET}")
        else:
            print(f"{RED}[FLASH] FAILED: Unknown error (exit code {result.returncode}){RESET}")
        return 1


def main():
    parser = argparse.ArgumentParser(description="STM32H743 Flash Script")
    parser.add_argument(
        "--mode",
        choices=["Debug", "Release"],
        default=None,
        help="Build mode (default: Debug)",
    )
    parser.add_argument(
        "--adapter",
        default=None,
        help="Adapter name from config file (e.g., stlink, cmsis-dap)",
    )
    parser.add_argument(
        "--file",
        default=None,
        help="Explicit firmware file path (overrides auto-detect)",
    )
    parser.add_argument(
        "--config",
        default=str(DEFAULT_CONFIG_FILE),
        help=f"JSON config file path (default: {DEFAULT_CONFIG_FILE.name})",
    )
    args = parser.parse_args()

    # 加载配置，文件不存在时报错
    cfg = load_config(Path(args.config))

    # 获取调试器配置，不存在时报错
    adapter_cfg = get_adapter_config(cfg, args.adapter)

    mode = args.mode or "Debug"

    if args.file:
        hex_path = Path(args.file).resolve()
    else:
        hex_path = find_firmware(cfg, mode)

    if not hex_path.exists():
        elf_path = find_elf(cfg, mode)
        if elf_path.exists():
            print(f"{YELLOW}[FLASH] HEX not found, but ELF exists. Run build first to generate HEX.{RESET}")
            print(f"  Expected HEX: {hex_path}")
            print(f"  Found ELF:    {elf_path}")
        else:
            print(f"{RED}[FLASH] FAILED: No build output found for {mode} mode{RESET}")
            print(f"  Run: python build.py all --mode {mode}")
        sys.exit(1)

    sys.exit(flash(hex_path, adapter_cfg))


if __name__ == "__main__":
    main()