#!/usr/bin/env python3
"""STM32H743 RTT script (cross-platform, OpenOCD).

通过 OpenOCD 的 RTT server 将 SEGGER RTT 输出转发到终端并写入日志文件。
所有探针参数、ELF 路径、RTT 参数均来自 rtt.json，脚本本身不硬编码路径。
"""

import argparse
import json
import os
import re
import shutil
import socket
import struct
import subprocess
import sys
import tempfile
import time
from pathlib import Path

RED = "\033[31m"
GREEN = "\033[32m"
CYAN = "\033[36m"
YELLOW = "\033[33m"
RESET = "\033[0m"

SCRIPT_DIR = Path(__file__).resolve().parent
DEFAULT_CONFIG_FILE = SCRIPT_DIR / "rtt.json"

# modes.<mode> 中可用的固件路径键，按优先级排列。
# AXF 是 ELF 容器，三种键最终都走同一套符号解析。
SUPPORTED_IMAGE_KEYS = ("image", "elf", "axf")

ERROR_PATTERNS = [
    "libusb_open() failed",
    "open failed",
    "Invalid control block ID",
    "No control block found",
    "Address already in use",
    "could not bind",
    "not halted",
    "Error: ",
]

BANNER_PATTERNS = [
    "Open On-Chip Debugger",
    "Licensed under GNU GPL",
    "For bug reports",
    "openocd.org/doc",
]


# ---------------------------------------------------------------------------
# 内置 ELF/AXF 符号解析
#
# AXF（ARM Executable Format）是 ARM 工具链产出的 ELF 容器，与 .elf 共用同一条
# 解析路径：读取 ELF 头、节头表、.symtab/.dynsym 及其字符串表，只取符号地址与
# 大小。外部符号工具缺失或无法识别文件时，靠它定位 _SEGGER_RTT。
# ---------------------------------------------------------------------------

ELF_MAGIC = b"\x7fELF"
SHT_SYMTAB = 2
SHT_DYNSYM = 11
SHN_UNDEF = 0
MAX_SECTIONS = 65535
MAX_TABLE_BYTES = 256 * 1024 * 1024

MACHINE_NAMES = {3: "x86", 40: "ARM", 62: "x86-64", 183: "AArch64", 243: "RISC-V"}
ELF_TYPE_NAMES = {0: "none", 1: "rel", 2: "exec", 3: "dyn", 4: "core"}


class ImageFormatError(Exception):
    """固件文件不是可解析的 ELF/AXF，或结构损坏。"""

    def __init__(self, code, message, details=None):
        super().__init__(message)
        self.code = code
        self.message = message
        self.details = details or {}


def _unpackAt(fmt, handle, offset, size):
    handle.seek(offset)
    raw = handle.read(size)
    if len(raw) != size:
        raise ImageFormatError(
            "image_truncated",
            "文件在读取结构时提前结束",
            {"offset": offset, "want": size, "got": len(raw)},
        )
    return struct.unpack(fmt, raw)


def _readElfHeader(handle, path):
    handle.seek(0, 2)
    fileSize = handle.tell()
    handle.seek(0)
    ident = handle.read(16)
    if len(ident) < 16:
        raise ImageFormatError(
            "image_too_small",
            "文件不足 16 字节，不可能是 ELF/AXF",
            {"path": str(path), "size": fileSize},
        )
    if not ident.startswith(ELF_MAGIC):
        raise ImageFormatError(
            "image_not_elf",
            "文件不是 ELF/AXF 格式（缺少 ELF 魔数）",
            {"path": str(path), "magic": ident[:4].hex(" ")},
        )
    if ident[4] not in (1, 2):
        raise ImageFormatError("image_class_unsupported", f"不支持的 ELF 位宽标识: {ident[4]}", {"path": str(path)})
    if ident[5] not in (1, 2):
        raise ImageFormatError("image_endian_unsupported", f"不支持的 ELF 字节序标识: {ident[5]}", {"path": str(path)})

    endian = "<" if ident[5] == 1 else ">"
    if ident[4] == 1:
        body = _unpackAt(endian + "HHIIIIIHHHHHH", handle, 16, 36)
        elfClass = 32
    else:
        body = _unpackAt(endian + "HHIQQQIHHHHHH", handle, 16, 48)
        elfClass = 64
    (eType, eMachine, _version, _entry, _phoff, eShoff, _flags,
     _eEhsize, _phentsize, _phnum, eShentsize, eShnum, eShstrndx) = body

    return {
        "path": str(path),
        "fileSize": fileSize,
        "class": elfClass,
        "endian": "little" if endian == "<" else "big",
        "endianChar": endian,
        "type": eType,
        "machine": eMachine,
        "shoff": eShoff,
        "shentsize": eShentsize,
        "shnum": eShnum,
        "shstrndx": eShstrndx,
    }


def _sectionFormat(header):
    if header["class"] == 32:
        return header["endianChar"] + "IIIIIIIIII", 40
    return header["endianChar"] + "IIQQQQIIQQ", 64


def _decodeSection(values):
    (shName, shType, shFlags, shAddr, shOffset, shSize,
     shLink, shInfo, _shAddralign, shEntsize) = values
    return {
        "nameOffset": shName,
        "type": shType,
        "flags": shFlags,
        "address": shAddr,
        "offset": shOffset,
        "size": shSize,
        "link": shLink,
        "info": shInfo,
        "entsize": shEntsize,
    }


def _readSectionHeaders(handle, header):
    if header["shoff"] == 0 or header["shentsize"] == 0:
        return []
    fmt, expectedSize = _sectionFormat(header)
    entSize = header["shentsize"]
    if entSize < expectedSize:
        raise ImageFormatError(
            "image_bad_section_header",
            f"节头项大小 {entSize} 小于 {header['class']} 位 ELF 的最小值 {expectedSize}",
            {"path": header["path"]},
        )

    shnum = header["shnum"]
    if shnum == 0:
        # 扩展编号：真实节数存放在 0 号节头的 sh_size 字段。
        shnum = _decodeSection(_unpackAt(fmt, handle, header["shoff"], expectedSize))["size"]
    if shnum <= 0 or shnum > MAX_SECTIONS:
        raise ImageFormatError("image_bad_section_count", f"节数量异常: {shnum}", {"path": header["path"]})

    handle.seek(header["shoff"])
    raw = handle.read(entSize * shnum)
    if len(raw) != entSize * shnum:
        raise ImageFormatError("image_truncated", "节头表被截断", {"path": header["path"]})
    return [
        _decodeSection(struct.unpack(fmt, raw[index * entSize:index * entSize + expectedSize]))
        for index in range(shnum)
    ]


def _readStringTable(handle, section):
    if section["size"] <= 0 or section["size"] > MAX_TABLE_BYTES:
        return b""
    handle.seek(section["offset"])
    return handle.read(section["size"])


def _stringAt(table, offset):
    if offset < 0 or offset >= len(table):
        return ""
    end = table.find(b"\x00", offset)
    return table[offset:end if end >= 0 else len(table)].decode("utf-8", "replace")


def describeImage(path):
    """返回 ELF/AXF 结构概要；不是 ELF 容器时抛 ImageFormatError。"""
    with open(path, "rb") as handle:
        header = _readElfHeader(handle, path)
        sections = _readSectionHeaders(handle, header)
    return {
        "path": str(path),
        "format": "elf",
        "class": header["class"],
        "endian": header["endian"],
        "type": header["type"],
        "typeName": ELF_TYPE_NAMES.get(header["type"], f"0x{header['type']:x}"),
        "machine": header["machine"],
        "machineName": MACHINE_NAMES.get(header["machine"], f"0x{header['machine']:x}"),
        "fileSize": header["fileSize"],
        "sectionCount": len(sections),
        "hasSymbolTable": any(section["type"] in (SHT_SYMTAB, SHT_DYNSYM) for section in sections),
    }


def findSymbol(path, name):
    """在 ELF/AXF 符号表中查找符号；找不到返回 None，无符号表抛 ImageFormatError。"""
    with open(path, "rb") as handle:
        header = _readElfHeader(handle, path)
        sections = _readSectionHeaders(handle, header)

        symtabIndex = next((i for i, section in enumerate(sections) if section["type"] == SHT_SYMTAB), None)
        if symtabIndex is None:
            symtabIndex = next((i for i, section in enumerate(sections) if section["type"] == SHT_DYNSYM), None)
        if symtabIndex is None:
            raise ImageFormatError("no_symbol_table", "文件中没有符号表（可能已被 strip）", {"path": str(path)})

        symtab = sections[symtabIndex]
        if symtab["link"] >= len(sections):
            raise ImageFormatError("image_bad_section_link", "符号表字符串表链接无效", {"path": str(path)})
        strtab = _readStringTable(handle, sections[symtab["link"]])

        shstrtab = b""
        if header["shstrndx"] < len(sections):
            shstrtab = _readStringTable(handle, sections[header["shstrndx"]])
        sectionNames = [_stringAt(shstrtab, section["nameOffset"]) for section in sections]

        if header["class"] == 32:
            symFmt, symSize = header["endianChar"] + "IIIBBH", 16
        else:
            symFmt, symSize = header["endianChar"] + "IBBHQQ", 24
        entSize = symtab["entsize"] or symSize
        if entSize < symSize:
            raise ImageFormatError("image_bad_symbol_size", f"符号项大小异常: {entSize}", {"path": str(path)})

        count = symtab["size"] // entSize
        handle.seek(symtab["offset"])
        raw = handle.read(symtab["size"])
        if len(raw) != symtab["size"]:
            raise ImageFormatError("image_truncated", "符号表被截断", {"path": str(path)})

        matches = []
        for index in range(count):
            chunk = raw[index * entSize:index * entSize + symSize]
            if header["class"] == 32:
                stName, stValue, stSize, _stInfo, _stOther, stShndx = struct.unpack(symFmt, chunk)
            else:
                stName, _stInfo, _stOther, stShndx, stValue, stSize = struct.unpack(symFmt, chunk)
            if _stringAt(strtab, stName) != name:
                continue
            matches.append({
                "name": name,
                "address": stValue,
                "size": stSize,
                "sectionIndex": stShndx,
                "sectionName": sectionNames[stShndx] if stShndx < len(sectionNames) else "",
                "symbolIndex": index,
            })

    defined = [item for item in matches if item["sectionIndex"] != SHN_UNDEF]
    if not defined:
        return None
    result = dict(defined[0])
    result["duplicates"] = len(matches)
    return result


def enable_ansi():
    if os.name == "nt":
        os.system("")


def load_config(config_path):
    config_path = Path(config_path).resolve()
    if not config_path.exists():
        print(f"{RED}[RTT] 配置文件不存在: {config_path}{RESET}")
        print(f"{RED}[RTT] 请确认 tool/rtt/rtt.json 是否完整{RESET}")
        sys.exit(1)
    with open(config_path, "r", encoding="utf-8") as f:
        config = json.load(f)
    config["_config_file"] = config_path
    return config


def normalize_channels(rtt_config):
    """Return channel records in one consistent shape, retaining disabled records."""
    if "channels" in rtt_config:
        raw_channels = rtt_config["channels"]
        if not isinstance(raw_channels, list):
            raise ValueError("rtt.channels must be an array")
        channels = []
        for index, record in enumerate(raw_channels):
            if not isinstance(record, dict):
                raise ValueError(f"channel at index {index} must be an object")
            terminal = record.get("terminal", {})
            if not isinstance(terminal, dict):
                raise ValueError(f"channel at index {index} terminal must be an object")
            normalized_terminal = {"enabled": False, "command": None}
            normalized_terminal.update(terminal)
            channels.append({
                "id": record.get("id"),
                "name": record.get("name"),
                "enabled": record.get("enabled"),
                "tcp_port": record.get("tcp_port"),
                "log_file": record.get("log_file"),
                "terminal": normalized_terminal,
            })
    else:
        channel_id = rtt_config.get("channel", 0)
        port = rtt_config.get("tcp_port")
        if port is None:
            print(f"{RED}[RTT] rtt.json 缺少 rtt.tcp_port，或使用 --port 指定端口{RESET}")
            raise SystemExit(1)
        terminal = rtt_config.get("terminal", {})
        if not isinstance(terminal, dict):
            raise ValueError(f"channel {channel_id} terminal must be an object")
        normalized_terminal = {"enabled": False, "command": None}
        normalized_terminal.update(terminal)
        channels = [{
            "id": channel_id,
            "name": f"channel-{channel_id}",
            "enabled": True,
            "tcp_port": port,
            "log_file": rtt_config.get("log_file", "rtt_log.txt"),
            "terminal": normalized_terminal,
        }]
    validate_channels(channels)
    return channels


def validate_channels(channels):
    """Validate all channel records, including disabled records."""
    if not isinstance(channels, list):
        raise ValueError("channels must be a list")
    seen_ids = set()
    seen_ports = set()
    enabled_count = 0
    for index, channel in enumerate(channels):
        label = f"channel at index {index}"
        if not isinstance(channel, dict):
            raise ValueError(f"{label} must be an object")
        channel_id = channel.get("id")
        name = channel.get("name")
        enabled = channel.get("enabled")
        port = channel.get("tcp_port")
        log_file = channel.get("log_file")
        if isinstance(channel_id, bool) or not isinstance(channel_id, int) or channel_id < 0:
            raise ValueError(f"{label} has invalid id {channel_id!r}; expected a non-negative integer")
        if channel_id in seen_ids:
            raise ValueError(f"channel {channel_id} has duplicate id")
        seen_ids.add(channel_id)
        if not isinstance(name, str) or not name.strip():
            raise ValueError(f"channel {channel_id} has invalid name; expected a non-empty string")
        if not isinstance(enabled, bool):
            raise ValueError(f"channel {channel_id} enabled must be a boolean")
        if isinstance(port, bool) or not isinstance(port, int) or not 1 <= port <= 65535:
            raise ValueError(f"channel {channel_id} has invalid TCP port {port!r}; expected 1..65535")
        if port in seen_ports:
            raise ValueError(f"channel {channel_id} has duplicate TCP port {port}")
        seen_ports.add(port)
        if not isinstance(log_file, str) or not log_file.strip():
            raise ValueError(f"channel {channel_id} log_file must be a non-empty string")
        terminal = channel.get("terminal", {"enabled": False, "command": None})
        if not isinstance(terminal, dict):
            raise ValueError(f"channel {channel_id} terminal must be an object")
        terminal_enabled = terminal.get("enabled", False)
        command = terminal.get("command")
        if not isinstance(terminal_enabled, bool):
            raise ValueError(f"channel {channel_id} terminal.enabled must be a boolean")
        if command is not None and (not isinstance(command, list) or any(not isinstance(arg, str) for arg in command)):
            raise ValueError(f"channel {channel_id} terminal.command must be an array of strings")
        if terminal_enabled and not command:
            raise ValueError(f"channel {channel_id} terminal.command is required when terminal is enabled")
        if enabled:
            enabled_count += 1
    if enabled_count == 0:
        raise ValueError("channels configuration must contain at least one enabled channel")


def select_channels(channels, channel_id=None):
    validate_channels(channels)
    if channel_id is None:
        return [channel for channel in channels if channel["enabled"]]
    for channel in channels:
        if channel["id"] == channel_id:
            if not channel["enabled"]:
                raise ValueError(f"channel {channel_id} is disabled")
            return [channel]
    raise ValueError(f"unknown channel id {channel_id}")


def get_adapter_config(config, adapter_name):
    adapters = config.get("adapters", {})
    if adapter_name not in adapters:
        print(f"{RED}[RTT] 未知调试器: {adapter_name}{RESET}")
        print(f"{RED}[RTT] 可用调试器: {', '.join(adapters.keys())}{RESET}")
        sys.exit(1)
    return adapters[adapter_name]


def get_config_dir(config):
    config_file = config.get("_config_file")
    if config_file:
        return Path(config_file).resolve().parent
    return SCRIPT_DIR


def get_project_root(config):
    relative_root = config.get("paths", {}).get("project_root", "..")
    return (get_config_dir(config) / relative_root).resolve()


def resolve_project_path(config, path):
    path = Path(path)
    if path.is_absolute():
        return path.resolve()
    return (get_project_root(config) / path).resolve()


def _configuredImages(config, mode):
    """按 image > elf > axf 的顺序收集模式里配置的固件路径。"""
    modes = config.get("modes", {})
    if mode not in modes:
        print(f"{RED}[RTT] 未知构建模式: {mode}{RESET}")
        print(f"{RED}[RTT] 可用模式: {', '.join(modes.keys())}{RESET}")
        print(f"{RED}[RTT] 也可用 --image/--axf 直接指定固件文件{RESET}")
        sys.exit(1)
    record = modes[mode]
    if not isinstance(record, dict):
        print(f"{RED}[RTT] 模式 {mode} 的配置必须是对象{RESET}")
        sys.exit(1)

    configured = []
    for key in SUPPORTED_IMAGE_KEYS:
        value = record.get(key)
        if isinstance(value, str) and value.strip():
            configured.append({"key": key, "path": resolve_project_path(config, value)})
    if not configured:
        print(f"{RED}[RTT] 模式 {mode} 未配置固件路径（支持 image / elf / axf）{RESET}")
        print(f"{RED}[RTT] 例如: \"axf\": \"build/Debug/STM32H743.axf\"{RESET}")
        sys.exit(1)
    return configured


def resolve_image_selection(config, mode, override=None):
    """选择实际使用的固件文件。

    优先级：``--image/--elf/--axf`` 覆盖 > modes 中第一个存在的 image/elf/axf。
    这样同一模式可以同时登记构建产出的 ELF 和工具链导出的 AXF，谁存在用谁。
    """
    if override:
        path = resolve_project_path(config, override)
        return {
            "path": path,
            "key": "override",
            "configured": [{"key": "override", "path": path, "exists": path.exists()}],
        }

    configured = _configuredImages(config, mode)
    for item in configured:
        item["exists"] = item["path"].exists()
    for item in configured:
        if item["exists"]:
            return {"path": item["path"], "key": item["key"], "configured": configured}

    print(f"{RED}[RTT] 固件文件不存在（模式 {mode}）:{RESET}")
    for item in configured:
        print(f"{RED}[RTT]   {item['key']}: {item['path']}{RESET}")
    print(f"{RED}[RTT] 请先构建，或用 --image/--axf 指定可用的 ELF/AXF 文件{RESET}")
    sys.exit(1)


def find_image(config, mode, override=None):
    """返回优先使用的固件路径，不检查文件是否存在。"""
    if override:
        return resolve_project_path(config, override)
    return _configuredImages(config, mode)[0]["path"]


def find_elf(config, mode):
    """兼容旧接口，等价于 find_image(config, mode)。"""
    return find_image(config, mode)


def resolve_log_path(config, override):
    if override:
        return resolve_project_path(config, override)
    rtt_config = config.get("rtt", {})
    log_name = rtt_config.get("log_file", "rtt_log.txt")
    return resolve_project_path(config, log_name)


def resolve_capture_path(config, capture_name=None):
    if capture_name is None:
        capture_name = config.get("rtt", {}).get("capture", {}).get("capture_file", "rtt_match.txt")
    return resolve_project_path(config, capture_name)


def get_tcp_port(rtt_config, override):
    """RTT TCP 端口只来自 rtt.json 或命令行覆盖，代码里不保存默认值。"""
    port = override if override is not None else rtt_config.get("tcp_port")
    if port is None:
        print(f"{RED}[RTT] rtt.json 缺少 rtt.tcp_port，或使用 --port 指定端口{RESET}")
        sys.exit(1)
    return port


def read_text(path):
    try:
        return Path(path).read_text(encoding="utf-8", errors="replace")
    except FileNotFoundError:
        return ""


def tail_lines(text, count):
    lines = [line for line in text.splitlines() if line.strip()]
    return "\n".join(lines[-count:])


def _requireImage(image):
    if image.exists():
        return
    print(f"{RED}[RTT] 固件文件不存在: {image}{RESET}")
    print(f"{RED}[RTT] 请先执行构建: python tool/build/build.py build --mode <模式>{RESET}")
    print(f"{RED}[RTT] 或使用 --image/--axf 指定可用的 ELF/AXF 文件{RESET}")
    sys.exit(1)


def _describeOrExit(image):
    """校验固件是 ELF/AXF 容器，返回结构概要。"""
    _requireImage(image)
    try:
        return describeImage(image)
    except ImageFormatError as error:
        print(f"{RED}[RTT] 无法解析固件文件: {image}{RESET}")
        print(f"{RED}[RTT] {error.message}{RESET}")
        print(f"{RED}[RTT] AXF 必须是 ELF 容器；若提供的是 Intel HEX / BIN，请改用 rtt.address_mode=search{RESET}")
        sys.exit(1)


def _symbolFromTool(symbolTool, image, symbol):
    """调用外部符号工具（nm）。返回 (结果, 错误说明)。"""
    result = subprocess.run(
        [symbolTool, "--print-size", str(image)],
        capture_output=True,
        text=True,
        errors="replace",
    )
    if result.returncode != 0:
        return None, tail_lines(result.stderr, 3) or f"退出码 {result.returncode}"
    pattern = re.compile(
        r"^([0-9a-fA-F]+)\s+([0-9a-fA-F]+)\s+\S+\s+" + re.escape(symbol) + r"$",
        re.MULTILINE,
    )
    match = pattern.search(result.stdout)
    if not match:
        return None, f"{symbolTool} 输出中未找到符号 {symbol}"
    return {
        "address": "0x" + match.group(1).lower(),
        "size": "0x" + match.group(2).lower(),
        "source": "symbol-tool",
        "tool": symbolTool,
    }, None


def resolve_control_block_info(config, image):
    """定位 SEGGER RTT 控制块，返回地址、大小与定位来源。

    顺序：外部符号工具 -> 内置 ELF/AXF 符号表解析器。
    因此工具链未加入 PATH 或 `nm` 无法识别文件时，仍能读取 AXF。
    """
    rtt_config = config.get("rtt", {})
    address_mode = rtt_config.get("address_mode", "elf-symbol")

    if address_mode == "search":
        base = rtt_config.get("search_base")
        size = rtt_config.get("search_size")
        search_id = rtt_config.get("search_id", "SEGGER RTT")
        if not base or not size:
            print(f"{RED}[RTT] search 模式需要在 rtt.json 中配置 search_base / search_size{RESET}")
            sys.exit(1)
        return {"mode": "search", "address": base, "size": size, "searchId": search_id, "source": "search-config"}

    symbol = rtt_config.get("symbol", "_SEGGER_RTT")
    symbolTool = rtt_config.get("symbol_tool", "arm-none-eabi-nm")
    description = _describeOrExit(image)

    toolError = None
    if symbolTool and shutil.which(symbolTool):
        found, toolError = _symbolFromTool(symbolTool, image, symbol)
        if found:
            found.update({"mode": "elf-symbol", "searchId": None, "image": description})
            return found
    elif symbolTool:
        toolError = f"未找到符号工具 {symbolTool}"

    try:
        parsed = findSymbol(image, symbol)
    except ImageFormatError as error:
        print(f"{RED}[RTT] 读取符号表失败: {error.message}{RESET}")
        print(f"{RED}[RTT] 可改用 rtt.address_mode=search 通过内存搜索定位控制块{RESET}")
        sys.exit(1)

    if parsed:
        if toolError:
            print(f"{YELLOW}[RTT] 符号工具不可用（{toolError}），已改用内置 ELF/AXF 解析器{RESET}")
        return {
            "mode": "elf-symbol",
            "address": f"0x{parsed['address']:x}",
            "size": f"0x{parsed['size']:x}",
            "searchId": None,
            "source": "image-symbol-table",
            "symbol": parsed,
            "image": description,
        }

    print(f"{RED}[RTT] 固件中未找到符号: {symbol}{RESET}")
    if toolError:
        print(f"{RED}[RTT] 符号工具: {toolError}{RESET}")
    print(f"{RED}[RTT] 请确认固件已链接 SEGGER_RTT，或改用 address_mode=search{RESET}")
    sys.exit(1)


def resolve_control_block(config, image):
    """兼容旧接口：返回 (address, size, search_id)。"""
    info = resolve_control_block_info(config, image)
    return info["address"], info["size"], info["searchId"]


def build_openocd_prefix(config, adapter_config, address, size, search_id):
    rtt_config = config.get("rtt", {})
    startup_delay = rtt_config.get("startup_delay_ms", 500)
    polling_interval = rtt_config.get("polling_interval_ms", 10)

    args = [
        "-f", f"interface/{adapter_config['interface']}.cfg",
        "-f", f"target/{adapter_config['target']}.cfg",
        "-c", f"adapter speed {adapter_config['speed_khz']}",
    ]
    args += adapter_config.get("extra_args", [])
    args += ["-c", "init"]
    args += ["-c", "reset init"]
    args += ["-c", "resume"]
    args += ["-c", f"sleep {startup_delay}"]
    args += ["-c", "halt"]

    if search_id:
        args += ["-c", f'rtt setup {address} {size} "{search_id}"']
    else:
        args += ["-c", f"rtt setup {address} {size}"]

    args += ["-c", f"rtt polling_interval {polling_interval}"]
    return args


def build_openocd_args(config, adapter_config, address, size, search_id, channels, channel=None):
    """Build shared RTT setup followed by one server per selected channel.

    The scalar port/channel form remains supported for existing callers.
    """
    rtt_config = config.get("rtt", {})
    resume_after_start = rtt_config.get("resume_after_start", True)
    if isinstance(channels, int):
        channels = [{"tcp_port": channels, "id": channel}]

    args = build_openocd_prefix(config, adapter_config, address, size, search_id)
    args += ["-c", "rtt start"]
    for record in channels:
        args += ["-c", f"rtt server start {record['tcp_port']} {record['id']}"]
    if resume_after_start:
        args += ["-c", "resume"]
    return args


def resolve_channel_outputs(config, channels, cli_keywords=None):
    """Resolve all collector outputs and reject normalized path collisions."""
    capture_config = config.get("rtt", {}).get("capture", {})
    capture_enabled = bool(
        capture_config.get("enabled", False)
        and (list(capture_config.get("keywords", [])) + list(cli_keywords or []))
    )
    multi = "channels" in config.get("rtt", {})
    outputs = []
    owners = {}
    for channel in channels:
        log_path = resolve_project_path(config, channel["log_file"])
        if multi and channel["id"] != 0:
            capture_name = str(Path(channel["log_file"]).with_suffix("")) + ".match.txt"
            capture_path = resolve_project_path(config, capture_name)
        elif multi:
            capture_path = resolve_capture_path(config, capture_config.get("capture_file", "rtt_match.txt"))
        else:
            capture_path = resolve_capture_path(config, capture_config.get("capture_file", "rtt_match.txt"))
        record = {"channel": channel, "log": log_path, "capture": capture_path if capture_enabled else None}
        for kind in ("log", "capture"):
            path = record[kind]
            if path is None:
                continue
            normalized = os.path.normcase(str(path.resolve()))
            if normalized in owners:
                prior_channel, prior_kind = owners[normalized]
                raise ValueError(
                    f"channel {channel['id']} {kind} path {path} collides with "
                    f"channel {prior_channel['id']} {prior_kind} path {path}"
                )
            owners[normalized] = (channel, kind)
        outputs.append(record)
    return outputs


def port_in_use(host, port):
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.settimeout(0.5)
        return sock.connect_ex((host, port)) == 0


def wait_for_server(process, log_path, port, timeout_seconds):
    ready_token = f"Listening on port {port} for rtt connections"
    deadline = time.time() + timeout_seconds
    while time.time() < deadline:
        if process.poll() is not None:
            return False, f"OpenOCD 提前退出（返回码 {process.returncode}）"
        text = read_text(log_path)
        if ready_token in text:
            return True, ""
        for pattern in ERROR_PATTERNS:
            if pattern in text:
                return False, pattern
        time.sleep(0.2)
    return False, f"等待 RTT server 超时（{timeout_seconds:.1f}s）"


def terminate_process(process):
    if process is None or process.poll() is not None:
        return
    process.terminate()
    try:
        process.wait(timeout=3)
    except subprocess.TimeoutExpired:
        process.kill()
        try:
            process.wait(timeout=3)
        except subprocess.TimeoutExpired:
            pass


def print_failure_hint(log_text):
    if "libusb_open() failed" in log_text or "open failed" in log_text:
        print(f"{RED}[RTT] 原因: 调试器被占用或未连接（关闭 cortex-debug 调试会话后重试）{RESET}")
    elif "Invalid control block ID" in log_text or "No control block found" in log_text:
        print(f"{RED}[RTT] 原因: 未找到 RTT 控制块（确认固件已调用 SEGGER_RTT_Init 且已运行）{RESET}")
    elif "Address already in use" in log_text or "could not bind" in log_text:
        print(f"{RED}[RTT] 原因: TCP 端口被占用（修改 rtt.json 中的 tcp_port）{RESET}")
    elif "not halted" in log_text:
        print(f"{RED}[RTT] 原因: 目标未进入 halt 状态（检查供电与复位）{RESET}")
    else:
        print(f"{RED}[RTT] 原因: 未知错误，请查看上方 OpenOCD 日志{RESET}")


class LineBuffer:
    """将字节流按换行符拆成完整行。

    RTT 数据经 TCP 接收，一行可能被拆到多次 recv 中，因此需要按 `\n`
    缓冲。每次喂入新数据后，返回所有完整行（含末尾换行符），未以换行
    结尾的残缺行暂留在缓冲区。
    """

    def __init__(self):
        self._buffer = b""

    def feed(self, data):
        self._buffer += data
        lines = []
        while True:
            newline_index = self._buffer.find(b"\n")
            if newline_index == -1:
                break
            split_index = newline_index + 1
            lines.append(self._buffer[:split_index])
            self._buffer = self._buffer[split_index:]
        return lines

    def flush(self):
        """返回并清空残留的残缺行（不保证以换行结尾）。"""
        leftover = self._buffer
        self._buffer = b""
        return leftover


class KeywordCapture:
    """对完整日志行做大小写敏感的子串匹配，命中则捕获整行。

    关键词来自配置与命令行合并；regex 为帮助信息展示用（当前实现为
    字面子串匹配）。命中行按原始内容追加写入捕获文件，并统计条数。
    """

    def __init__(self, keywords, capture_path):
        self.keywords = list(keywords)
        self.capture_path = capture_path
        self.match_count = 0

    @property
    def enabled(self):
        return bool(self.keywords)

    def feed_line(self, line):
        if not self.enabled:
            return
        text = line.decode("utf-8", errors="replace")
        if any(keyword in text for keyword in self.keywords):
            self.match_count += 1
            with open(self.capture_path, "ab") as capture_file:
                capture_file.write(line)
                capture_file.flush()

    def summary(self):
        return (
            f"{GREEN}[RTT] 关键字捕获统计: 共 {self.match_count} 行命中 -> "
            f"{self.capture_path}{RESET}"
        )


def build_capture(config, cli_keywords, capture_path=None):
    """根据配置与命令行参数构造 KeywordCapture，未启用时返回 None。

    启用与否只看配置的 `rtt.capture.enabled` 与最终关键词是否非空，
    与 --log 是否覆盖无关。捕获文件同样相对项目根目录，故与 rtt_log.txt
    位于同一目录。
    """
    rtt_config = config.get("rtt", {})
    capture = rtt_config.get("capture", {})
    if not capture.get("enabled", False):
        return None
    keywords = list(capture.get("keywords", []))
    keywords += list(cli_keywords or [])
    if not keywords:
        return None
    if capture_path is None:
        capture_name = capture.get("capture_file", "rtt_match.txt")
        capture_path = resolve_capture_path(config, capture_name)
    capture_path = Path(capture_path)
    capture_path.parent.mkdir(parents=True, exist_ok=True)
    return KeywordCapture(keywords, capture_path)


class ConsoleWriter:
    def __init__(self, multi):
        self.multi = multi
        self.lock = __import__("threading").Lock()

    def write(self, channel, data):
        prefix = f"[{channel['name']}/{channel['id']}] ".encode() if self.multi else b""
        with self.lock:
            sys.stdout.buffer.write(prefix + data)
            sys.stdout.buffer.flush()


class Collector:
    def __init__(self, host, output, capture, console, stop_event, errors, display_only=False):
        import threading
        self.host = host
        self.output = output
        self.channel = output["channel"]
        self.capture = capture
        self.console = console
        self.stop_event = stop_event
        self.errors = errors
        self.display_only = display_only
        self.socket = None
        self.thread = threading.Thread(target=self.run, name=f"rtt-{self.channel['id']}")

    def start(self):
        self.thread.start()

    def run(self):
        channel = self.channel
        log_path = self.output["log"]
        line_buffer = LineBuffer()
        try:
            self.socket = socket.create_connection((self.host, channel["tcp_port"]), timeout=5.0)
            self.socket.settimeout(0.25)
            if self.display_only:
                while not self.stop_event.is_set():
                    try:
                        data = self.socket.recv(4096)
                    except socket.timeout:
                        continue
                    if not data:
                        break
                    if self.console is not None:
                        self.console.write(channel, data)
            else:
                log_path.parent.mkdir(parents=True, exist_ok=True)
                with open(log_path, "ab") as log_file:
                    while not self.stop_event.is_set():
                        try:
                            data = self.socket.recv(4096)
                        except socket.timeout:
                            continue
                        if not data:
                            break
                        log_file.write(data)
                        log_file.flush()
                        if self.console is not None:
                            self.console.write(channel, data)
                        if self.capture is not None:
                            for line in line_buffer.feed(data):
                                self.capture.feed_line(line)
                    # Preserve legacy capture behavior: only newline-terminated lines match.
                    line_buffer.flush()
        except Exception as error:
            if not self.stop_event.is_set():
                self.errors.append((channel, error))
                self.stop_event.set()
        finally:
            if self.socket is not None:
                self.socket.close()


class CollectorGroup:
    def __init__(self, host, outputs, captures, console=True, display_only=False):
        import threading
        self.stop_event = threading.Event()
        self.errors = []
        self.console = ConsoleWriter(len(outputs) > 1) if console else None
        self.collectors = [
            Collector(
                host,
                output,
                None if display_only else captures[index],
                self.console,
                self.stop_event,
                self.errors,
                display_only=display_only,
            )
            for index, output in enumerate(outputs)
        ]

    def start(self):
        started = []
        try:
            for collector in self.collectors:
                collector.start()
                started.append(collector)
        except Exception:
            self.stop()
            raise
        return self

    def stop(self):
        self.stop_event.set()
        for collector in self.collectors:
            if collector.thread.ident is not None:
                collector.thread.join(timeout=2)
                if collector.socket is not None:
                    try:
                        collector.socket.shutdown(socket.SHUT_RDWR)
                    except OSError:
                        pass
                    collector.socket.close()
                collector.thread.join(timeout=2)


def expand_terminal_command(template, channel, host, log_path):
    if not template:
        return []
    if not isinstance(template, list) or any(not isinstance(arg, str) for arg in template):
        raise ValueError(f"channel {channel['id']} terminal.command must be an array of strings")
    config_path = Path(channel.get("_config_file", DEFAULT_CONFIG_FILE)).resolve()
    values = {
        "rtt_script": str(Path(__file__).resolve()),
        "config": str(config_path),
        "channel": str(channel["id"]),
        "name": channel["name"],
        "host": host,
        "port": str(channel["tcp_port"]),
        "log": str(log_path),
    }
    command = [re.sub(r"\{(rtt_script|config|channel|name|host|port|log)\}", lambda match: values[match.group(1)], arg) for arg in template]
    if "attach" not in command:
        command.append("attach")
    required_options = {
        "--channel": values["channel"],
        "--port": values["port"],
        "--config": values["config"],
    }
    for option, value in required_options.items():
        if option not in command:
            command.extend([option, value])
    if "--display-only" not in command:
        command.append("--display-only")
    return command


def check_channel_ports(host, channels):
    return [channel for channel in channels if port_in_use(host, channel["tcp_port"])]


def make_captures(config, channels, outputs, cli_keywords):
    capture_config = config.get("rtt", {}).get("capture", {})
    if not capture_config.get("enabled", False):
        return [None] * len(channels)
    keywords = list(capture_config.get("keywords", [])) + list(cli_keywords or [])
    if not keywords:
        return [None] * len(channels)
    captures = []
    for output in outputs:
        path = output["capture"]
        path.parent.mkdir(parents=True, exist_ok=True)
        captures.append(KeywordCapture(keywords, path))
    return captures


def run_collectors(config, channels, outputs, cli_keywords, launch_terminals, console=True, display_only=False):
    host = config.get("rtt", {}).get("host", "127.0.0.1")
    captures = [] if display_only else make_captures(config, channels, outputs, cli_keywords)
    terminal_processes = []
    has_configured_terminals = any(c["terminal"].get("enabled") for c in channels)
    group = CollectorGroup(
        host,
        outputs,
        captures,
        console=console if display_only else console and not has_configured_terminals,
        display_only=display_only,
    )
    try:
        if not display_only:
            for channel, output in zip(channels, outputs):
                terminal = channel["terminal"]
                if launch_terminals and terminal.get("enabled"):
                    command = expand_terminal_command(terminal["command"], channel, host, output["log"])
                    terminal_processes.append(subprocess.Popen(command, cwd=str(SCRIPT_DIR)))
        group.start()
        while any(collector.thread.is_alive() for collector in group.collectors):
            for process in terminal_processes:
                if process.poll() is not None:
                    raise RuntimeError(f"terminal for channel exited with status {process.returncode}")
            if group.errors:
                channel, error = group.errors[0]
                raise RuntimeError(f"channel {channel['name']}/{channel['id']} on port {channel['tcp_port']} failed: {error}")
            time.sleep(0.1)
        return 1 if group.errors else 0
    except KeyboardInterrupt:
        print(f"\n{CYAN}[RTT] 用户中断接收{RESET}")
        return 0
    except Exception as error:
        print(f"{RED}[RTT] {error}{RESET}")
        return 1
    finally:
        group.stop()
        for process in terminal_processes:
            terminate_process(process)


def stream(host, port, log_path, capture=None):
    try:
        sock = socket.create_connection((host, port), timeout=5.0)
    except OSError as error:
        print(f"{RED}[RTT] 连接 {host}:{port} 失败: {error}{RESET}")
        return 1

    sock.settimeout(None)
    log_path.parent.mkdir(parents=True, exist_ok=True)

    print(f"{CYAN}[RTT] 已连接 {host}:{port}{RESET}")
    print(f"{CYAN}[RTT] 日志文件: {log_path}{RESET}")
    if capture is not None and capture.enabled:
        print(f"{CYAN}[RTT] 关键字捕获: 命中即写入 {capture.capture_path}{RESET}")
        print(f"{CYAN}[RTT] 捕获关键词: {', '.join(capture.keywords)}{RESET}")
    print(f"{CYAN}[RTT] 开始接收数据，按 Ctrl+C 停止{RESET}\n")

    line_buffer = LineBuffer()
    with open(log_path, "ab") as log_file:
        try:
            while True:
                data = sock.recv(4096)
                if not data:
                    print(f"\n{YELLOW}[RTT] RTT server 已关闭连接{RESET}")
                    break
                log_file.write(data)
                log_file.flush()
                sys.stdout.buffer.write(data)
                sys.stdout.buffer.flush()
                if capture is not None and capture.enabled:
                    for line in line_buffer.feed(data):
                        capture.feed_line(line)
        except KeyboardInterrupt:
            print(f"\n{CYAN}[RTT] 用户中断接收{RESET}")
        finally:
            sock.close()

    if capture is not None and capture.enabled:
        print(capture.summary())
    return 0


def prepare_selected_channels(config, channel_override, port_override, log_override):
    rtt_config = config.get("rtt", {})
    legacy = "channels" not in rtt_config
    normalized_config = dict(rtt_config)
    if legacy and port_override is not None:
        normalized_config["tcp_port"] = port_override
    channels = normalize_channels(normalized_config)
    if channel_override is not None and legacy:
        channels[0]["id"] = channel_override
    selected = select_channels(channels, channel_override)
    if (port_override is not None or log_override is not None) and len(selected) != 1:
        raise ValueError("--port and --log require exactly one selected channel")
    if port_override is not None:
        selected[0]["tcp_port"] = port_override
    if log_override is not None:
        selected[0]["log_file"] = log_override
    for channel in selected:
        channel["_config_file"] = config.get("_config_file", DEFAULT_CONFIG_FILE)
    validate_channels(selected)
    return selected


def wait_for_servers(process, log_path, channels, timeout_seconds):
    pending = {channel["tcp_port"] for channel in channels}
    deadline = time.time() + timeout_seconds
    while pending and time.time() < deadline:
        if process.poll() is not None:
            return False, f"OpenOCD exited with code {process.returncode}; pending ports {sorted(pending)}"
        text = read_text(log_path)
        if "No control block found" in text or "Invalid control block ID" in text:
            return False, "RTT 控制块未找到（固件未初始化 SEGGER RTT，或固件与所选 ELF/AXF 不匹配）"
        pending = {port for port in pending if f"Listening on port {port} for rtt connections" not in text}
        if pending:
            for pattern in ERROR_PATTERNS:
                if pattern in text:
                    return False, pattern
            time.sleep(0.2)
    return (not pending, "" if not pending else f"RTT readiness timeout on ports {sorted(pending)}")


def cmd_start(config, adapter_name, mode, port_override, channel_override, log_override, cli_keywords, image_override=None):
    try:
        channels = prepare_selected_channels(config, channel_override, port_override, log_override)
        outputs = resolve_channel_outputs(config, channels, cli_keywords)
    except (ValueError, SystemExit) as error:
        print(f"{RED}[RTT] {error}{RESET}")
        return 1
    host = config.get("rtt", {}).get("host", "127.0.0.1")
    occupied = check_channel_ports(host, channels)
    if occupied:
        for channel in occupied:
            print(f"{RED}[RTT] channel {channel['name']}/{channel['id']} port {channel['tcp_port']} is occupied{RESET}")
        return 1
    adapter_config = get_adapter_config(config, adapter_name)
    selection = resolve_image_selection(config, mode, image_override)
    source = f"--{selection['key']}" if selection["key"] == "override" else f"modes.{mode}.{selection['key']}"
    print(f"{CYAN}[RTT] 固件: {selection['path']}  [{source}]{RESET}")
    info = resolve_control_block_info(config, selection["path"])
    address, size, search_id = info["address"], info["size"], info["searchId"]
    args = build_openocd_args(config, adapter_config, address, size, search_id, channels)
    timeout = config.get("rtt", {}).get("connect_timeout_ms", 10000) / 1000.0
    openocd_log = Path(tempfile.gettempdir()) / f"rtt_openocd_{os.getpid()}.log"
    openocd_log.unlink(missing_ok=True)
    log_stream = open(openocd_log, "w", encoding="utf-8", errors="replace")
    process = None
    try:
        process = subprocess.Popen(["openocd"] + args, stdout=log_stream, stderr=subprocess.STDOUT, cwd=str(SCRIPT_DIR))
        ok, message = wait_for_servers(process, openocd_log, channels, timeout)
        if not ok:
            text = read_text(openocd_log)
            print(f"{RED}[RTT] startup failed: {message}{RESET}\n{tail_lines(text, 20)}")
            print_failure_hint(text)
            return 1
        # Announce readiness on our own stdout as well: callers (run_tool.py,
        # build.py, shell wrappers) detect "Listening on port" as the success
        # marker, but until now that string only existed inside OpenOCD's log
        # file, so a perfectly healthy capture was reported as a failure.
        for channel in channels:
            print(f"{GREEN}[RTT] Listening on port {channel['tcp_port']} "
                  f"for rtt connections (channel {channel['name']}/{channel['id']}){RESET}",
                  flush=True)
        return run_collectors(config, channels, outputs, cli_keywords, launch_terminals=True)
    finally:
        terminate_process(process)
        log_stream.close()
        openocd_log.unlink(missing_ok=True)


def cmd_channels(config, adapter_name, mode, image_override=None):
    adapter_config = get_adapter_config(config, adapter_name)

    selection = resolve_image_selection(config, mode, image_override)
    info = resolve_control_block_info(config, selection["path"])
    address, size, search_id = info["address"], info["size"], info["searchId"]
    args = build_openocd_prefix(config, adapter_config, address, size, search_id)
    args += ["-c", "rtt start"]
    args += ["-c", "rtt channellist", "-c", "shutdown"]

    print(f"{CYAN}[RTT] 查询 RTT 通道（{adapter_name} / {mode}）{RESET}")
    source = f"--{selection['key']}" if selection["key"] == "override" else f"modes.{mode}.{selection['key']}"
    print(f"{CYAN}[RTT] 固件: {selection['path']}  [{source}]{RESET}")

    try:
        result = subprocess.run(
            ["openocd"] + args,
            capture_output=True,
            text=True,
            errors="replace",
            timeout=60,
            cwd=str(SCRIPT_DIR),
        )
    except subprocess.TimeoutExpired:
        print(f"{RED}[RTT] 查询超时（60s）{RESET}")
        return 1

    output = result.stdout + result.stderr
    for line in output.splitlines():
        if any(pattern in line for pattern in BANNER_PATTERNS):
            continue
        if line.strip():
            print(line)

    if "Control block found" in output:
        print(f"\n{GREEN}[RTT] 通道查询成功{RESET}")
        return 0

    print(f"\n{RED}[RTT] 通道查询失败{RESET}")
    print_failure_hint(output)
    return 1


def cmd_attach(config, port_override, log_override, cli_keywords, channel_override=None, display_only=False):
    try:
        channels = prepare_selected_channels(config, channel_override, port_override, log_override)
        outputs = resolve_channel_outputs(config, channels, cli_keywords)
    except (ValueError, SystemExit) as error:
        print(f"{RED}[RTT] {error}{RESET}")
        return 1
    host = config.get("rtt", {}).get("host", "127.0.0.1")
    missing = [channel for channel in channels if not port_in_use(host, channel["tcp_port"])]
    if missing:
        for channel in missing:
            print(f"{RED}[RTT] channel {channel['name']}/{channel['id']} {host}:{channel['tcp_port']} has no RTT server{RESET}")
        return 1
    return run_collectors(
        config,
        channels,
        outputs,
        cli_keywords,
        launch_terminals=False,
        console=True,
        display_only=display_only,
    )


def print_help():
    print(f"{CYAN}STM32H743 RTT 脚本{RESET}")
    print("")
    print("用法:")
    print("  python tool/rtt/rtt.py start    [--mode Debug] [--adapter stlink] [--image 固件] [--port 端口] [--channel ID] [--log 路径] [-k 关键词]")
    print("  python tool/rtt/rtt.py channels [--mode Debug] [--adapter stlink] [--image 固件]")
    print("  python tool/rtt/rtt.py attach   [--channel ID] [--port 端口] [--log 路径] [-k 关键词] [--display-only]")
    print("  python tool/rtt/rtt.py help")
    print("")
    print("说明:")
    print("  start     拉起一个 OpenOCD RTT 会话，为所选通道启动服务器并分别采集日志")
    print("  channels  只查询 RTT 通道列表后退出（用于确认通道号与缓冲区大小）")
    print("  attach    连接已存在的 RTT server；默认连接全部启用通道，可用 --channel 选择一个")
    print("  --display-only  只将接收数据显示到控制台，不写日志或捕获文件（供终端客户端使用）")
    print("  --port / --log  仅能用于一个选中通道；多通道时须先指定 --channel")
    print("  --image/--elf/--axf  指定固件文件（ELF 或 AXF），覆盖 modes.<mode>；三者为同一参数")
    print("  help      显示本帮助")
    print("  -k/--keyword 追加捕获关键词（大小写敏感，可重复），与 rtt.json 中 capture.keywords 合并")
    print("")
    print("配置文件: tool/rtt/rtt.json")
    print("  adapters        调试器参数（interface / target / speed_khz）")
    print("  modes           构建模式对应的固件路径，可用键 image / elf / axf（优先级同序）")
    print("                  AXF 是 ELF 容器，与 ELF 使用同一解析路径；多个键同时配置时取第一个存在的文件")
    print("  rtt.address_mode 控制块定位方式: elf-symbol（推荐）或 search")
    print("  rtt.symbol / rtt.symbol_tool  elf-symbol 模式下的符号名与外部符号工具")
    print("                  外部工具不可用或无法识别文件时，自动改用内置 ELF/AXF 符号表解析器")
    print("  --config        JSON 配置文件路径，默认 tool/rtt/rtt.json")
    print("  paths.project_root  项目根目录（相对配置文件目录）")
    print("  rtt.channels    多通道表；存在时优先于旧 channel/tcp_port/log_file")
    print("  channel fields  id / name / enabled / tcp_port / log_file / terminal")
    print("  legacy fields   rtt.channel / tcp_port / log_file 组成单通道兼容配置")
    print("  rtt.capture.enabled  是否启用关键字捕获")
    print("  rtt.capture.keywords 捕获关键词列表（大小写敏感的子串匹配）")
    print("  rtt.capture.capture_file  配置捕获输出路径（相对项目根目录）")


def main():
    enable_ansi()

    parser = argparse.ArgumentParser(add_help=False)
    parser.add_argument("command", nargs="?", default="help")
    parser.add_argument("--config", default=str(DEFAULT_CONFIG_FILE))
    parser.add_argument("--mode", default="Debug")
    parser.add_argument("--adapter", default=None)
    parser.add_argument("--port", type=int, default=None)
    parser.add_argument("--channel", type=int, default=None)
    parser.add_argument("--display-only", action="store_true", dest="display_only")
    parser.add_argument("--log", default=None)
    parser.add_argument(
        "--image", "--elf", "--axf",
        dest="image",
        default=None,
        metavar="路径",
        help="指定固件文件（ELF 或 AXF），覆盖 rtt.json 的 modes.<mode>",
    )
    parser.add_argument("-k", "--keyword", action="append", default=None, dest="keywords")
    parser.add_argument("-h", "--help", action="store_true", dest="show_help")

    args = parser.parse_args()

    if args.show_help or args.command in ("help", "-h", "--help"):
        print_help()
        return 0

    config = load_config(args.config)
    adapter_name = args.adapter or config.get("default_adapter", "stlink")

    if args.command == "start":
        return cmd_start(config, adapter_name, args.mode, args.port, args.channel, args.log, args.keywords, args.image)
    if args.command == "channels":
        return cmd_channels(config, adapter_name, args.mode, args.image)
    if args.command == "attach":
        return cmd_attach(config, args.port, args.log, args.keywords, args.channel, args.display_only)

    print(f"{RED}[RTT] 未知命令: {args.command}{RESET}")
    print_help()
    return 1


if __name__ == "__main__":
    sys.exit(main())