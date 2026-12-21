#!/usr/bin/env python3
"""STM32H743 固件内存读取工具 —— 单文件实现。

本文件是唯一实现来源，合并了原先的五个模块：

* ``memory_image``  — ELF/DWARF、GNU ld MAP、链接脚本 MEMORY 的离线解析
* ``memory_gdb``    — GDB/MI2 会话与受限变量路径解析
* ``memory_pyocd``  — pyOCD worker（独立进程 JSON Lines RPC）
* ``memory_target`` — OpenOCD/pyOCD 会话、状态生命周期与读取编排
* ``memory``        — CLI、配置校验、profile 展开与 dispatch

兼容层：``memory_image.py`` / ``memory_target.py`` / ``memory_gdb.py`` 是
``sys.modules`` 别名入口，``memory_pyocd.py`` 是 worker 转发入口；旧 CLI
子命令、``--config`` / ``--profile`` 与 JSON 配置格式均保持不变。

第三方依赖（``pyelftools`` / ``pygdbmi``）以顶层 try/except 方式惰性可用，
使 pyOCD worker 能在未安装这些包的解释器里独立启动；worker 运行时只依赖
标准库与 pyOCD。
"""

from __future__ import annotations

import argparse
import hashlib
import io
import json
import logging
import os
import queue
import re
import shutil
import socket
import string
import subprocess
import sys
import threading
import time
import traceback
from collections import deque
from pathlib import Path
from typing import Any, Callable, Iterable, Optional

# pyOCD worker 由 backends.pyocd.pythonExecutable 选中的解释器独立启动，
# 该解释器不保证装了 ELF/GDB 解析依赖；缺失时置 None，worker 路径不会触及。
try:
    from elftools.common.exceptions import DWARFError, ELFError
    from elftools.elf.elffile import ELFFile
    from elftools.elf.sections import SymbolTableSection
except ImportError:  # pragma: no cover - worker 解释器
    DWARFError = ELFError = ELFFile = SymbolTableSection = None

try:
    from pygdbmi.gdbmiparser import parse_response
except ImportError:  # pragma: no cover - worker 解释器
    parse_response = None


def _targetRunner():
    """返回目标层调用对象（单文件实现下即本模块）。

    保留这一层仅为兼容旧用法：外部仍可像合并前那样通过
    ``sys.modules["memory_target"]`` 注入替身来隔离真实后端（单元测试依赖
    此行为）。正常运行时别名入口指向本模块本身，直接返回本模块。
    """
    own = sys.modules.get("memory") or sys.modules[__name__]
    injected = sys.modules.get("memory_target")
    if injected is not None and injected is not own:
        return injected
    return sys.modules[__name__]


# ==========================================================================
# 合并段：memory_image
# ==========================================================================






MASK32 = 0xFFFFFFFF
FLASH_START = 0x08000000
FLASH_END = 0x09000000

#: 内置 Cortex-M MMIO 区域，顺序即匹配顺序。
BUILTIN_MMIO_RANGES = (
    (0x40000000, 0x5FFFFFFF, "peripherals", "STM32 外设寄存器区"),
    (0xE0000000, 0xE00FFFFF, "cortex-m-scs", "Cortex-M System Control Space / PPB"),
)

#: MAP 中只服务调试/链接元数据、不进入镜像布局的 section。
IGNORED_MAP_SECTIONS = frozenset(
    {
        ".comment",
        ".ARM.attributes",
        ".symtab",
        ".strtab",
        ".shstrtab",
        ".group",
        ".stab",
        ".stabstr",
        ".line",
        ".note",
        ".note.GNU-stack",
        ".gnu.attributes",
        ".gnu_debuglink",
        ".gnu_debugdata",
        ".gnu_debugaltlink",
    }
)

_SECTION_IGNORED_PREFIXES = (".debug", ".zdebug")

_DWARF_QUALIFIER_TAGS = frozenset(
    {
        "DW_TAG_typedef",
        "DW_TAG_const_type",
        "DW_TAG_volatile_type",
        "DW_TAG_restrict_type",
        "DW_TAG_atomic_type",
        "DW_TAG_immutable_type",
    }
)

_AGGREGATE_TAGS = frozenset(
    {"DW_TAG_structure_type", "DW_TAG_union_type", "DW_TAG_class_type"}
)

_POINTER_TAGS = frozenset(
    {
        "DW_TAG_pointer_type",
        "DW_TAG_reference_type",
        "DW_TAG_rvalue_reference_type",
    }
)

_LINKER_MEMORY_ENTRY = re.compile(
    r"(?P<name>[A-Za-z_.$][\w.$-]*)\s*"
    r"(?:\(\s*(?P<attributes>[^)]*?)\s*\)\s*)?"
    r":\s*ORIGIN\s*=\s*(?P<origin>[^,\n]+?)\s*,\s*LENGTH\s*=\s*(?P<length>[^,\n]+)",
    re.IGNORECASE,
)

_LINKER_SCALAR = re.compile(r"^(0[xX][0-9a-fA-F]+|\d+)([KkMm])?$")

_MAP_SECTION_LINE = re.compile(
    r"^(?P<name>\.[^\s]*)\s+(?P<vma>0x[0-9a-fA-F]+)\s+(?P<size>0x[0-9a-fA-F]+)(?P<rest>.*)$"
)

_MAP_SECTION_NAME = re.compile(r"^(?P<name>\.[^\s]*)\s*$")

_MAP_ADDRESS_SIZE = re.compile(
    r"^\s+(?P<vma>0x[0-9a-fA-F]+)\s+(?P<size>0x[0-9a-fA-F]+)(?P<rest>.*)$"
)

_MAP_INPUT = re.compile(
    r"^\s+(?P<name>\.[^\s]+)\s+(?P<vma>0x[0-9a-fA-F]+)\s+"
    r"(?P<size>0x[0-9a-fA-F]+)(?P<rest>.*)$"
)

_MAP_FILL = re.compile(
    r"^\s+\*fill\*\s+(?P<vma>0x[0-9a-fA-F]+)\s+(?P<size>0x[0-9a-fA-F]+)"
)

_MAP_LOAD_ADDRESS = re.compile(r"^\s*load address\s+(?P<lma>0x[0-9a-fA-F]+)")

_MAP_ALIGN = re.compile(r"\balign\s+(?P<alignment>0x[0-9a-fA-F]+)")

_IDENTIFIER = re.compile(r"[A-Za-z_$][\w$]*")


# ---------------------------------------------------------------------------
# 错误
# ---------------------------------------------------------------------------


class ImageError(Exception):
    """固件镜像层错误。

    ``code`` 是稳定的机器可读标识，``message`` 是人类可读说明，
    ``details`` 携带文件、行号、section 等上下文。
    """

    def __init__(self, code: str, message: str, details: dict | None = None) -> None:
        super().__init__(message)
        self.code = str(code)
        self.message = str(message)
        self.details = dict(details or {})

    def toDict(self) -> dict:
        """返回可直接写入 JSON 错误数组的字典。"""
        return {"code": self.code, "message": self.message, "details": dict(self.details)}

    def __str__(self) -> str:
        return self.message


class _PathFailure(Exception):
    """内部使用：变量路径静态求值失败。"""

    def __init__(self, status: str, code: str, message: str, segment: int | None = None) -> None:
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message
        self.segment = segment


# ---------------------------------------------------------------------------
# 纯解析函数
# ---------------------------------------------------------------------------


def parseAddress(value: object) -> int:
    """把地址规范化为 32 位非负整数。

    接受 ``int``（0..0xFFFFFFFF）和 ``0x`` 前缀的十六进制字符串。
    负数、越界、布尔值、十进制字符串和其他类型一律抛
    :class:`ImageError`，``code="invalid_address"``。
    """

    if isinstance(value, bool):
        raise ImageError("invalid_address", "地址不能是布尔值", {"value": repr(value)})
    if isinstance(value, int):
        if 0 <= value <= MASK32:
            return value
        raise ImageError(
            "invalid_address",
            "地址超出 32 位范围",
            {"value": value, "max": MASK32},
        )
    if isinstance(value, str):
        text = value.strip()
        if re.fullmatch(r"0[xX][0-9a-fA-F]+", text):
            parsed = int(text, 16)
            if parsed <= MASK32:
                return parsed
            raise ImageError(
                "invalid_address",
                "地址超出 32 位范围",
                {"value": value, "max": MASK32},
            )
        raise ImageError(
            "invalid_address",
            "地址字符串必须是 0x 前缀的十六进制",
            {"value": value},
        )
    raise ImageError(
        "invalid_address",
        "地址必须是整数或 0x 十六进制字符串",
        {"value": repr(value)},
    )


def parseLinkerMemory(text: object, fileName: str = "<linker>") -> list[dict]:
    """解析链接脚本 ``MEMORY`` 块。

    支持 ``NAME (attr) : ORIGIN = 0x..., LENGTH = 128K`` 形式，值可为
    十六进制、十进制以及 ``K``/``M`` 后缀。返回
    ``[{"name","origin","length","attributes","line"}]``，行号从 1 开始。

    遇到 ``INCLUDE`` 或无法静态求值的表达式时抛
    :class:`ImageError`，``code="linker_unsupported"``，``details`` 含
    ``file``、``line``，复杂表达式另含 ``expression``。
    """

    source = str(text)
    cleaned = _stripLinkerComments(source)

    for lineNumber, line in enumerate(cleaned.splitlines(), start=1):
        match = re.search(r"\bINCLUDE\b", line, re.IGNORECASE)
        if match:
            raise ImageError(
                "linker_unsupported",
                "链接脚本 INCLUDE 不在支持范围内",
                {
                    "file": fileName,
                    "line": lineNumber,
                    "statement": line.strip(),
                },
            )

    keyword = re.search(r"\bMEMORY\b", cleaned, re.IGNORECASE)
    if keyword is None:
        return []

    braceIndex = cleaned.find("{", keyword.end())
    if braceIndex < 0:
        lineNumber = cleaned.count("\n", 0, keyword.start()) + 1
        raise ImageError(
            "linker_unsupported",
            "MEMORY 缺少块起始 '{'",
            {"file": fileName, "line": lineNumber},
        )

    depth = 0
    blockEnd = -1
    for index in range(braceIndex, len(cleaned)):
        char = cleaned[index]
        if char == "{":
            depth += 1
        elif char == "}":
            depth -= 1
            if depth == 0:
                blockEnd = index
                break
    if blockEnd < 0:
        lineNumber = cleaned.count("\n", 0, braceIndex) + 1
        raise ImageError(
            "linker_unsupported",
            "MEMORY 块缺少结束 '}'",
            {"file": fileName, "line": lineNumber},
        )

    block = cleaned[braceIndex + 1 : blockEnd]
    blockStartLine = cleaned.count("\n", 0, braceIndex + 1)

    entries: list[dict] = []
    mask = [False] * len(block)
    for match in _LINKER_MEMORY_ENTRY.finditer(block):
        lineNumber = blockStartLine + block.count("\n", 0, match.start()) + 1
        origin = _evaluateLinkerScalar(match.group("origin"), fileName, lineNumber)
        length = _evaluateLinkerScalar(match.group("length"), fileName, lineNumber)
        entries.append(
            {
                "name": match.group("name"),
                "origin": origin,
                "length": length,
                "attributes": (match.group("attributes") or "").strip(),
                "line": lineNumber,
            }
        )
        for index in range(match.start(), match.end()):
            mask[index] = True

    leftover = "".join(
        char
        for index, char in enumerate(block)
        if not mask[index] and not char.isspace() and char not in ",;"
    )
    if leftover:
        firstIndex = next(
            index
            for index, char in enumerate(block)
            if not mask[index] and not char.isspace() and char not in ",;"
        )
        lineNumber = blockStartLine + block.count("\n", 0, firstIndex) + 1
        raise ImageError(
            "linker_unsupported",
            "MEMORY 中存在无法静态求值的表达式",
            {
                "file": fileName,
                "line": lineNumber,
                "expression": _lineAt(block, firstIndex).strip(),
            },
        )

    return entries


def parseMapMemoryConfiguration(text: object) -> list[dict]:
    """解析 GNU ld MAP 的 ``Memory Configuration`` 表，跳过 ``*default*``。

    返回 ``[{"name","origin","length","attributes"}]``；找不到该表时返回空列表。
    """

    lines = str(text).splitlines()
    start = None
    for index, line in enumerate(lines):
        if line.strip() == "Memory Configuration":
            start = index + 1
            break
    if start is None:
        return []

    entries: list[dict] = []
    seenHeader = False
    for line in lines[start:]:
        stripped = line.strip()
        if not stripped:
            if seenHeader and entries:
                break
            continue
        if stripped.startswith("Linker script and memory map"):
            break
        if stripped.lower().startswith("name") and "origin" in stripped.lower():
            seenHeader = True
            continue
        parts = stripped.split()
        if len(parts) < 3:
            continue
        name, originText, lengthText = parts[0], parts[1], parts[2]
        if name in ("LOAD", "START", "END", "*default*"):
            continue
        if re.fullmatch(r"[A-Za-z_.$][\w.$-]*", name) is None:
            continue
        if not originText.lower().startswith("0x") or not lengthText.lower().startswith("0x"):
            continue
        attributes = parts[3] if len(parts) > 3 else ""
        entries.append(
            {
                "name": name,
                "origin": int(originText, 16),
                "length": int(lengthText, 16),
                "attributes": attributes,
            }
        )
    return entries


def parseMapOutputSections(text: object) -> list[dict]:
    """解析 ``Linker script and memory map`` 之后的输出 section。

    处理输出 section 行（VMA/size/可选 align/LMA）、长名称折行、input object、
    archive member、``*fill*``、零长度和 load address；排除
    ``Discarded input sections``、debug-only 与链接元数据 section。

    返回 ``[{"name","vma","size","lma","alignment","fillBytes","inputs","line"}]``，
    ``vma``/``size``/``lma`` 为整数，``lma`` 在该行未给出时为 ``None``。
    """

    lines = str(text).splitlines()
    start = None
    for index, line in enumerate(lines):
        if line.strip() == "Linker script and memory map":
            start = index + 1
            break
    if start is None:
        return []

    sections: list[dict] = []
    current: dict | None = None
    pendingSectionName: str | None = None
    pendingInputName: str | None = None
    skipBlock = False

    for lineNumber, raw in enumerate(lines[start:], start=start + 1):
        stripped = raw.strip()

        if skipBlock:
            if not stripped:
                skipBlock = False
            continue

        if stripped == "Discarded input sections":
            skipBlock = True
            current = None
            pendingSectionName = None
            pendingInputName = None
            continue

        if not stripped:
            continue

        if stripped.startswith("Cross Reference Table"):
            break
        if stripped in ("START GROUP", "END GROUP") or stripped.startswith("LOAD "):
            continue

        isIndented = raw[:1].isspace()

        # 折行输出 section 名称之后等待地址/大小行
        if pendingSectionName is not None:
            if isIndented:
                match = _MAP_ADDRESS_SIZE.match(raw)
                if match is not None:
                    current = _newMapSection(
                        pendingSectionName,
                        int(match.group("vma"), 16),
                        int(match.group("size"), 16),
                        match.group("rest"),
                        lineNumber,
                    )
                    pendingSectionName = None
                    if _isIgnoredMapSection(current["name"]):
                        current = None
                    else:
                        sections.append(current)
                    continue
                pendingSectionName = None
            else:
                pendingSectionName = None

        if not isIndented:
            if _isIgnoredMapSection(_leadingName(stripped)):
                current = None
                pendingInputName = None
                continue
            match = _MAP_SECTION_LINE.match(raw)
            if match is not None:
                current = _newMapSection(
                    match.group("name"),
                    int(match.group("vma"), 16),
                    int(match.group("size"), 16),
                    match.group("rest"),
                    lineNumber,
                )
                sections.append(current)
                pendingInputName = None
                continue
            match = _MAP_SECTION_NAME.match(raw)
            if match is not None:
                pendingSectionName = match.group("name")
                pendingInputName = None
                current = None
                continue
            current = None
            pendingInputName = None
            continue

        # 缩进行：load address、fill、input section、符号
        if current is None:
            pendingInputName = None
            continue

        match = _MAP_LOAD_ADDRESS.match(raw)
        if match is not None:
            current["lma"] = int(match.group("lma"), 16)
            continue

        match = _MAP_FILL.match(raw)
        if match is not None:
            current["fillBytes"] += int(match.group("size"), 16)
            continue

        if pendingInputName is not None:
            match = _MAP_ADDRESS_SIZE.match(raw)
            if match is not None:
                _appendMapInput(
                    current,
                    pendingInputName,
                    int(match.group("vma"), 16),
                    int(match.group("size"), 16),
                    match.group("rest"),
                )
                pendingInputName = None
                continue
            pendingInputName = None

        if re.fullmatch(r"\.[^\s]+", stripped):
            pendingInputName = stripped
            continue

        match = _MAP_INPUT.match(raw)
        if match is not None:
            _appendMapInput(
                current,
                match.group("name"),
                int(match.group("vma"), 16),
                int(match.group("size"), 16),
                match.group("rest"),
            )

    return sections


# ---------------------------------------------------------------------------
# 解析辅助
# ---------------------------------------------------------------------------


def _stripLinkerComments(text: str) -> str:
    """把 ``/* */`` 与 ``//`` 注释替换为空格，保留换行以便行号稳定。"""

    result: list[str] = []
    index = 0
    length = len(text)
    inBlock = False
    while index < length:
        char = text[index]
        if inBlock:
            if text.startswith("*/", index):
                result.append("  ")
                index += 2
                inBlock = False
            else:
                result.append("\n" if char == "\n" else " ")
                index += 1
            continue
        if text.startswith("/*", index):
            result.append("  ")
            index += 2
            inBlock = True
            continue
        if text.startswith("//", index):
            while index < length and text[index] != "\n":
                result.append(" ")
                index += 1
            continue
        result.append(char)
        index += 1
    return "".join(result)


def _lineAt(text: str, index: int) -> str:
    begin = text.rfind("\n", 0, index) + 1
    end = text.find("\n", index)
    if end < 0:
        end = len(text)
    return text[begin:end]


def _evaluateLinkerScalar(expression: str, fileName: str, line: int) -> int:
    text = expression.strip()
    match = _LINKER_SCALAR.fullmatch(text)
    if match is None:
        raise ImageError(
            "linker_unsupported",
            "链接脚本 MEMORY 值不是可静态求值的常量",
            {"file": fileName, "line": line, "expression": text},
        )
    base = match.group(1)
    suffix = (match.group(2) or "").upper()
    value = int(base, 16) if base.lower().startswith("0x") else int(base, 10)
    if suffix == "K":
        value *= 1024
    elif suffix == "M":
        value *= 1024 * 1024
    if value > MASK32:
        raise ImageError(
            "linker_unsupported",
            "链接脚本 MEMORY 值超出 32 位范围",
            {"file": fileName, "line": line, "expression": text},
        )
    return value


def _leadingName(stripped: str) -> str:
    return stripped.split()[0] if stripped.split() else ""


def _isIgnoredMapSection(name: str) -> bool:
    if name in IGNORED_MAP_SECTIONS:
        return True
    return any(name.startswith(prefix) for prefix in _SECTION_IGNORED_PREFIXES)


def _newMapSection(name: str, vma: int, size: int, rest: str, line: int | None) -> dict:
    section = {
        "name": name,
        "vma": vma,
        "size": size,
        "lma": None,
        "alignment": None,
        "fillBytes": 0,
        "inputs": [],
        "line": line,
    }
    load = re.search(r"load address\s+(0x[0-9a-fA-F]+)", rest)
    if load is not None:
        section["lma"] = int(load.group(1), 16)
    align = _MAP_ALIGN.search(rest)
    if align is not None:
        section["alignment"] = int(align.group("alignment"), 16)
    return section


def _appendMapInput(section: dict, name: str, vma: int, size: int, rest: str) -> None:
    objectText = rest.strip()
    member = None
    archive = re.search(r"\((?P<member>[^()]+)\)\s*$", objectText)
    if archive is not None:
        member = archive.group("member")
    section["inputs"].append(
        {
            "section": name,
            "vma": vma,
            "size": size,
            "object": objectText,
            "archiveMember": member,
        }
    )


# ---------------------------------------------------------------------------
# 镜像索引
# ---------------------------------------------------------------------------


class ImageIndex:
    """固件镜像索引。

    :param elfPath: ELF 文件路径，必需。
    :param mapPath: GNU ld MAP 路径；缺失或解析失败时按 ``allowPartialImage`` 处理。
    :param linkerScriptPath: 链接脚本路径；缺失或解析失败同上。
    :param allowPartialImage: ``False`` 时缺失 MAP/链接脚本或解析失败抛
        ``image_incomplete``；``True`` 时降级为仅 ELF 能力并记录 issue。
    :param extraRegions: ``[{"name","start","size","kind"}]``，``kind`` 为
        ``ram``/``flash``/``mmio``，用于补充外部存储或额外 MMIO 区域。

    ELF 与 MAP 已确认的 VMA/size 冲突总是抛 ``image_mismatch``。
    """

    def __init__(
        self,
        elfPath: str | os.PathLike[str],
        mapPath: str | os.PathLike[str] | None = None,
        linkerScriptPath: str | os.PathLike[str] | None = None,
        allowPartialImage: bool = False,
        extraRegions: list[dict] | None = None,
    ) -> None:
        self._issues: list[dict] = []
        self._allowPartialImage = bool(allowPartialImage)
        self._elfPath = _absolutePath(elfPath)
        self._mapPath = _optionalAbsolutePath(mapPath)
        self._linkerPath = _optionalAbsolutePath(linkerScriptPath)

        self._customRegions = self._validateExtraRegions(extraRegions)
        self._elfBytes = self._readElfBytes()
        try:
            self._elf = ELFFile(io.BytesIO(self._elfBytes))
        except (ELFError, ValueError, KeyError, IndexError) as error:
            raise ImageError(
                "image_unreadable",
                "ELF 解析失败",
                {"path": self._elfPath, "reason": str(error)},
            ) from error
        self._segments = self._loadSegments()
        self._sectionNameTable = self._loadSectionNames()
        self._elfSections = self._buildSections()
        self._symbols = self._loadSymbols()

        self._mapSections: list[dict] = []
        self._mapRegions: list[dict] = []
        self._mapError: ImageError | None = None
        self._linkerRegions: list[dict] = []
        self._linkerError: ImageError | None = None
        self._loadMap()
        self._loadLinker()

        self._requireCompleteImage()
        self._regions = self._buildRegions()
        self._annotateSections()
        self._crossCheck()

        self._dwarfReady = False
        self._dwarfAvailable = False
        self._dwarfInfo = None
        self._dwarfByName: dict[str, list[dict]] = {}
        self._dwarfCus: dict[int, object] = {}
        self._dwarfSpans: list[tuple[int, int, object]] = []
        self._linePrograms: dict[int, object | None] = {}

        self._heapStack = self._buildHeapStack()
        self._totals = self._buildTotals()
        self._identity = self._buildIdentity()

    # -- 公开查询 ---------------------------------------------------------

    def identity(self) -> dict:
        """返回 ELF/MAP/链接脚本的路径、大小、mtime 与 SHA-256。"""

        return {
            "elf": dict(self._identity["elf"]) if self._identity["elf"] else None,
            "map": dict(self._identity["map"]) if self._identity["map"] else None,
            "linkerScript": (
                dict(self._identity["linkerScript"]) if self._identity["linkerScript"] else None
            ),
        }

    def hasDwarf(self) -> bool:
        """ELF 是否携带可解析的 DWARF 调试信息。"""

        self._ensureDwarf()
        return self._dwarfAvailable

    def imageSummary(self) -> dict:
        """返回镜像架构、入口、allocatable section、PT_LOAD 与字节统计。"""

        sections = [
            self._formatSection(record)
            for record in self._elfSections
            if record["alloc"] and (record["size"] > 0 or record["vma"] != 0)
        ]
        header = self._elf.header
        return {
            "architecture": {
                "machine": header["e_machine"],
                "elfClass": self._elf.elfclass,
                "endianness": "little" if self._elf.little_endian else "big",
                "type": header["e_type"],
                "osabi": header["e_ident"]["EI_OSABI"],
                "flags": f"0x{header['e_flags']:x}",
            },
            "entryPoint": _hex(header["e_entry"]),
            "entryPointThumb": bool(header["e_entry"] & 1),
            "sections": sections,
            "segments": [self._formatSegment(segment) for segment in self._segments],
            "totals": dict(self._totals),
            "layoutIssues": self.layoutIssues(),
            "imageIdentity": "unverified",
            "elf": dict(self._identity["elf"]) if self._identity["elf"] else None,
            "map": dict(self._identity["map"]) if self._identity["map"] else None,
            "linkerScript": (
                dict(self._identity["linkerScript"]) if self._identity["linkerScript"] else None
            ),
        }

    def regionSummary(self) -> dict:
        """返回 linker/MAP 已求值区域、自定义区域和堆栈保留边界。"""

        regions = [
            {
                "name": region["name"],
                "origin": region["origin"],
                "length": region["length"],
                "end": region["origin"] + region["length"],
                "attributes": region["attributes"],
                "source": region["source"],
                "kind": region["kind"],
            }
            for region in sorted(self._regions, key=lambda item: (item["origin"], item["name"]))
        ]
        custom = [
            {
                "name": region["name"],
                "origin": region["origin"],
                "length": region["length"],
                "end": region["origin"] + region["length"],
                "attributes": "",
                "source": "custom",
                "kind": region["kind"],
            }
            for region in self._customRegions
        ]
        return {
            "regions": regions,
            "customRegions": custom,
            "heapStack": dict(self._heapStack),
        }

    def symbolCandidates(self, pattern: str) -> dict:
        """按正则表达式返回符号候选。

        每个符号保留符号表索引、binding/type/section；DWARF 可用且名字唯一时
        附加 ``cu``、``source``、``dieOffset``。Thumb 函数地址最低位被清除并
        以 ``thumb=True`` 标注。
        """

        if not isinstance(pattern, str):
            raise ImageError("invalid_pattern", "符号匹配模式必须是字符串", {"pattern": repr(pattern)})
        try:
            regex = re.compile(pattern)
        except re.error as error:
            raise ImageError(
                "invalid_pattern",
                "符号匹配正则无效",
                {"pattern": pattern, "reason": str(error)},
            ) from error

        self._ensureDwarf()
        symbols = []
        for record in self._symbols:
            if not regex.search(record["name"]):
                continue
            symbols.append(self._formatSymbolCandidate(record))
        symbols.sort(key=lambda item: (int(item["address"], 16), item["name"], item["symbolIndex"]))
        return {
            "pattern": pattern,
            "symbols": symbols,
            "count": len(symbols),
            "dwarfAvailable": self._dwarfAvailable,
        }

    def resolve(self, name: str, source: str | None = None, frame: object | None = None, readPointer=None) -> dict:
        """离线解析变量/函数地址与结构体、数组路径。

        支持 ``scht16t.counter``、``comRxDiag[0]``、``p->field`` 形式。指针解引用
        和栈帧局部变量需要目标运行时数据，返回 ``target-dependent``；同名 static
        返回候选并置 ``ambiguous_symbol``。
        """

        result = {
            "name": name,
            "candidates": [],
            "status": "not_found",
            "dwarfAvailable": self.hasDwarf(),
            "errors": [],
        }
        if not isinstance(name, str) or not name.strip():
            raise ImageError("invalid_name", "resolve 名称不能为空", {"name": repr(name)})

        parsed = _parseVariablePath(name)
        if parsed is None:
            result["status"] = "unsupported"
            result["errors"].append(
                {
                    "code": "unsupported_path",
                    "message": "只支持标识符、.成员、->成员和非负整数下标",
                    "details": {"name": name},
                }
            )
            return result
        baseName, segments = parsed

        symbols = [record for record in self._symbols if record["name"] == baseName]
        if not symbols:
            return self._resolveViaDwarf(result, baseName, segments, source, frame, readPointer)

        if source is not None and self.hasDwarf():
            filtered = [record for record in symbols if self._symbolMatchesSource(record, source)]
            if not filtered:
                result["status"] = "not_found"
                result["errors"].append(
                    {
                        "code": "source_not_found",
                        "message": "指定 source 中没有该符号",
                        "details": {"name": baseName, "source": source},
                    }
                )
                return result
            symbols = filtered

        if len(symbols) > 1:
            result["status"] = "ambiguous_symbol"
            for record in symbols:
                candidate = self._baseCandidate(record)
                candidate["reason"] = "duplicate_symbol_name"
                result["candidates"].append(candidate)
            result["errors"].append(
                {
                    "code": "duplicate_symbol_name",
                    "message": "同名符号存在多个候选，请用 source 选择编译单元",
                    "details": {"name": baseName},
                }
            )
            return result

        record = symbols[0]
        candidate = self._baseCandidate(record)
        try:
            candidate = self._applyPath(record, candidate, segments, readPointer)
        except _PathFailure as failure:
            candidate["reason"] = failure.message
            if failure.status == "target-dependent":
                candidate["location"] = "runtime"
            result["candidates"].append(candidate)
            result["status"] = failure.status
            if failure.status not in ("target-dependent",):
                result["errors"].append(
                    {
                        "code": failure.code,
                        "message": failure.message,
                        "details": {"name": name, "segment": failure.segment},
                    }
                )
            return result

        result["candidates"].append(candidate)
        result["status"] = "resolved"
        return result

    def classify(self, address: int, size: int = 1) -> dict:
        """把地址范围分类为 ``ram``/``flash``/``mmio``/``unknown``。

        优先级：自定义区域、内置 MMIO、linker/MAP 区域。落在完整 linker
        MEMORY 内但未分配的地址仍归为 ram/flash；区域之间的空洞为 unknown。
        """

        start = parseAddress(address)
        if isinstance(size, bool) or not isinstance(size, int) or size <= 0:
            raise ImageError("invalid_size", "size 必须是正整数", {"size": repr(size)})
        end = start + size
        if end > MASK32 + 1:
            return {
                "address": _hex(start),
                "size": size,
                "kind": "unknown",
                "region": None,
                "source": None,
                "builtin": False,
                "note": "地址范围越过 32 位地址空间",
            }

        for region in self._customRegions:
            regionEnd = region["origin"] + region["length"]
            if region["origin"] <= start < regionEnd:
                note = "自定义区域"
                if end > regionEnd:
                    note += "；范围超出该区域末端"
                return self._classifyResult(
                    start, size, region["kind"], region["name"], "custom", False, note
                )

        for low, high, regionName, note in BUILTIN_MMIO_RANGES:
            if low <= start <= high:
                extra = note
                if end > high + 1:
                    extra += "；范围超出内置 MMIO 区域"
                return self._classifyResult(start, size, "mmio", regionName, "builtin", True, extra)

        for region in self._regions:
            regionEnd = region["origin"] + region["length"]
            if region["origin"] <= start < regionEnd:
                note = "由区域表推导"
                if end > regionEnd:
                    note += "；范围超出该区域末端"
                return self._classifyResult(
                    start, size, region["kind"], region["name"], region["source"], False, note
                )

        return {
            "address": _hex(start),
            "size": size,
            "kind": "unknown",
            "region": None,
            "source": None,
            "builtin": False,
            "note": "地址不在任何已确认 RAM/Flash/MMIO 区域",
        }

    def layoutIssues(self) -> list:
        """返回加载阶段收集的布局一致性问题。"""

        return [dict(issue, details=dict(issue.get("details", {}))) for issue in self._issues]

    def elfSections(self) -> list:
        """返回所有 ELF section 的数值化布局信息。

        与 :meth:`imageSummary` 不同，这里的 ``vma``/``lma`` 等字段保持 int，
        便于调用方做区间计算；``imageSummary`` 输出 JSON 就绪的十六进制字符串。
        """

        return [
            {
                "index": record["index"],
                "name": record["name"],
                "type": record["type"],
                "vma": record["vma"],
                "size": record["size"],
                "lma": record["lma"],
                "lmaSource": record["lmaSource"],
                "fileOffset": record["fileOffset"],
                "alignment": record["alignment"],
                "flags": record["flags"],
                "flagsValue": record["flagsValue"],
                "alloc": record["alloc"],
                "noBits": record["noBits"],
                "zeroLength": record["zeroLength"],
                "initializedBytes": record["initializedBytes"],
                "segmentIndex": record["segmentIndex"],
                "region": record["region"],
                "kind": record["kind"],
                "mapVma": record["mapVma"],
                "mapSize": record["mapSize"],
                "mapLoadAddress": record["mapLma"],
            }
            for record in self._elfSections
        ]

    # -- 加载 -------------------------------------------------------------

    def _readElfBytes(self) -> bytes:
        try:
            return Path(self._elfPath).read_bytes()
        except OSError as error:
            raise ImageError(
                "image_unreadable",
                "无法读取 ELF 文件",
                {"path": self._elfPath, "reason": str(error)},
            ) from error

    def _loadSegments(self) -> list[dict]:
        segments = []
        for index, segment in enumerate(self._elf.iter_segments()):
            header = segment.header
            if header["p_type"] != "PT_LOAD":
                continue
            segments.append(
                {
                    "index": index,
                    "vaddr": header["p_vaddr"],
                    "paddr": header["p_paddr"],
                    "offset": header["p_offset"],
                    "filesz": header["p_filesz"],
                    "memsz": header["p_memsz"],
                    "align": header["p_align"],
                    "flagsValue": header["p_flags"],
                    "flags": _formatSegmentFlags(header["p_flags"]),
                }
            )
        return segments

    def _loadSectionNames(self) -> list[str]:
        names = []
        for section in self._elf.iter_sections():
            names.append(section.name)
        return names

    def _buildSections(self) -> list[dict]:
        records = []
        for index, section in enumerate(self._elf.iter_sections()):
            if index == 0:
                continue
            header = section.header
            shType = header["sh_type"]
            flags = header["sh_flags"]
            size = header["sh_size"]
            record = {
                "index": index,
                "name": section.name,
                "type": shType.replace("SHT_", ""),
                "typeRaw": shType,
                "vma": header["sh_addr"],
                "size": size,
                "fileOffset": header["sh_offset"],
                "alignment": header["sh_addralign"],
                "flagsValue": flags,
                "flags": _formatSectionFlags(flags),
                "alloc": bool(flags & 0x2),
                "write": bool(flags & 0x1),
                "exec": bool(flags & 0x4),
                "tls": bool(flags & 0x400),
                "noBits": shType == "SHT_NOBITS",
                "zeroLength": size == 0,
                "lma": None,
                "lmaSource": "unknown",
                "initializedBytes": 0,
                "segmentIndex": None,
                "region": None,
                "kind": "unknown",
                "mapVma": None,
                "mapSize": None,
                "mapLma": None,
                "mapLine": None,
            }
            if record["alloc"]:
                self._deriveLma(record)
            records.append(record)
        return records

    def _deriveLma(self, record: dict) -> None:
        if record["noBits"]:
            record["lmaSource"] = "no_file_bytes"
            return
        candidates = [
            segment
            for segment in self._segments
            if segment["vaddr"] <= record["vma"] < segment["vaddr"] + segment["memsz"]
        ]
        if not candidates and record["size"] == 0:
            candidates = [
                segment
                for segment in self._segments
                if record["vma"] == segment["vaddr"] + segment["memsz"]
            ]
        if not candidates:
            record["lmaSource"] = "no_segment"
            if record["size"] > 0:
                self._issue(
                    "lma_unknown",
                    "无法从 PT_LOAD 推导 section 的 LMA",
                    {"section": record["name"], "vma": _hex(record["vma"])},
                )
            return
        match = min(candidates, key=lambda segment: (segment["memsz"], segment["index"]))
        record["segmentIndex"] = match["index"]
        if match["filesz"] == 0:
            record["lmaSource"] = "no_file_bytes"
            return
        delta = record["vma"] - match["vaddr"]
        fileOffset = match["offset"] + delta
        if record["size"] > 0 and (
            record["fileOffset"] != fileOffset
            or record["fileOffset"] + record["size"] > match["offset"] + match["filesz"]
        ):
            record["lmaSource"] = "file_mapping_mismatch"
            self._issue(
                "lma_file_mapping_mismatch",
                "section 文件偏移与 PT_LOAD 文件范围不一致，LMA 标为 unknown",
                {
                    "section": record["name"],
                    "fileOffset": record["fileOffset"],
                    "segmentFileOffset": fileOffset,
                },
            )
            return
        record["lma"] = match["paddr"] + delta
        record["lmaSource"] = "segment"
        record["initializedBytes"] = record["size"]

    def _loadSymbols(self) -> list[dict]:
        symbols: list[dict] = []
        seen: set[tuple] = set()
        for tableName in (".symtab", ".dynsym"):
            table = self._elf.get_section_by_name(tableName)
            if table is None or not isinstance(table, SymbolTableSection):
                continue
            for index, symbol in enumerate(table.iter_symbols()):
                name = symbol.name
                if not name:
                    continue
                shndx = symbol["st_shndx"]
                if isinstance(shndx, str) and shndx == "SHN_UNDEF":
                    continue
                if isinstance(shndx, int) and shndx == 0:
                    continue
                if not isinstance(shndx, (int, str)):
                    continue
                info = symbol["st_info"]
                record = {
                    "name": name,
                    "value": symbol["st_value"],
                    "size": symbol["st_size"],
                    "binding": info["bind"],
                    "type": info["type"],
                    "shndx": shndx,
                    "section": self._sectionNameOf(shndx),
                    "symbolIndex": index,
                    "table": tableName,
                }
                key = (
                    record["name"],
                    record["value"],
                    record["size"],
                    record["binding"],
                    record["type"],
                    record["section"],
                )
                if key in seen:
                    continue
                seen.add(key)
                symbols.append(record)
        symbols.sort(key=lambda item: (item["value"], item["name"], item["table"], item["symbolIndex"]))
        return symbols

    def _sectionNameOf(self, shndx: int | str) -> str:
        if isinstance(shndx, str):
            return shndx.replace("SHN_", "")
        if 0 <= shndx < len(self._sectionNameTable):
            return self._sectionNameTable[shndx]
        return f"<section:{shndx}>"

    def _loadMap(self) -> None:
        if self._mapPath is None or not os.path.isfile(self._mapPath):
            return
        try:
            text = _readText(self._mapPath)
            self._mapSections = parseMapOutputSections(text)
            self._mapRegions = [
                {
                    "name": entry["name"],
                    "origin": entry["origin"],
                    "length": entry["length"],
                    "attributes": entry["attributes"],
                    "source": "map",
                    "kind": _inferRegionKind(
                        entry["name"], entry["origin"], entry["attributes"]
                    ),
                }
                for entry in parseMapMemoryConfiguration(text)
            ]
        except ImageError as error:
            self._mapError = error
        except Exception as error:  # pragma: no cover - 防御性兜底
            self._mapError = ImageError(
                "image_incomplete",
                "MAP 解析失败",
                {"path": self._mapPath, "reason": str(error)},
            )
        if self._mapError is None and not self._mapSections and not self._mapRegions:
            self._mapError = ImageError(
                "image_incomplete",
                "MAP 中没有可识别的 Memory Configuration 或输出 section",
                {"path": self._mapPath},
            )

    def _loadLinker(self) -> None:
        if self._linkerPath is None or not os.path.isfile(self._linkerPath):
            return
        try:
            text = _readText(self._linkerPath)
            self._linkerRegions = [
                {
                    "name": entry["name"],
                    "origin": entry["origin"],
                    "length": entry["length"],
                    "attributes": entry["attributes"],
                    "source": "linkerScript",
                    "kind": _inferRegionKind(
                        entry["name"], entry["origin"], entry["attributes"]
                    ),
                    "line": entry["line"],
                }
                for entry in parseLinkerMemory(text, self._linkerPath)
            ]
        except ImageError as error:
            self._linkerError = error
        except Exception as error:  # pragma: no cover - 防御性兜底
            self._linkerError = ImageError(
                "image_incomplete",
                "链接脚本解析失败",
                {"path": self._linkerPath, "reason": str(error)},
            )
        if self._linkerError is None and not self._linkerRegions:
            self._linkerError = ImageError(
                "image_incomplete",
                "链接脚本中没有可静态求值的 MEMORY 区域",
                {"path": self._linkerPath},
            )

    def _requireCompleteImage(self) -> None:
        missing: list[str] = []
        errors: list[dict] = []
        if self._mapPath is None or not os.path.isfile(self._mapPath):
            missing.append("map")
        elif self._mapError is not None:
            errors.append(self._mapError.toDict())
        if self._linkerPath is None or not os.path.isfile(self._linkerPath):
            missing.append("linkerScript")
        elif self._linkerError is not None:
            errors.append(self._linkerError.toDict())

        if not missing and not errors:
            return

        details = {
            "elfPath": self._elfPath,
            "mapPath": self._mapPath,
            "linkerScriptPath": self._linkerPath,
            "missing": missing,
            "errors": errors,
            "allowPartialImage": self._allowPartialImage,
        }
        if not self._allowPartialImage:
            raise ImageError(
                "image_incomplete",
                "MAP 或链接脚本缺失/解析失败，且 allowPartialImage=false",
                details,
            )

        for component in missing:
            self._issue(
                "image_incomplete",
                f"{component} 缺失，已降级为仅 ELF 能力",
                {"component": component},
            )
        for error in errors:
            self._issue(
                "image_incomplete",
                f"{error['code']}: {error['message']}，已降级为仅 ELF 能力",
                {"component": error["details"].get("path"), "error": error},
            )

    def _validateExtraRegions(self, extraRegions: list[dict] | None) -> list[dict]:
        if extraRegions is None:
            return []
        if not isinstance(extraRegions, (list, tuple)):
            raise ImageError(
                "invalid_region",
                "extraRegions 必须是数组",
                {"value": repr(extraRegions)},
            )
        regions = []
        names = set()
        for index, entry in enumerate(extraRegions):
            if not isinstance(entry, dict):
                raise ImageError(
                    "invalid_region",
                    "自定义区域必须是对象",
                    {"index": index, "value": repr(entry)},
                )
            name = entry.get("name")
            if not isinstance(name, str) or not name.strip():
                raise ImageError(
                    "invalid_region",
                    "自定义区域 name 必须是非空字符串",
                    {"index": index},
                )
            if name in names:
                raise ImageError(
                    "invalid_region",
                    "自定义区域名称重复",
                    {"index": index, "name": name},
                )
            start = parseAddress(entry.get("start"))
            size = entry.get("size")
            if isinstance(size, bool) or not isinstance(size, int) or size <= 0:
                raise ImageError(
                    "invalid_region",
                    "自定义区域 size 必须是正整数字节数",
                    {"index": index, "name": name, "size": repr(size)},
                )
            if start + size - 1 > MASK32:
                raise ImageError(
                    "invalid_region",
                    "自定义区域越过 32 位地址空间",
                    {"index": index, "name": name, "start": _hex(start), "size": size},
                )
            kind = entry.get("kind")
            if kind not in ("ram", "flash", "mmio"):
                raise ImageError(
                    "invalid_region",
                    "自定义区域 kind 只能是 ram/flash/mmio",
                    {"index": index, "name": name, "kind": repr(kind)},
                )
            names.add(name)
            regions.append(
                {
                    "name": name,
                    "origin": start,
                    "length": size,
                    "attributes": "",
                    "source": "custom",
                    "kind": kind,
                }
            )
        return regions

    def _buildRegions(self) -> list[dict]:
        if self._linkerRegions:
            regions = [dict(region) for region in self._linkerRegions]
            primarySource = "linkerScript"
        elif self._mapRegions:
            regions = [dict(region) for region in self._mapRegions]
            primarySource = "map"
        else:
            regions = self._regionsFromSegments()
            primarySource = "elf"
            if regions:
                self._issue(
                    "regions_from_elf",
                    "缺少 linker/MAP 区域表，RAM/Flash 分类退回 PT_LOAD 推导",
                    {"regions": len(regions)},
                )

        for mapRegion in self._mapRegions:
            existing = next((item for item in regions if item["name"] == mapRegion["name"]), None)
            if existing is None:
                if primarySource != "map":
                    regions.append(dict(mapRegion))
                continue
            if (
                existing["origin"] != mapRegion["origin"]
                or existing["length"] != mapRegion["length"]
            ):
                self._issue(
                    "linker_map_region_mismatch",
                    "链接脚本与 MAP 的 MEMORY 区域不一致，以链接脚本为准",
                    {
                        "name": mapRegion["name"],
                        "linker": {
                            "origin": _hex(existing["origin"]),
                            "length": existing["length"],
                        },
                        "map": {
                            "origin": _hex(mapRegion["origin"]),
                            "length": mapRegion["length"],
                        },
                    },
                )
        return regions

    def _regionsFromSegments(self) -> list[dict]:
        regions = []
        for segment in self._segments:
            if segment["memsz"] > 0:
                regions.append(
                    {
                        "name": f"PT_LOAD{segment['index']}",
                        "origin": segment["vaddr"],
                        "length": segment["memsz"],
                        "attributes": "",
                        "source": "elf",
                        "kind": _inferRegionKind(
                            f"PT_LOAD{segment['index']}", segment["vaddr"], ""
                        ),
                    }
                )
            if segment["filesz"] > 0:
                regions.append(
                    {
                        "name": f"PT_LOAD{segment['index']}:lma",
                        "origin": segment["paddr"],
                        "length": segment["filesz"],
                        "attributes": "",
                        "source": "elf",
                        "kind": _inferRegionKind(
                            f"PT_LOAD{segment['index']}", segment["paddr"], ""
                        ),
                    }
                )
        return regions

    def _annotateSections(self) -> None:
        for record in self._elfSections:
            if not record["alloc"]:
                continue
            classification = self.classify(record["vma"], max(record["size"], 1))
            record["region"] = classification["region"]
            record["kind"] = classification["kind"]
            if classification["kind"] == "unknown" and record["size"] > 0:
                self._issue(
                    "section_outside_regions",
                    "allocatable section 不在任何已确认 RAM/Flash/MMIO 区域",
                    {
                        "section": record["name"],
                        "vma": _hex(record["vma"]),
                        "size": record["size"],
                    },
                )
            for region in self._linkerRegions or self._regions:
                if region["source"] not in ("linkerScript", "map"):
                    continue
                regionStart = region["origin"]
                regionEnd = regionStart + region["length"]
                if (
                    regionStart <= record["vma"] < regionEnd
                    and record["size"] > 0
                    and record["vma"] + record["size"] > regionEnd
                ):
                    self._issue(
                        "section_exceeds_region",
                        "section 末端超出所属区域",
                        {
                            "section": record["name"],
                            "region": region["name"],
                            "sectionEnd": _hex(record["vma"] + record["size"]),
                            "regionEnd": _hex(regionEnd),
                        },
                    )

    def _crossCheck(self) -> None:
        byName = {record["name"]: record for record in self._elfSections}
        mapByName = {section["name"]: section for section in self._mapSections}

        for name, mapSection in mapByName.items():
            record = byName.get(name)
            if record is None:
                if mapSection["size"] > 0:
                    self._issue(
                        "map_only_section",
                        "MAP 输出 section 在 ELF 中不存在",
                        {
                            "section": name,
                            "vma": _hex(mapSection["vma"]),
                            "size": mapSection["size"],
                        },
                    )
                continue
            if not record["alloc"]:
                continue
            if record["vma"] != mapSection["vma"] or record["size"] != mapSection["size"]:
                raise ImageError(
                    "image_mismatch",
                    "ELF 与 MAP 的 section 布局冲突",
                    {
                        "section": name,
                        "elf": {"vma": _hex(record["vma"]), "size": record["size"]},
                        "map": {
                            "vma": _hex(mapSection["vma"]),
                            "size": mapSection["size"],
                        },
                        "mapLine": mapSection["line"],
                    },
                )
            record["mapVma"] = mapSection["vma"]
            record["mapSize"] = mapSection["size"]
            record["mapLine"] = mapSection["line"]
            if mapSection["lma"] is not None:
                record["mapLma"] = mapSection["lma"]
                if record["noBits"] or record["lmaSource"] == "no_file_bytes":
                    self._issue(
                        "nobits_load_address_ignored",
                        "MAP 给出 load address，但 section 无初始化文件字节",
                        {
                            "section": name,
                            "mapLoadAddress": _hex(mapSection["lma"]),
                            "noBits": record["noBits"],
                        },
                    )

        self._checkOverlaps()

    def _checkOverlaps(self) -> None:
        used = [
            record
            for record in self._elfSections
            if record["alloc"] and record["size"] > 0
        ]
        used.sort(key=lambda item: (item["vma"], item["size"]))
        previousEnd = None
        previousName = None
        for record in used:
            if previousEnd is not None and record["vma"] < previousEnd:
                self._issue(
                    "section_overlap",
                    "allocatable section 区间重叠",
                    {
                        "section": record["name"],
                        "previous": previousName,
                        "overlapBytes": previousEnd - record["vma"],
                    },
                )
            end = record["vma"] + record["size"]
            if previousEnd is None or end > previousEnd:
                previousEnd = end
                previousName = record["name"]

    # -- 统计 -------------------------------------------------------------

    def _buildHeapStack(self) -> dict:
        heapSize = self._symbolValue("_Min_Heap_Size")
        stackSize = self._symbolValue("_Min_Stack_Size")
        stackTop = self._symbolValue("_estack")
        stackBottom = self._symbolValue("_sstack")
        reservation = next(
            (record for record in self._elfSections if _isReservationSection(record["name"])),
            None,
        )
        reserved = reservation["size"] if reservation is not None else 0
        if reservation is None:
            reserved = (heapSize or 0) + (stackSize or 0)
        return {
            "heapSize": heapSize,
            "stackSize": stackSize,
            "stackTop": _hex(stackTop) if stackTop is not None else None,
            "stackBottom": _hex(stackBottom) if stackBottom is not None else None,
            "reservationSection": reservation["name"] if reservation is not None else None,
            "reservedBytes": reserved,
        }

    def _buildTotals(self) -> dict:
        allocated: list[tuple[int, int]] = []
        reserved: list[tuple[int, int]] = []
        flashInit: list[tuple[int, int]] = []

        for record in self._elfSections:
            if not record["alloc"] or record["size"] == 0:
                continue
            interval = (record["vma"], record["vma"] + record["size"])
            if _isReservationSection(record["name"]):
                reserved.append(interval)
            else:
                allocated.append(interval)
            if record["lma"] is not None and record["initializedBytes"] > 0:
                flashKind = self.classify(record["lma"], 1)["kind"]
                if flashKind == "flash":
                    flashInit.append((record["lma"], record["lma"] + record["initializedBytes"]))

        ramRegions = [region for region in self._regions if region["kind"] == "ram"]
        flashRegions = [region for region in self._regions if region["kind"] == "flash"]

        ramAllocatedBytes = _coveredLength(allocated, ramRegions)
        reservedBytes = _coveredLength(reserved, ramRegions) or self._heapStack["reservedBytes"]
        flashInitBytes = _coveredLength(flashInit, flashRegions)

        holeBytes = 0
        for region in ramRegions + flashRegions:
            coverage = _mergeIntervals(
                [interval for interval in allocated + reserved if _within(interval, region)]
            )
            covered = sum(end - start for start, end in coverage)
            holeBytes += max(region["length"] - covered, 0)

        return {
            "flashInitBytes": flashInitBytes,
            "ramAllocatedBytes": ramAllocatedBytes,
            "reservedBytes": reservedBytes,
            "holeBytes": holeBytes,
        }

    def _symbolValue(self, name: str) -> int | None:
        matches = [record for record in self._symbols if record["name"] == name]
        if not matches:
            return None
        preferred = next(
            (record for record in matches if record["section"] == "ABS"), matches[0]
        )
        return preferred["value"]

    def _buildIdentity(self) -> dict:
        return {
            "elf": _fileIdentity(self._elfPath),
            "map": _fileIdentity(self._mapPath) if self._mapPath else None,
            "linkerScript": _fileIdentity(self._linkerPath) if self._linkerPath else None,
        }

    # -- DWARF ------------------------------------------------------------

    def _ensureDwarf(self) -> None:
        if self._dwarfReady:
            return
        self._dwarfReady = True
        try:
            if not self._elf.has_dwarf_info():
                return
            dwarf = self._elf.get_dwarf_info()
            cus = list(dwarf.iter_CUs())
        except (ELFError, DWARFError, KeyError, ValueError):
            return
        if not cus:
            return
        self._dwarfInfo = dwarf
        for cu in cus:
            self._dwarfCus[cu.cu_offset] = cu
            self._dwarfSpans.append((cu.cu_offset, cu.cu_offset + cu.size, cu))
        self._dwarfAvailable = True
        for cu in cus:
            try:
                cuSource = self._cuSource(cu)
            except Exception:  # pragma: no cover - 调试信息异常时保持可用
                cuSource = None
            try:
                for die in cu.iter_DIEs():
                    if die.tag != "DW_TAG_variable":
                        continue
                    nameAttr = die.attributes.get("DW_AT_name")
                    if nameAttr is None:
                        continue
                    name = _decodeName(nameAttr.value)
                    if not name:
                        continue
                    entry = {
                        "cu": cu.cu_offset,
                        "cuObject": cu,
                        "source": cuSource,
                        "dieOffset": die.offset,
                        "declaration": _attributeBool(die, "DW_AT_declaration"),
                        "die": die,
                    }
                    try:
                        declSource = self._declSource(cu, die)
                    except Exception:  # pragma: no cover
                        declSource = None
                    if declSource:
                        entry["source"] = declSource
                    self._dwarfByName.setdefault(name, []).append(entry)
            except (DWARFError, KeyError, ValueError, AttributeError):
                continue

    def _cuSource(self, cu: object) -> str | None:
        try:
            top = cu.get_top_DIE()
        except Exception:
            return None
        attr = top.attributes.get("DW_AT_name")
        if attr is None:
            return None
        name = _decodeName(attr.value)
        return name or None

    def _declSource(self, cu: object, die: object) -> str | None:
        attr = die.attributes.get("DW_AT_decl_file")
        if attr is None:
            return None
        try:
            lineProgram = self._lineProgram(cu)
            if lineProgram is None:
                return None
            header = lineProgram.header
            files = header["file_entry"]
            index = int(attr.value)
            if int(header["version"]) >= 5:
                entry = files[index] if 0 <= index < len(files) else None
            else:
                entry = files[index - 1] if 1 <= index <= len(files) else None
            if entry is None:
                return None
            name = _decodeName(entry.name)
            directory = _decodeName(entry.dir) if "dir" in entry else None
            if not name:
                return None
            if directory and not os.path.isabs(name):
                return os.path.join(directory, name)
            return name
        except Exception:
            return None

    def _lineProgram(self, cu: object) -> object | None:
        key = cu.cu_offset
        if key in self._linePrograms:
            return self._linePrograms[key]
        program = None
        try:
            program = self._dwarfInfo.line_program_for_CU(cu)
        except Exception:
            program = None
        self._linePrograms[key] = program
        return program

    def _dieForRef(self, cu: object, attr: object) -> tuple[object, object] | None:
        form = getattr(attr, "form", "")
        value = getattr(attr, "value", None)
        if not isinstance(value, int):
            return None
        if form == "DW_FORM_ref_addr":
            refCu = self._cuForOffset(value)
            if refCu is None:
                return None
            try:
                return refCu, refCu.get_DIE_from_refaddr(value)
            except (DWARFError, KeyError, ValueError):
                return None
        if form == "DW_FORM_ref_sig8":
            return None
        try:
            return cu, cu.get_DIE_from_refaddr(cu.cu_offset + value)
        except (DWARFError, KeyError, ValueError):
            return None

    def _cuForOffset(self, offset: int) -> object | None:
        for start, end, cu in self._dwarfSpans:
            if start <= offset < end:
                return cu
        return None

    def _stripQualifiers(self, cu: object, die: object) -> tuple[object, object]:
        for _ in range(16):
            if die.tag not in _DWARF_QUALIFIER_TAGS:
                break
            attr = die.attributes.get("DW_AT_type")
            if attr is None:
                break
            result = self._dieForRef(cu, attr)
            if result is None:
                break
            cu, die = result
        return cu, die

    def _typeNameOf(self, cu: object, die: object) -> str | None:
        names: list[str] = []
        for _ in range(16):
            attr = die.attributes.get("DW_AT_name")
            if attr is not None:
                name = _decodeName(attr.value)
                if name:
                    names.append(name)
            if die.tag not in _DWARF_QUALIFIER_TAGS:
                break
            typeAttr = die.attributes.get("DW_AT_type")
            if typeAttr is None:
                break
            result = self._dieForRef(cu, typeAttr)
            if result is None:
                break
            cu, die = result
        if not names:
            return None
        return names[0]

    def _byteSize(self, cu: object, die: object) -> int | None:
        currentCu = cu
        currentDie = die
        for _ in range(8):
            value = _attributeInt(currentDie, "DW_AT_byte_size")
            if value is not None:
                return value
            if currentDie.tag in _POINTER_TAGS:
                return 4
            if currentDie.tag not in _DWARF_QUALIFIER_TAGS:
                return None
            attr = currentDie.attributes.get("DW_AT_type")
            if attr is None:
                return None
            result = self._dieForRef(currentCu, attr)
            if result is None:
                return None
            currentCu, currentDie = result
        return None

    def _findMember(self, die: object, memberName: str) -> object | None:
        for child in die.iter_children():
            if child.tag != "DW_TAG_member":
                continue
            nameAttr = child.attributes.get("DW_AT_name")
            if nameAttr is not None and _decodeName(nameAttr.value) == memberName:
                return child
        return None

    def _memberOffset(self, member: object) -> int | None:
        attr = member.attributes.get("DW_AT_data_member_location")
        if attr is None:
            return 0
        value = attr.value
        if isinstance(value, int):
            return value
        return _expressionOffset(value)

    def _bitfieldInfo(self, member: object) -> dict | None:
        bitSize = _attributeInt(member, "DW_AT_bit_size")
        if bitSize is None:
            return None
        return {
            "bitSize": bitSize,
            "dataBitOffset": _attributeInt(member, "DW_AT_data_bit_offset"),
            "bitOffset": _attributeInt(member, "DW_AT_bit_offset"),
        }

    def _arrayInfo(self, cu: object, die: object) -> dict | None:
        dims: list[int | None] = []
        currentCu = cu
        currentDie = die
        rawElement: tuple[object, object] | None = None
        for _ in range(8):
            if currentDie.tag != "DW_TAG_array_type":
                break
            subDims: list[int | None] = []
            for child in currentDie.iter_children():
                if child.tag != "DW_TAG_subrange_type":
                    continue
                count = _attributeInt(child, "DW_AT_count")
                if count is None:
                    upper = _attributeInt(child, "DW_AT_upper_bound")
                    count = None if upper is None else upper + 1
                subDims.append(count)
            if not subDims:
                subDims = [None]
            dims.extend(subDims)
            typeAttr = currentDie.attributes.get("DW_AT_type")
            if typeAttr is None:
                return None
            result = self._dieForRef(currentCu, typeAttr)
            if result is None:
                return None
            rawElement = result
            currentCu, currentDie = self._stripQualifiers(*result)
        element = (currentCu, currentDie)
        elemSize = self._byteSize(*element)
        return {
            "dims": dims,
            "element": element,
            "elementSize": elemSize,
            "elementRaw": rawElement,
        }

    # -- resolve 辅助 -----------------------------------------------------

    def _baseCandidate(self, record: dict) -> dict:
        thumb = record["type"] == "STT_FUNC" and bool(record["value"] & 1)
        address = (record["value"] & ~1) if thumb else record["value"]
        section = record["section"]
        location = "static"
        storage = "static"
        if section == "COMMON":
            location = "unknown"
            storage = "common"
        elif section == "ABS":
            location = "static"
        elif thumb:
            storage = "function"
        candidate = {
            "address": _hex(address),
            "size": record["size"],
            "typeName": None,
            "storage": storage,
            "location": location,
            "reason": None,
            "section": section,
            "binding": record["binding"],
            "symbolIndex": record["symbolIndex"],
            "symbolTable": record["table"],
        }
        if thumb:
            candidate["thumb"] = True
        entry = self._dwarfEntryForSymbol(record)
        if entry is not None:
            candidate["cu"] = entry["cu"]
            candidate["source"] = entry["source"]
            candidate["dieOffset"] = entry["dieOffset"]
            candidate["typeName"] = self._variableTypeName(entry)
        return candidate

    def _dwarfEntryForSymbol(self, record: dict) -> dict | None:
        entries = self._dwarfEntriesFor(record["name"])
        if not entries:
            return None
        definitions = [entry for entry in entries if not entry["declaration"]]
        pool = definitions or entries
        if len(pool) == 1:
            return pool[0]
        for entry in pool:
            if self._sourceMatches(entry.get("source"), record["section"]):
                return entry
        return pool[0]

    def _dwarfEntriesFor(self, name: str) -> list[dict]:
        self._ensureDwarf()
        return self._dwarfByName.get(name, [])

    def _variableTypeName(self, entry: dict) -> str | None:
        try:
            attr = entry["die"].attributes.get("DW_AT_type")
            if attr is None:
                return None
            result = self._dieForRef(entry["cuObject"], attr)
            if result is None:
                return None
            return self._typeNameOf(*result)
        except Exception:
            return None

    def _symbolMatchesSource(self, record: dict, source: str) -> bool:
        entry = self._dwarfEntryForSymbol(record)
        if entry is None:
            return False
        return self._sourceMatches(entry.get("source"), source) or self._sourceMatches(
            self._cuSourceOf(entry), source
        )

    def _cuSourceOf(self, entry: dict) -> str | None:
        try:
            return self._cuSource(entry["cuObject"])
        except Exception:
            return None

    @staticmethod
    def _sourceMatches(candidate: str | None, wanted: str | None) -> bool:
        if not candidate or not wanted:
            return False
        left = candidate.replace("\\", "/").lower()
        right = wanted.replace("\\", "/").lower()
        if left == right or left.endswith("/" + right) or right.endswith("/" + left):
            return True
        return os.path.basename(left) == os.path.basename(right)

    def _applyPath(self, record: dict, candidate: dict, segments: list[tuple], readPointer=None) -> dict:
        entry = self._dwarfEntryForSymbol(record)
        if entry is None:
            if segments:
                raise _PathFailure(
                    "unsupported",
                    "dwarf_unavailable",
                    "缺少该符号的 DWARF 类型信息，无法解析成员/下标路径",
                )
            if record["size"] == 0:
                candidate["size"] = 0
            return candidate

        die = entry["die"]
        cu = entry["cuObject"]
        typeAttr = die.attributes.get("DW_AT_type")
        if typeAttr is None:
            raise _PathFailure("unsupported", "type_unavailable", "变量没有 DWARF 类型信息")
        result = self._dieForRef(cu, typeAttr)
        if result is None:
            raise _PathFailure("unsupported", "type_unavailable", "无法解析变量类型 DIE")
        displayRef = result
        cu, typeDie = result

        offset = 0
        baseAddress = int(candidate["address"], 16)
        dims: list[int | None] | None = None
        arrayElement: tuple[object, object] | None = None
        elementSize: int | None = None
        bitfield: dict | None = None

        for segmentIndex, (kind, value) in enumerate(segments):
            cu, typeDie = self._stripQualifiers(cu, typeDie)
            if dims is None and typeDie.tag == "DW_TAG_array_type":
                info = self._arrayInfo(cu, typeDie)
                if info is None:
                    raise _PathFailure(
                        "unsupported", "array_unavailable", "无法解析数组维度", segmentIndex
                    )
                dims = list(info["dims"])
                arrayElement = info["element"]
                elementSize = info["elementSize"]
                displayRef = info["elementRaw"] or info["element"]

            if dims is not None:
                if kind != "index":
                    raise _PathFailure(
                        "unsupported",
                        "member_of_array",
                        "数组类型只能使用下标访问",
                        segmentIndex,
                    )
                if not dims:
                    raise _PathFailure(
                        "unsupported", "index_on_scalar", "标量不支持下标", segmentIndex
                    )
                count = dims[0]
                if count is not None and value >= count:
                    raise _PathFailure(
                        "unsupported",
                        "index_out_of_bounds",
                        f"下标 {value} 超出数组维度 {count}",
                        segmentIndex,
                    )
                stride = (elementSize or 0) * _product([item for item in dims[1:] if item])
                offset += value * stride
                dims = dims[1:]
                if not dims:
                    if arrayElement is None:
                        raise _PathFailure(
                            "unsupported", "array_unavailable", "数组元素类型缺失", segmentIndex
                        )
                    cu, typeDie = arrayElement
                    dims = None
                continue

            if typeDie.tag in _AGGREGATE_TAGS:
                if kind != "member":
                    raise _PathFailure(
                        "unsupported",
                        "index_on_struct",
                        "结构体不支持整数下标",
                        segmentIndex,
                    )
                member = self._findMember(typeDie, value)
                if member is None:
                    raise _PathFailure(
                        "not_found",
                        "member_not_found",
                        f"结构体中没有成员 {value}",
                        segmentIndex,
                    )
                memberOffset = self._memberOffset(member)
                if memberOffset is None:
                    raise _PathFailure(
                        "unsupported",
                        "member_location_unsupported",
                        "成员偏移不是可静态求值的常量",
                        segmentIndex,
                    )
                offset += memberOffset
                if self._bitfieldInfo(member) is not None:
                    bitfield = self._bitfieldInfo(member)
                typeAttr = member.attributes.get("DW_AT_type")
                if typeAttr is None:
                    raise _PathFailure(
                        "unsupported", "member_type_unavailable", "成员缺少类型信息", segmentIndex
                    )
                result = self._dieForRef(cu, typeAttr)
                if result is None:
                    raise _PathFailure(
                        "unsupported", "member_type_unavailable", "无法解析成员类型 DIE", segmentIndex
                    )
                displayRef = result
                cu, typeDie = result
                continue

            if typeDie.tag in _POINTER_TAGS:
                if readPointer is None:
                    raise _PathFailure(
                        "target-dependent",
                        "pointer_dereference",
                        "解引用指针需要先读取目标内存中的指针值",
                        segmentIndex,
                    )
                pointerSize = self._byteSize(cu, typeDie)
                if pointerSize is None:
                    raise _PathFailure(
                        "unsupported",
                        "pointer_size_unknown",
                        "无法确定指针宽度",
                        segmentIndex,
                    )
                storageAddress = baseAddress + offset
                pointerValue = readPointer(storageAddress, pointerSize, segmentIndex)
                if not isinstance(pointerValue, int) or pointerValue <= 0:
                    raise _PathFailure(
                        "unsupported",
                        "pointer_value_invalid",
                        "指针值为空或不可读",
                        segmentIndex,
                    )
                targetAttr = typeDie.attributes.get("DW_AT_type")
                if targetAttr is None:
                    raise _PathFailure(
                        "unsupported",
                        "pointer_target_unavailable",
                        "指针缺少目标类型",
                        segmentIndex,
                    )
                deref = self._dieForRef(cu, targetAttr)
                if deref is None:
                    raise _PathFailure(
                        "unsupported",
                        "pointer_target_unavailable",
                        "无法解析指针目标类型 DIE",
                        segmentIndex,
                    )
                baseAddress = pointerValue
                offset = 0
                displayRef = deref
                cu, typeDie = deref
                continue

            raise _PathFailure(
                "unsupported",
                "not_aggregate",
                f"类型 {typeDie.tag} 不支持成员或下标访问",
                segmentIndex,
            )

        displayName = self._typeNameOf(*displayRef) if displayRef is not None else None
        if dims is not None:
            size = _product([item for item in dims if item]) * (elementSize or 0) or None
        else:
            size = self._byteSize(cu, typeDie)
        candidate["address"] = _hex(baseAddress + offset)
        candidate["offset"] = offset
        candidate["typeName"] = displayName or candidate.get("typeName")
        if size is not None:
            candidate["size"] = size
        elif record["size"] > offset:
            candidate["size"] = record["size"] - offset
        if bitfield is not None:
            candidate["bitfield"] = bitfield
            candidate["storage"] = "bitfield"
        return candidate

    def _resolveViaDwarf(
        self,
        result: dict,
        baseName: str,
        segments: list[tuple],
        source: str | None,
        frame: object | None,
        readPointer=None,
    ) -> dict:
        entries = self._dwarfEntriesFor(baseName)
        if not entries:
            result["status"] = "not_found"
            result["errors"].append(
                {
                    "code": "symbol_not_found",
                    "message": "符号表和 DWARF 中都没有该名称",
                    "details": {"name": baseName},
                }
            )
            return result
        if source is not None:
            entries = [
                entry
                for entry in entries
                if self._sourceMatches(entry.get("source"), source)
                or self._sourceMatches(self._cuSourceOf(entry), source)
            ]
            if not entries:
                result["status"] = "not_found"
                result["errors"].append(
                    {
                        "code": "source_not_found",
                        "message": "指定 source 中没有该符号",
                        "details": {"name": baseName, "source": source},
                    }
                )
                return result
        if len(entries) > 1:
            result["status"] = "ambiguous_symbol"
            for entry in entries:
                result["candidates"].append(
                    {
                        "address": None,
                        "size": self._entryTypeSize(entry),
                        "typeName": self._variableTypeName(entry),
                        "storage": "unknown",
                        "location": "unknown",
                        "reason": "duplicate_dwarf_variable",
                        "cu": entry["cu"],
                        "source": entry["source"],
                        "dieOffset": entry["dieOffset"],
                    }
                )
            return result

        entry = entries[0]
        address = _staticLocationAddress(entry["die"])
        candidate = {
            "address": None,
            "size": self._entryTypeSize(entry),
            "typeName": self._variableTypeName(entry),
            "storage": "static" if address is not None else "stack",
            "location": "static" if address is not None else "runtime",
            "reason": None,
            "cu": entry["cu"],
            "source": entry["source"],
            "dieOffset": entry["dieOffset"],
        }
        if address is None:
            candidate["reason"] = (
                "frame_selection_requires_target"
                if frame is not None
                else "dwarf_location_requires_target"
            )
            result["candidates"].append(candidate)
            result["status"] = "target-dependent"
            return result

        candidate["address"] = _hex(address)
        record = {
            "name": baseName,
            "value": address,
            "size": candidate["size"] or 0,
            "binding": "STB_LOCAL",
            "type": "STT_OBJECT",
            "section": "<dwarf>",
            "symbolIndex": -1,
            "table": "<dwarf>",
        }
        try:
            candidate = self._applyPath(record, candidate, segments, readPointer)
        except _PathFailure as failure:
            candidate["reason"] = failure.message
            if failure.status == "target-dependent":
                candidate["location"] = "runtime"
            result["candidates"].append(candidate)
            result["status"] = failure.status
            if failure.status != "target-dependent":
                result["errors"].append(
                    {
                        "code": failure.code,
                        "message": failure.message,
                        "details": {"name": baseName, "segment": failure.segment},
                    }
                )
            return result
        result["candidates"].append(candidate)
        result["status"] = "resolved"
        return result

    def _entryTypeSize(self, entry: dict) -> int | None:
        try:
            attr = entry["die"].attributes.get("DW_AT_type")
            if attr is None:
                return None
            result = self._dieForRef(entry["cuObject"], attr)
            if result is None:
                return None
            return self._byteSize(*self._stripQualifiers(*result))
        except Exception:
            return None

    # -- 格式化 -----------------------------------------------------------

    def _formatSection(self, record: dict) -> dict:
        return {
            "index": record["index"],
            "name": record["name"],
            "type": record["type"],
            "vma": _hex(record["vma"]),
            "size": record["size"],
            "lma": _hex(record["lma"]) if record["lma"] is not None else None,
            "lmaSource": record["lmaSource"],
            "fileOffset": record["fileOffset"],
            "alignment": record["alignment"],
            "flags": record["flags"],
            "noBits": record["noBits"],
            "zeroLength": record["zeroLength"],
            "initializedBytes": record["initializedBytes"],
            "segmentIndex": record["segmentIndex"],
            "region": record["region"],
            "kind": record["kind"],
            "mapLoadAddress": _hex(record["mapLma"]) if record["mapLma"] is not None else None,
        }

    def _formatSegment(self, segment: dict) -> dict:
        return {
            "index": segment["index"],
            "type": "PT_LOAD",
            "vaddr": _hex(segment["vaddr"]),
            "paddr": _hex(segment["paddr"]),
            "fileOffset": segment["offset"],
            "fileSize": segment["filesz"],
            "memorySize": segment["memsz"],
            "alignment": segment["align"],
            "flags": segment["flags"],
        }

    def _formatSymbolCandidate(self, record: dict) -> dict:
        thumb = record["type"] == "STT_FUNC" and bool(record["value"] & 1)
        address = (record["value"] & ~1) if thumb else record["value"]
        candidate = {
            "name": record["name"],
            "address": _hex(address),
            "size": record["size"],
            "binding": record["binding"],
            "type": record["type"],
            "section": record["section"],
            "symbolIndex": record["symbolIndex"],
        }
        if thumb:
            candidate["thumb"] = True
        entry = self._dwarfEntryForSymbol(record)
        if entry is not None:
            candidate["cu"] = entry["cu"]
            candidate["source"] = entry["source"]
            candidate["dieOffset"] = entry["dieOffset"]
        return candidate

    def _classifyResult(
        self,
        start: int,
        size: int,
        kind: str,
        region: str | None,
        source: str | None,
        builtin: bool,
        note: str,
    ) -> dict:
        return {
            "address": _hex(start),
            "size": size,
            "kind": kind,
            "region": region,
            "source": source,
            "builtin": builtin,
            "note": note,
        }

    def _issue(self, code: str, message: str, details: dict | None = None) -> None:
        self._issues.append(
            {"code": code, "message": message, "details": dict(details or {})}
        )


# ---------------------------------------------------------------------------
# 模块级工具
# ---------------------------------------------------------------------------


def _hex(value: int) -> str:
    return f"0x{value:x}"


def _absolutePath(path: str | os.PathLike[str]) -> str:
    return os.path.abspath(os.fspath(path))


def _optionalAbsolutePath(path: str | os.PathLike[str] | None) -> str | None:
    if path is None:
        return None
    return _absolutePath(path)


def _readText(path: str) -> str:
    with open(path, "r", encoding="utf-8", errors="replace") as handle:
        return handle.read()


def _fileIdentity(path: str | None) -> dict | None:
    if not path or not os.path.isfile(path):
        return None
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    stat = os.stat(path)
    return {
        "path": path,
        "size": stat.st_size,
        "mtime": int(stat.st_mtime),
        "sha256": digest.hexdigest(),
    }


def _formatSectionFlags(flags: int) -> str:
    text = ""
    if flags & 0x1:
        text += "W"
    if flags & 0x2:
        text += "A"
    if flags & 0x4:
        text += "X"
    if flags & 0x400:
        text += "T"
    return text


def _formatSegmentFlags(flags: int) -> str:
    text = ""
    if flags & 0x4:
        text += "R"
    if flags & 0x2:
        text += "W"
    if flags & 0x1:
        text += "X"
    return text


def _inferRegionKind(name: str, origin: int, attributes: str = "") -> str:
    upper = name.upper()
    if "FLASH" in upper:
        return "flash"
    if "RAM" in upper or "TCM" in upper:
        return "ram"
    if FLASH_START <= origin < FLASH_END:
        return "flash"
    lowered = attributes.lower()
    if "x" in lowered and "w" not in lowered:
        return "flash"
    return "ram"


def _isReservationSection(name: str) -> bool:
    lowered = name.lower()
    if lowered in (".heap", ".stack"):
        return True
    return "heap" in lowered and "stack" in lowered


def _decodeName(value: object) -> str | None:
    if isinstance(value, bytes):
        try:
            return value.decode("utf-8", errors="replace")
        except Exception:  # pragma: no cover
            return None
    if isinstance(value, str):
        return value
    return None


def _attributeInt(die: object, name: str) -> int | None:
    attr = die.attributes.get(name)
    if attr is None:
        return None
    if isinstance(attr.value, int):
        return attr.value
    return None


def _attributeBool(die: object, name: str) -> bool:
    attr = die.attributes.get(name)
    if attr is None:
        return False
    return bool(attr.value)


def _expressionOffset(value: object) -> int | None:
    if isinstance(value, int):
        return value
    data = _asBytes(value)
    if data is None:
        return None
    if not data:
        return 0
    if data[0] == 0x23:  # DW_OP_plus_uconst
        result = 0
        shift = 0
        for byte in data[1:]:
            result |= (byte & 0x7F) << shift
            if not byte & 0x80:
                break
            shift += 7
        return result
    if data[0] == 0x10 and len(data) >= 2:  # DW_OP_const1u
        return data[1]
    if data[0] == 0x08 and len(data) >= 3:  # DW_OP_const2u
        return int.from_bytes(data[1:3], "little")
    return None


def _staticLocationAddress(die: object) -> int | None:
    attr = die.attributes.get("DW_AT_location")
    if attr is None:
        return None
    value = attr.value
    if isinstance(value, int):
        return value
    data = _asBytes(value)
    if data is None:
        return None
    if len(data) >= 5 and data[0] == 0x03:  # DW_OP_addr
        return int.from_bytes(data[1:5], "little")
    if len(data) == 2 and data[0] == 0x10:  # DW_OP_const1u
        return data[1]
    return None


def _asBytes(value: object) -> bytes | None:
    if isinstance(value, (bytes, bytearray)):
        return bytes(value)
    if isinstance(value, (list, tuple)):
        try:
            return bytes(int(item) & 0xFF for item in value)
        except (TypeError, ValueError):  # pragma: no cover - 防御性
            return None
    return None


def _product(values: list[int]) -> int:
    result = 1
    for value in values:
        result *= value
    return result


def _parseVariablePath(name: str) -> tuple[str, list[tuple[str, object]]] | None:
    text = name
    index = 0
    length = len(text)
    while index < length and text[index].isspace():
        index += 1
    match = _IDENTIFIER.match(text, index)
    if match is None:
        return None
    baseName = match.group(0)
    index = match.end()
    segments: list[tuple[str, object]] = []
    while True:
        while index < length and text[index].isspace():
            index += 1
        if index >= length:
            break
        if text.startswith("->", index):
            index += 2
            match = _IDENTIFIER.match(text, index)
            if match is None:
                return None
            segments.append(("member", match.group(0)))
            index = match.end()
            continue
        if text[index] == ".":
            index += 1
            match = _IDENTIFIER.match(text, index)
            if match is None:
                return None
            segments.append(("member", match.group(0)))
            index = match.end()
            continue
        if text[index] == "[":
            close = text.find("]", index + 1)
            if close < 0:
                return None
            numberText = text[index + 1 : close].strip()
            if not re.fullmatch(r"\d+", numberText):
                return None
            segments.append(("index", int(numberText, 10)))
            index = close + 1
            continue
        return None
    return baseName, segments


def _mergeIntervals(intervals: list[tuple[int, int]]) -> list[tuple[int, int]]:
    if not intervals:
        return []
    ordered = sorted((start, end) for start, end in intervals if end > start)
    merged = [ordered[0]]
    for start, end in ordered[1:]:
        lastStart, lastEnd = merged[-1]
        if start <= lastEnd:
            if end > lastEnd:
                merged[-1] = (lastStart, end)
        else:
            merged.append((start, end))
    return merged


def _within(interval: tuple[int, int], region: dict) -> bool:
    regionStart = region["origin"]
    regionEnd = regionStart + region["length"]
    return interval[0] >= regionStart and interval[1] <= regionEnd


def _coveredLength(intervals: list[tuple[int, int]], regions: list[dict]) -> int:
    if not regions:
        return sum(end - start for start, end in _mergeIntervals(intervals))
    clipped = []
    for region in regions:
        regionStart = region["origin"]
        regionEnd = regionStart + region["length"]
        for start, end in intervals:
            low = max(start, regionStart)
            high = min(end, regionEnd)
            if high > low:
                clipped.append((low, high))
    return sum(end - start for start, end in _mergeIntervals(clipped))

# ==========================================================================
# 合并段：memory_gdb
# ==========================================================================






# ---------------------------------------------------------------------------
# 错误类型
# ---------------------------------------------------------------------------


class GdbError(Exception):
    """GDB 交互错误，携带机器可读的 code 与 details。"""

    def __init__(self, code: str, message: str, details: Optional[dict] = None):
        super().__init__(message)
        self.code = str(code)
        self.message = str(message)
        self.details = dict(details) if details else {}


class PathSyntaxError(GdbError):
    """受限变量路径语法错误，code 固定为 ``invalid_path``。"""

    def __init__(self, message: str, details: Optional[dict] = None):
        super().__init__("invalid_path", message, details)


# ---------------------------------------------------------------------------
# 受限变量路径：tokenizer + 递归下降 parser
#
#   path    := unary
#   unary   := '*' unary | postfix
#   postfix := primary { '.' ident | '->' ident | '[' integer ']' }
#   primary := identifier | '(' path ')'
# ---------------------------------------------------------------------------

_IDENTIFIER_START = frozenset(string.ascii_letters + "_")
_IDENTIFIER_CHARS = frozenset(string.ascii_letters + string.digits + "_")

_MULTI_CHAR_OPERATORS = (
    "->",
    "++",
    "--",
    "+=",
    "-=",
    "*=",
    "/=",
    "%=",
    "==",
    "!=",
    "<=",
    ">=",
    "&&",
    "||",
    "<<",
    ">>",
    "::",
)

_SINGLE_CHAR_OPERATORS = frozenset(".[]()*+-,=/%!~&|<>^?:")

_ASSIGNMENT_OPERATORS = frozenset(("=", "+=", "-=", "*=", "/=", "%="))
_INCREMENT_OPERATORS = frozenset(("++", "--"))
_ARITHMETIC_OPERATORS = frozenset(
    ("+", "-", "*", "/", "%", "<<", ">>", "&", "|", "^", "&&", "||", "==",
     "!=", "<", ">", "<=", ">=", "!", "~", "?", ":")
)

_IDENTIFIER_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")

# ``-target-select`` 的成功结果是 ``^connected``，不是 ``^done``；漏掉它会让
# 命令等待超时。``^exit`` 同样是终态结果。
_MI_RESULT_TYPES = frozenset(("done", "error", "exit", "connected"))


def _tokenizePath(text: str) -> list:
    """把受限路径文本切分为 token 列表，遇到未识别字符立即报错。"""
    tokens = []
    index = 0
    length = len(text)
    while index < length:
        char = text[index]
        if char.isspace():
            index += 1
            continue
        if char in _IDENTIFIER_START:
            start = index
            index += 1
            while index < length and text[index] in _IDENTIFIER_CHARS:
                index += 1
            tokens.append({"type": "identifier", "value": text[start:index], "index": start})
            continue
        if char.isdigit():
            start = index
            index += 1
            while index < length and text[index].isdigit():
                index += 1
            tokens.append({"type": "integer", "value": int(text[start:index]), "index": start})
            continue
        twoChars = text[index:index + 2]
        if twoChars in _MULTI_CHAR_OPERATORS:
            tokens.append({"type": "operator", "value": twoChars, "index": index})
            index += 2
            continue
        if char in _SINGLE_CHAR_OPERATORS:
            tokens.append({"type": "operator", "value": char, "index": index})
            index += 1
            continue
        raise PathSyntaxError(
            "路径中存在未识别 token: {!r}".format(char),
            {"index": index, "token": char},
        )
    return tokens


class _RestrictedPathParser:
    """受限路径递归下降 parser，只产出设计文档规定的五种 AST 节点。"""

    def __init__(self, tokens: list):
        self.tokens = tokens
        self.position = 0

    # -- 辅助方法 ----------------------------------------------------------

    def _current(self) -> Optional[dict]:
        if self.position < len(self.tokens):
            return self.tokens[self.position]
        return None

    def _peekOperator(self, value: str) -> bool:
        token = self._current()
        return token is not None and token["type"] == "operator" and token["value"] == value

    def _expectOperator(self, value: str) -> None:
        if not self._peekOperator(value):
            token = self._current()
            if token is None:
                raise PathSyntaxError(
                    "路径意外结束，缺少 {!r}".format(value),
                    {"index": -1, "token": ""},
                )
            raise PathSyntaxError(
                "此处应为 {!r}，得到 {!r}".format(value, token["value"]),
                {"index": token["index"], "token": token["value"]},
            )
        self.position += 1

    def _expectIdentifier(self, role: str) -> str:
        token = self._current()
        if token is not None and token["type"] == "identifier":
            self.position += 1
            return token["value"]
        if token is None:
            raise PathSyntaxError(
                "路径意外结束，缺少{}".format(role),
                {"index": -1, "token": ""},
            )
        raise PathSyntaxError(
            "{}必须是标识符，得到 {!r}".format(role, token["value"]),
            {"index": token["index"], "token": token["value"]},
        )

    # -- 语法规则 ----------------------------------------------------------

    def parse(self) -> dict:
        if not self.tokens:
            raise PathSyntaxError("路径为空", {"index": 0, "token": ""})
        node = self.parseUnary()
        token = self._current()
        if token is not None:
            self._rejectUnexpected(token)
        return node

    def parseUnary(self) -> dict:
        if self._peekOperator("*"):
            self.position += 1
            return {"kind": "deref", "base": self.parseUnary()}
        return self.parsePostfix()

    def parsePostfix(self) -> dict:
        node = self.parsePrimary()
        while True:
            if self._peekOperator("."):
                self.position += 1
                node = {
                    "kind": "member",
                    "base": node,
                    "name": self._expectIdentifier("成员名"),
                    "arrow": False,
                }
            elif self._peekOperator("->"):
                self.position += 1
                node = {
                    "kind": "member",
                    "base": node,
                    "name": self._expectIdentifier("成员名"),
                    "arrow": True,
                }
            elif self._peekOperator("["):
                self.position += 1
                value = self._expectIndexValue()
                self._expectOperator("]")
                node = {"kind": "index", "base": node, "value": value}
            else:
                return node

    def parsePrimary(self) -> dict:
        token = self._current()
        if token is None:
            raise PathSyntaxError("路径意外结束", {"index": -1, "token": ""})
        if token["type"] == "identifier":
            self.position += 1
            return {"kind": "identifier", "name": token["value"]}
        if token["type"] == "operator" and token["value"] == "(":
            self.position += 1
            node = self.parseUnary()
            self._expectOperator(")")
            return {"kind": "group", "base": node}
        if token["type"] == "operator" and token["value"] in _INCREMENT_OPERATORS:
            raise PathSyntaxError(
                "路径不允许递增/递减",
                {"index": token["index"], "token": token["value"]},
            )
        raise PathSyntaxError(
            "此处应为标识符或 '('，得到 {!r}".format(token["value"]),
            {"index": token["index"], "token": token["value"]},
        )

    def _expectIndexValue(self) -> int:
        token = self._current()
        if token is not None and token["type"] == "integer":
            self.position += 1
            return token["value"]
        if token is None:
            raise PathSyntaxError("下标意外缺失", {"index": -1, "token": ""})
        if token["type"] == "operator" and token["value"] == "-":
            raise PathSyntaxError(
                "路径不允许负下标",
                {"index": token["index"], "token": token["value"]},
            )
        raise PathSyntaxError(
            "下标必须是非负整数常量，得到 {!r}".format(token["value"]),
            {"index": token["index"], "token": token["value"]},
        )

    def _rejectUnexpected(self, token: dict) -> None:
        value = token["value"]
        if value in _ASSIGNMENT_OPERATORS:
            message = "路径不允许赋值"
        elif value in _INCREMENT_OPERATORS:
            message = "路径不允许递增/递减"
        elif value == ",":
            message = "路径不允许逗号表达式"
        elif value == "(":
            message = "路径不允许函数调用"
        elif token["type"] == "identifier":
            message = "路径存在多余标识符（不允许 cast 或函数调用）"
        elif value in _ARITHMETIC_OPERATORS:
            message = "路径不允许运算符"
        elif value == ")":
            message = "括号不匹配"
        else:
            message = "路径存在不允许的 token: {!r}".format(value)
        raise PathSyntaxError(message, {"index": token["index"], "token": value})


def _collectNodesPreorder(node: dict) -> list:
    """前序遍历 AST，返回节点列表（父节点在子节点之前）。"""
    nodes = [node]
    base = node.get("base")
    if isinstance(base, dict):
        nodes.extend(_collectNodesPreorder(base))
    return nodes


def parseRestrictedPath(text: str) -> dict:
    """解析受限变量路径。

    参数：
        text：路径文本，例如 ``scht16t.counter``、``*p->rows[2].value``。

    返回：
        ``{"text": str, "ast": dict, "hasDeref": bool, "nodes": list}``，
        ``nodes`` 为前序节点列表；``hasDeref`` 仅统计 unary ``*`` 节点，
        ``->`` 属隐式解引用，由查询层按 member.arrow 单独识别。

    异常：
        PathSyntaxError：路径为空、含函数调用/赋值/递增/逗号/cast/运算/字符串/
        浮点/负下标/未识别 token 等。
    """
    if not isinstance(text, str):
        raise PathSyntaxError(
            "路径必须是字符串，得到 {}".format(type(text).__name__),
            {"index": 0, "token": str(text)},
        )
    tokens = _tokenizePath(text)
    ast = _RestrictedPathParser(tokens).parse()
    nodes = _collectNodesPreorder(ast)
    return {
        "text": text,
        "ast": ast,
        "hasDeref": any(node["kind"] == "deref" for node in nodes),
        "nodes": nodes,
    }


def _renderNode(node: Any) -> str:
    """把单个受限 AST 节点还原为表达式文本，同时校验节点结构。"""
    if not isinstance(node, dict) or "kind" not in node:
        raise PathSyntaxError("AST 节点无效: {!r}".format(node), {"index": 0, "token": str(node)})
    kind = node["kind"]
    if kind == "identifier":
        name = node.get("name")
        if not isinstance(name, str) or _IDENTIFIER_RE.match(name) is None:
            raise PathSyntaxError("AST 标识符非法: {!r}".format(name), {"index": 0, "token": str(name)})
        return name
    if kind == "member":
        name = node.get("name")
        if not isinstance(name, str) or _IDENTIFIER_RE.match(name) is None:
            raise PathSyntaxError("AST 成员名非法: {!r}".format(name), {"index": 0, "token": str(name)})
        arrow = node.get("arrow")
        if not isinstance(arrow, bool):
            raise PathSyntaxError("member 节点 arrow 必须是 bool", {"index": 0, "token": str(arrow)})
        base = _renderNode(node.get("base"))
        return base + ("->" if arrow else ".") + name
    if kind == "index":
        value = node.get("value")
        if isinstance(value, bool) or not isinstance(value, int) or value < 0:
            raise PathSyntaxError("AST 下标非法: {!r}".format(value), {"index": 0, "token": str(value)})
        return _renderNode(node.get("base")) + "[" + str(value) + "]"
    if kind == "deref":
        return "*" + _renderNode(node.get("base"))
    if kind == "group":
        return "(" + _renderNode(node.get("base")) + ")"
    raise PathSyntaxError("未知 AST 节点类型: {!r}".format(kind), {"index": 0, "token": str(kind)})


def pathToExpression(pathInfo: dict) -> str:
    """由受限 AST 还原规范表达式字符串，供 MI 命令使用。

    参数：
        pathInfo：``parseRestrictedPath`` 的返回值（也接受原始路径字符串）。

    异常：
        PathSyntaxError：AST 缺失或含非法节点（防止任意表达式注入）。
    """
    if isinstance(pathInfo, str):
        return pathToExpression(parseRestrictedPath(pathInfo))
    if not isinstance(pathInfo, dict) or "ast" not in pathInfo:
        raise PathSyntaxError("pathInfo 缺少 ast 字段", {"index": 0, "token": ""})
    return _renderNode(pathInfo["ast"])


# ---------------------------------------------------------------------------
# MI 流解析
# ---------------------------------------------------------------------------


def _parseMiLine(line: str) -> Optional[dict]:
    """解析单条完整 MI 记录行，返回规范化 entry；空行返回 None。

    entry 的 ``type`` 取值：``done``/``error``/``exit``（结果记录）、``exec``
    （``*`` 异步）、``notify``（``=`` 异步）、``status``（``+`` 异步）、
    ``console``/``log``/``target``/``output``（流记录）、``prompt``（``(gdb)``）、
    ``parse_error``（pygdbmi 无法解析的行）。
    """
    raw = line.rstrip("\r\n")
    if not raw.strip():
        return None
    if raw.startswith("+"):
        # pygdbmi 不识别 + 状态记录，改写成 = 记录复用其成熟解析器。
        parsed = parse_response("=" + raw[1:])
        entryType = "status"
    else:
        try:
            parsed = parse_response(raw)
        except Exception:
            return {
                "raw": raw,
                "type": "parse_error",
                "message": None,
                "token": None,
                "payload": None,
                "records": [],
            }
        if parsed["type"] == "result":
            entryType = parsed.get("message")
        elif parsed["type"] == "done":
            # pygdbmi 把 "(gdb)" 提示符解析为 type="done"，与结果记录区分开。
            entryType = "prompt"
        elif raw.startswith("*"):
            entryType = "exec"
        elif raw.startswith("="):
            entryType = "notify"
        else:
            entryType = parsed["type"]
    return {
        "raw": raw,
        "type": entryType,
        "message": parsed.get("message"),
        "token": parsed.get("token"),
        "payload": parsed.get("payload"),
        "records": [],
    }


def parseMiStream(lines: Iterable) -> list:
    """解析多行 MI 输出（元素为按到达顺序的文本分片）。

    记录以换行分隔；同一记录可以跨多个分片（分片行）。输入结束后缓冲区中无换行
    的剩余文本按完整记录解析（EOF 语义）。结果记录（``^done``/``^error``/
    ``^exit``）的 ``records`` 字段携带其之前累积的异步/流记录，便于一次命令对应
    全部输出。

    返回：
        ``[{"raw": str, "type": str, "message": str|None, "token": int|None,
        "payload": Any, "records": list}]``。
    """
    if isinstance(lines, str):
        chunks = [lines]
    else:
        chunks = list(lines)

    entries = []
    pending = []

    def absorb(line: str) -> None:
        entry = _parseMiLine(line)
        if entry is None:
            return
        if entry["type"] in _MI_RESULT_TYPES:
            entry["records"] = list(pending)
            pending.clear()
        else:
            pending.append(entry)
        entries.append(entry)

    buffer = ""
    for chunk in chunks:
        if chunk is None:
            continue
        buffer += str(chunk)
        while "\n" in buffer:
            line, buffer = buffer.split("\n", 1)
            absorb(line)
    if buffer:
        absorb(buffer)
    return entries


# ---------------------------------------------------------------------------
# MI 参数协议编码
# ---------------------------------------------------------------------------

_SIMPLE_ESCAPES = {
    '"': '\\"',
    "\\": "\\\\",
    "\n": "\\n",
    "\r": "\\r",
    "\t": "\\t",
    "\a": "\\a",
    "\b": "\\b",
    "\f": "\\f",
    "\v": "\\v",
}


def miEscape(text: str) -> str:
    """按 MI 参数协议转义文本（C 风格转义，不含外层引号）。"""
    if not isinstance(text, str):
        text = str(text)
    pieces = []
    for char in text:
        escape = _SIMPLE_ESCAPES.get(char)
        if escape is not None:
            pieces.append(escape)
            continue
        code = ord(char)
        if code < 0x20 or code == 0x7F:
            pieces.append("\\%03o" % code)
            continue
        pieces.append(char)
    return "".join(pieces)


def miQuote(text: str) -> str:
    """MI 参数协议编码：C 风格转义并加双引号。"""
    return '"' + miEscape(text) + '"'


# ---------------------------------------------------------------------------
# GDB 会话
# ---------------------------------------------------------------------------

_SAFETY_SETTING_COMMANDS = (
    "-gdb-set auto-load off",
    "-gdb-set auto-load-scripts off",
    "-gdb-set print pretty off",
    "-gdb-set print elements 0",
    "-gdb-set may-call-functions off",
    "-gdb-set may-write-registers off",
    "-gdb-set may-write-memory off",
    "-gdb-set confirm off",
    "-gdb-set pagination off",
    "-gdb-set non-stop off",
)

_CORE_REGISTER_CANDIDATES = (
    ("pc", ("pc",)),
    ("sp", ("sp", "r13")),
    ("lr", ("lr", "r14")),
    ("xpsr", ("xpsr", "cpsr")),
) + tuple(("r%d" % index, ("r%d" % index,)) for index in range(13)) + (
    ("msp", ("msp",)),
    ("psp", ("psp",)),
)

_FLOAT_REGISTER_RE = re.compile(r"^[sd]\d+$")

_ADDRESS_RE = re.compile(r"\s*(0x[0-9a-fA-F']+)")
_SYMBOL_RE = re.compile(r"<([^>]*)>")
_SIZEOF_RE = re.compile(r"\s*(\d+)")

_DEREF_UNSUPPORTED_REASON = (
    "路径包含 unary * 解引用；无法证明 GDB 求值不会读取指针目标数据，"
    "必须由上层逐级分类指针存储后用原生后端读取"
)

_ARROW_UNSUPPORTED_REASON = (
    "路径包含 -> 指针解引用；GDB 求值需读取指针值，"
    "必须由上层逐级分类指针存储后用原生后端读取"
)


def _queryUnsupportedReason(pathInfo: dict) -> Optional[str]:
    """返回路径不适合 GDB 求值的原因（显式/隐式解引用），否则返回 None。"""
    if pathInfo.get("hasDeref"):
        return _DEREF_UNSUPPORTED_REASON
    for node in pathInfo.get("nodes") or []:
        if node.get("kind") == "member" and node.get("arrow"):
            return _ARROW_UNSUPPORTED_REASON
    return None


def _classifyLocationError(message: Any) -> Optional[str]:
    """按 GDB 错误消息分类存储位置：optimized_out / register。"""
    lowered = str(message).lower()
    if "optimized out" in lowered:
        return "optimized_out"
    if "not located in memory" in lowered or "attempt to take address" in lowered:
        return "register"
    return None


class GdbController:
    """拥有一个 GDB/MI2 子进程的受控会话。

    启动时以 ``--nx --nh --interpreter=mi2`` 拉起 GDB，在加载 ELF 之前逐项下发
    安全设置（禁用 auto-load、pretty-printer、函数调用、内存/寄存器写等），不
    支持的设置记录到 ``unsupportedSettings`` 而不中断启动。所有 MI 参数使用
    ``miQuote`` 协议编码。
    """

    def __init__(
        self,
        executable: str,
        elfPath: str,
        host: str = "127.0.0.1",
        port: int = 3333,
        timeoutMs: int = 10000,
        popenFactory: Optional[Callable[..., Any]] = None,
    ):
        self.executable = str(executable)
        self.elfPath = str(elfPath)
        self.host = str(host)
        self.port = int(port)
        self.timeoutMs = int(timeoutMs)
        self.popenFactory = popenFactory if popenFactory is not None else subprocess.Popen
        self.process = None
        self.unsupportedSettings = []
        self._lock = threading.Lock()
        self._queue = None
        self._eof = threading.Event()
        self._tokenCounter = 0
        self._varobjCounter = 0
        self._stderrLines = deque(maxlen=64)
        self._threads = []

    # -- 生命周期 ----------------------------------------------------------

    def start(self) -> None:
        """启动 GDB 子进程，逐项下发安全设置，再以只读方式加载 ELF 符号。"""
        if self.process is not None:
            raise GdbError("gdb_already_started", "GDB 会话已启动")
        argv = [self.executable, "--nx", "--nh", "--quiet", "--interpreter=mi2"]
        try:
            self.process = self.popenFactory(
                argv,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                encoding="utf-8",
                errors="replace",
            )
        except OSError as exc:
            self.process = None
            raise GdbError(
                "gdb_spawn_failed",
                "无法启动 GDB: {}".format(exc),
                {"executable": self.executable},
            )
        self._queue = queue.Queue()
        self._eof.clear()
        self._stderrLines.clear()
        self._threads = [
            threading.Thread(target=self._readStdoutLoop, daemon=True, name="memory-gdb-stdout"),
            threading.Thread(target=self._readStderrLoop, daemon=True, name="memory-gdb-stderr"),
        ]
        for thread in self._threads:
            thread.start()
        self._applySafetySettings()
        self.loadElf()

    def stop(self) -> None:
        """发送 ``-gdb-exit`` 并终止子进程；尽力而为，不长时间阻塞。"""
        process = self.process
        if process is None:
            return
        try:
            self.command("-gdb-exit", timeoutMs=min(self.timeoutMs, 1000))
        except GdbError:
            pass
        except Exception:
            pass
        self.process = None
        try:
            process.terminate()
        except Exception:
            pass
        try:
            process.wait(timeout=1)
        except Exception:
            try:
                process.kill()
            except Exception:
                pass
        for thread in self._threads:
            thread.join(timeout=1)
        self._threads = []

    # -- 后台读取 ----------------------------------------------------------

    def _readStdoutLoop(self) -> None:
        stream = self.process.stdout
        try:
            for line in iter(stream.readline, ""):
                entry = _parseMiLine(line)
                if entry is not None:
                    self._queue.put(entry)
        except Exception:
            pass
        finally:
            self._eof.set()
            self._queue.put(None)

    def _readStderrLoop(self) -> None:
        stream = self.process.stderr
        try:
            for line in iter(stream.readline, ""):
                self._stderrLines.append(line.rstrip("\r\n"))
        except Exception:
            pass

    def _stderrTail(self, limit: int = 8) -> list:
        return list(self._stderrLines)[-limit:]

    # -- 命令通道 ----------------------------------------------------------

    def command(self, miCommand: str, timeoutMs: Optional[int] = None) -> dict:
        """发送一条 MI 命令并返回其结果记录。

        返回 ``{"type","payload","records","raw","token"}``；``^error`` 不抛异常，
        由调用方检查 ``type``。超时抛 ``GdbError("gdb_timeout")``，stdout EOF 抛
        ``GdbError("gdb_eof")``。
        """
        if self.process is None:
            raise GdbError("gdb_not_started", "GDB 会话未启动", {})
        if not isinstance(miCommand, str) or not miCommand.startswith("-"):
            raise GdbError(
                "gdb_invalid_command",
                "非法 MI 命令: {!r}".format(miCommand),
                {"command": str(miCommand)},
            )
        timeout = self.timeoutMs if timeoutMs is None else int(timeoutMs)
        with self._lock:
            self._tokenCounter += 1
            token = self._tokenCounter
            self._writeLine("{}{}".format(token, miCommand))
            deadline = time.monotonic() + timeout / 1000.0
            records = []
            while True:
                if self._eof.is_set() and self._queue.empty():
                    raise self._eofError(miCommand)
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise self._timeoutError(miCommand, timeout)
                try:
                    entry = self._queue.get(timeout=remaining)
                except queue.Empty:
                    if self._eof.is_set():
                        raise self._eofError(miCommand)
                    raise self._timeoutError(miCommand, timeout)
                if entry is None:
                    self._eof.set()
                    raise self._eofError(miCommand)
                if entry.get("type") in _MI_RESULT_TYPES and entry.get("token") == token:
                    return {
                        "type": entry["type"],
                        "payload": entry.get("payload"),
                        "records": records,
                        "raw": entry.get("raw"),
                        "token": token,
                    }
                # 异步/流记录，或此前超时命令迟到的结果记录。
                records.append(entry)

    def _writeLine(self, line: str) -> None:
        try:
            self.process.stdin.write(line + "\n")
            self.process.stdin.flush()
        except (OSError, ValueError) as exc:
            raise GdbError(
                "gdb_io_error",
                "写入 GDB stdin 失败: {}".format(exc),
                {"command": line, "stderr": self._stderrTail()},
            )

    def _timeoutError(self, miCommand: str, timeoutMs: int) -> GdbError:
        return GdbError(
            "gdb_timeout",
            "GDB 命令超时: {}".format(miCommand),
            {"command": miCommand, "timeoutMs": timeoutMs, "stderr": self._stderrTail()},
        )

    def _eofError(self, miCommand: str) -> GdbError:
        return GdbError(
            "gdb_eof",
            "GDB 进程已退出（stdout EOF）",
            {"command": miCommand, "stderr": self._stderrTail()},
        )

    def _checkedCommand(
        self,
        miCommand: str,
        errorCode: str,
        timeoutMs: Optional[int] = None,
    ) -> dict:
        result = self.command(miCommand, timeoutMs=timeoutMs)
        if result["type"] == "error":
            payload = result.get("payload") or {}
            raise GdbError(
                errorCode,
                payload.get("msg") or "GDB 命令执行失败",
                {
                    "miCommand": miCommand,
                    "miCode": payload.get("code"),
                    "miMessage": payload.get("msg"),
                    "stderr": self._stderrTail(),
                },
            )
        return result

    def _applySafetySettings(self) -> None:
        self.unsupportedSettings = []
        for setting in _SAFETY_SETTING_COMMANDS:
            result = self.command(setting)
            if result["type"] != "error":
                continue
            payload = result.get("payload") or {}
            self.unsupportedSettings.append(
                {
                    "command": setting,
                    "code": payload.get("code"),
                    "message": payload.get("msg"),
                }
            )

    # -- ELF 与帧 ----------------------------------------------------------

    def loadElf(self) -> None:
        """用 ``-file-exec-and-symbols`` 只读加载 ELF 符号（不下载到目标）。"""
        if self.process is None:
            raise GdbError("gdb_not_started", "GDB 会话未启动", {})
        self._checkedCommand(
            "-file-exec-and-symbols " + miQuote(self.elfPath),
            "gdb_elf_load_failed",
        )

    def selectFrame(self, frame: Any) -> None:
        """选择栈帧：接受整数帧号或含 ``level`` 的 dict。"""
        if self.process is None:
            raise GdbError("gdb_not_started", "GDB 会话未启动", {})
        level = frame.get("level") if isinstance(frame, dict) else frame
        if isinstance(level, str) and level.isdigit():
            level = int(level)
        if isinstance(level, bool) or not isinstance(level, int) or level < 0:
            raise GdbError(
                "gdb_invalid_frame",
                "非法帧号: {!r}".format(frame),
                {"frame": repr(frame)},
            )
        self._checkedCommand("-stack-select-frame {}".format(level), "gdb_frame_select_failed")

    # -- 受限路径查询 ------------------------------------------------------

    def _resolvePathInfo(self, pathInfo: Any) -> dict:
        if isinstance(pathInfo, str):
            return parseRestrictedPath(pathInfo)
        if isinstance(pathInfo, dict):
            # 先把 AST 还原成表达式并重新解析，确保节点结构合法且表达式受限。
            return parseRestrictedPath(pathToExpression(pathInfo))
        raise PathSyntaxError(
            "非法 pathInfo 类型: {}".format(type(pathInfo).__name__),
            {"index": 0, "token": str(pathInfo)},
        )

    def _unsupportedPath(self, pathInfo: dict, reason: str) -> dict:
        return {
            "status": "unsupported",
            "reason": reason,
            "expression": pathToExpression(pathInfo),
        }

    def _newVarobjName(self) -> str:
        with self._lock:
            self._varobjCounter += 1
            # MI 要求 varobj 名称以字母开头。
            return "mrVar{}".format(self._varobjCounter)

    def _requireStarted(self) -> None:
        if self.process is None:
            raise GdbError("gdb_not_started", "GDB 会话未启动", {})

    def queryType(self, pathInfo: Any) -> dict:
        """查询受限路径的类型元数据（不触发结构体成员/指针目标展开）。

        含 unary ``*`` 或 ``->`` 解引用的路径返回
        ``{"status": "unsupported", "reason": ...}``，不向 GDB 求值。
        """
        info = self._resolvePathInfo(pathInfo)
        reason = _queryUnsupportedReason(info)
        if reason is not None:
            return self._unsupportedPath(info, reason)
        self._requireStarted()
        expression = pathToExpression(info)
        varName = self._newVarobjName()
        create = self._checkedCommand(
            "-var-create {} * {}".format(varName, miQuote(expression)),
            "gdb_query_failed",
        )
        try:
            self.command("-var-delete {}".format(varName))
        except GdbError:
            pass
        payload = create.get("payload") or {}
        numchild = payload.get("numchild")
        if isinstance(numchild, str) and numchild.isdigit():
            numchild = int(numchild)
        return {
            "status": "ok",
            "expression": expression,
            "type": payload.get("type"),
            "numchild": numchild,
            "value": payload.get("value"),
        }

    def _evaluateAddress(self, expression: str) -> dict:
        result = self.command(
            "-data-evaluate-expression " + miQuote("&(" + expression + ")")
        )
        if result["type"] == "error":
            payload = result.get("payload") or {}
            message = payload.get("msg") or ""
            storage = _classifyLocationError(message)
            if storage is not None:
                return {
                    "status": "ok",
                    "expression": expression,
                    "address": None,
                    "storage": storage,
                    "message": message,
                }
            return {
                "status": "error",
                "expression": expression,
                "message": message,
                "miCode": payload.get("code"),
            }
        value = str((result.get("payload") or {}).get("value") or "")
        match = _ADDRESS_RE.match(value)
        if match is None:
            return {
                "status": "error",
                "expression": expression,
                "message": "无法解析地址值: {!r}".format(value),
            }
        symbol = _SYMBOL_RE.search(value)
        return {
            "status": "ok",
            "expression": expression,
            "address": match.group(1).replace("'", ""),
            "storage": "address",
            "symbol": symbol.group(1) if symbol else None,
        }

    def queryAddress(self, pathInfo: Any) -> dict:
        """查询受限路径的左值地址，``storage`` 标注 address/register/optimized_out。

        含 unary ``*`` 或 ``->`` 解引用的路径返回 unsupported，不向 GDB 求值。
        """
        info = self._resolvePathInfo(pathInfo)
        reason = _queryUnsupportedReason(info)
        if reason is not None:
            return self._unsupportedPath(info, reason)
        self._requireStarted()
        return self._evaluateAddress(pathToExpression(info))

    def querySizeof(self, pathInfo: Any) -> dict:
        """查询受限路径对象的字节大小（``sizeof`` 不求值数据）。

        含 unary ``*`` 或 ``->`` 解引用的路径返回 unsupported，不向 GDB 求值。
        """
        info = self._resolvePathInfo(pathInfo)
        reason = _queryUnsupportedReason(info)
        if reason is not None:
            return self._unsupportedPath(info, reason)
        self._requireStarted()
        expression = pathToExpression(info)
        result = self.command(
            "-data-evaluate-expression " + miQuote("sizeof(" + expression + ")")
        )
        if result["type"] == "error":
            payload = result.get("payload") or {}
            return {
                "status": "error",
                "expression": expression,
                "message": payload.get("msg"),
                "miCode": payload.get("code"),
            }
        value = str((result.get("payload") or {}).get("value") or "")
        match = _SIZEOF_RE.match(value)
        if match is None:
            return {
                "status": "error",
                "expression": expression,
                "message": "无法解析 sizeof 值: {!r}".format(value),
            }
        return {"status": "ok", "expression": expression, "sizeof": int(match.group(1))}

    def queryLocation(self, pathInfo: Any) -> dict:
        """查询受限路径的存储位置：地址/寄存器/optimized_out，并附带类型。

        含 unary ``*`` 或 ``->`` 解引用的路径返回 unsupported，不向 GDB 求值。
        """
        info = self._resolvePathInfo(pathInfo)
        reason = _queryUnsupportedReason(info)
        if reason is not None:
            return self._unsupportedPath(info, reason)
        self._requireStarted()
        expression = pathToExpression(info)
        address = self._evaluateAddress(expression)
        location = {"expression": expression, "storage": "unknown"}
        if address.get("status") == "ok":
            location["status"] = "ok"
            location["address"] = address.get("address")
            location["storage"] = address.get("storage") or "unknown"
            if address.get("message"):
                location["message"] = address["message"]
        else:
            location["status"] = "error"
            location["message"] = address.get("message")
            location["miCode"] = address.get("miCode")
        try:
            typeInfo = self.queryType(info)
        except GdbError:
            typeInfo = None
        if typeInfo is not None and typeInfo.get("status") == "ok":
            location["type"] = typeInfo.get("type")
            location["numchild"] = typeInfo.get("numchild")
        return location

    # -- CPU 寄存器 --------------------------------------------------------

    def registerNames(self) -> list:
        """枚举架构实际提供的寄存器名与编号。"""
        self._requireStarted()
        result = self._checkedCommand(
            "-data-list-register-names", "gdb_register_query_failed"
        )
        names = (result.get("payload") or {}).get("register-names") or []
        return [{"name": name, "number": number} for number, name in enumerate(names)]

    def cpuRegisters(self) -> dict:
        """读取 CPU 寄存器（PC/SP/LR/R0-R12/xPSR/MSP/PSP 与可用浮点寄存器）。

        返回 ``{"status","registers","core","float","missing"}``；架构未提供的核心
        寄存器在 ``registers`` 中以 ``status="unsupported"`` 出现并列入 ``missing``。
        """
        self._requireStarted()
        names = self.registerNames()
        nameByNumber = {entry["number"]: entry["name"] for entry in names}
        result = self.command("-data-list-register-values x")
        if result["type"] == "error":
            payload = result.get("payload") or {}
            return {
                "status": "error",
                "registers": [],
                "core": {},
                "float": {},
                "missing": [name for name, _ in _CORE_REGISTER_CANDIDATES],
                "message": payload.get("msg"),
                "miCode": payload.get("code"),
            }
        values = (result.get("payload") or {}).get("register-values") or []
        registers = []
        valueByName = {}
        for item in values:
            try:
                number = int(item.get("number"))
            except (TypeError, ValueError):
                continue
            name = nameByNumber.get(number) or ""
            if not name:
                # 架构保留的空名槽位，不是可用寄存器。
                continue
            value = item.get("value")
            registers.append(
                {
                    "name": name,
                    "number": number,
                    "value": value,
                    "status": "ok" if value is not None else "unsupported",
                }
            )
            valueByName[name.lower()] = value
        core = {}
        missing = []
        for coreName, candidates in _CORE_REGISTER_CANDIDATES:
            value = None
            for candidate in candidates:
                candidateValue = valueByName.get(candidate.lower())
                if candidateValue is not None:
                    value = candidateValue
                    break
            if value is not None:
                core[coreName] = value
            else:
                missing.append(coreName)
                registers.append(
                    {
                        "name": coreName,
                        "number": None,
                        "value": None,
                        "status": "unsupported",
                    }
                )
        floatRegisters = {
            name: value
            for name, value in valueByName.items()
            if _FLOAT_REGISTER_RE.match(name) is not None
        }
        return {
            "status": "ok" if not missing else "partial",
            "registers": registers,
            "core": core,
            "float": floatRegisters,
            "missing": missing,
        }

# ==========================================================================
# 合并段：memory_pyocd
# ==========================================================================




LOG = logging.getLogger("memory_pyocd")


def _stateName(state) -> str:
    name = getattr(state, "name", None)
    if isinstance(name, str):
        return name.lower()
    return "unknown"


def _buildControlledServer(session, regions):
    """Create a GDBServer subclass with a read-only, non-resuming contract."""
    from pyocd.gdbserver.gdbserver import GDBServer
    from pyocd.core.target import Target

    class ControlledGdbServer(GDBServer):
        def __init__(self, sess, core=None, regionList=None):
            self._savedVectorCatch = None
            self._regionList = list(regionList or [])
            target = sess.board.target if core is None else sess.board.target.cores[core]
            try:
                self._savedVectorCatch = target.get_vector_catch()
            except Exception:  # noqa: BLE001 - best effort preservation
                self._savedVectorCatch = None
            super().__init__(sess, core)
            try:
                if self._savedVectorCatch is not None:
                    target.set_vector_catch(self._savedVectorCatch)
            except Exception:  # noqa: BLE001
                pass

        # -- pyOCD 0.44.1 workarounds --------------------------------------
        def _init_remote_commands(self):
            # 上游 GDBServer 把命令上下文的 selected_core 设为 SoC 顶层对象，
            # 而 set_context_defaults() 会取 .ap；单核 STM32H743 顶层对象没有
            # 该属性，导致构造期 AttributeError。临时补上该属性让上游初始化
            # 通过，然后移除并把上下文的 selected_core 修正为真正的核心。
            realCore = getattr(self.target, "selected_core", None)
            patched = False
            if realCore is not None and hasattr(realCore, "ap") and not hasattr(self.target, "ap"):
                self.target.ap = realCore.ap
                patched = True
            try:
                super()._init_remote_commands()
            finally:
                if patched:
                    try:
                        del self.target.ap
                    except AttributeError:  # noqa: BLE001
                        pass
                try:
                    context = getattr(self, "_command_context", None)
                    if context is not None and realCore is not None and hasattr(realCore, "ap"):
                        context.selected_core = realCore
                except Exception:  # noqa: BLE001
                    pass

        # -- detach bookkeeping without implicit resume --------------------
        def notify_client_detached(self, client):
            with self.client_sessions_lock:
                client.is_attached_to_target = False
                if client is getattr(self, "_semihosting_client", None):
                    self._semihosting_client = None
                if client in self.client_sessions and not client.is_socket_connected:
                    try:
                        self.client_sessions.remove(client)
                    except ValueError:
                        pass
                if not any(c.is_attached_to_target for c in self.client_sessions):
                    self.thread_provider = None
                    self.did_init_thread_providers = False
                    self.first_run_after_reset_or_flash = True
                    try:
                        self.is_target_running = self.target.get_state() == Target.State.RUNNING
                    except Exception:  # noqa: BLE001
                        pass
            # Deliberately do not resume; the worker owns state restoration.

        # -- read-only memory ------------------------------------------------
        def _isReadable(self, address: int, length: int) -> bool:
            end = address + length
            for region in self._regionList:
                if region["start"] <= address and end <= region["start"] + region["size"]:
                    return True
            return False

        def get_memory(self, client, data):
            try:
                split = data.split(b",")
                address = int(split[0], 16)
                length = int(split[1].split(b"#")[0], 16)
            except (ValueError, IndexError):
                return self.create_rsp_packet(b"E01")
            if not self._isReadable(address, length):
                return self.create_rsp_packet(b"E01")
            return super().get_memory(client, data)

        def write_memory(self, client, data):
            return self.create_rsp_packet(b"E01")

        def write_memory_hex(self, client, data):
            return self.create_rsp_packet(b"E01")

        def breakpoint(self, client, data):
            return self.create_rsp_packet(b"E01")

        def restoreVectorCatch(self):
            try:
                if self._savedVectorCatch is not None:
                    self.target.set_vector_catch(self._savedVectorCatch)
            except Exception:  # noqa: BLE001
                pass

    return ControlledGdbServer(session, None, regions)


class Worker:
    def __init__(self) -> None:
        self.session = None
        self.server = None
        self.savedVectorCatch = None
        self.regions: list[dict] = []
        self.attachEffects: list[dict] = []
        self.lock = threading.RLock()

    # -- helpers -----------------------------------------------------------

    def _state(self) -> dict:
        if self.session is None:
            return {"state": "unknown", "raw": None}
        target = self.session.target
        state = target.get_state()
        return {"state": _stateName(state), "raw": str(state)}

    def _checkSession(self):
        if self.session is None:
            raise RuntimeError("pyOCD session 未打开")

    # -- operations --------------------------------------------------------

    def open(self, config: dict) -> dict:
        from pyocd.core.helpers import ConnectHelper

        targetName = config.get("target") or "stm32h743xx"
        options = {
            "gdbserver_port": int(config.get("gdbPort") or 3333),
            "serve_local_only": True,
            "persist": True,
            "frequency": int(config.get("frequency") or 1000000),
            "connect_mode": config.get("connectMode") or "attach",
            "resume_on_disconnect": False,
            # pyOCD 的 GDBServer 会把 session 的 vector_catch 解析成掩码并写入目标，
            # "preserve" 不是合法掩码字符串。真正需要保留的是连接前的现场值，
            # 由 ControlledGdbServer 在构造前后 save/restore；这里仅给一个合法基线。
            "vector_catch": "none",
            "enable_software_breakpoints": False,
        }
        probeType = config.get("probeType")
        options["probe_type"] = probeType
        session = ConnectHelper.session_with_chosen_probe(
            unique_id=config.get("uid"),
            target_override=targetName,
            options=options,
            blocking=True,
            return_first=not config.get("uid"),
        )
        if session is None:
            raise RuntimeError("未找到可用的调试探针")
        self.regions = list(config.get("regions") or [])
        session.open()
        self.session = session
        state = self._state()
        self.attachEffects = [
            {"effect": "pyocd-attach", "detail": "connect_mode=attach，打开探针后立即捕获状态"},
            {"effect": "vector-catch", "detail": "GDBServer 创建前保存 vector-catch，关闭时恢复"},
            {"effect": "debug-clocks", "detail": "pyOCD 打开调试时钟，关闭时由 Session 释放"},
            {"effect": "gdb-server", "detail": f"受控 GDB server 监听 127.0.0.1:{options['gdbserver_port']}"},
        ]
        return {
            "state": state["state"],
            "raw": state["raw"],
            "gdbPort": options["gdbserver_port"],
            "attachEffects": self.attachEffects,
            "version": _pyocdVersion(),
        }

    def state(self) -> dict:
        return self._state()

    def halt(self) -> dict:
        self._checkSession()
        self.session.target.halt()
        return self._state()

    def resume(self) -> dict:
        self._checkSession()
        self.session.target.resume()
        return self._state()

    def read(self, address: str, width: int, count: int) -> dict:
        self._checkSession()
        if width not in (8, 16, 32):
            raise ValueError(f"不支持的原生读取宽度: {width}")
        addressValue = int(address, 0)
        # pyOCD 0.44.1 的 read_memory(addr, transfer_size) 只读取单个值，
        # 没有 count 参数；按原生宽度逐次读取，保持与 OpenOCD 后端相同的
        # transfers 语义，并避免 block8 把 32 位 MMIO 拆成字节访问。
        values = [
            int(self.session.target.read_memory(addressValue + index * (width // 8), transfer_size=width))
            for index in range(count)
        ]
        return {
            "values": values,
            "transfers": count,
            "requestedWidth": width,
            "backendPrimitive": "pyocd.read_memory",
        }

    def startGdbServer(self) -> dict:
        self._checkSession()
        if self.server is not None:
            return {"gdbPort": self.server.port}
        self.server = _buildControlledServer(self.session, self.regions)
        self.server.start()
        return {"gdbPort": self.server.port}

    def close(self) -> dict:
        state = self._state()
        if self.server is not None:
            try:
                self.server.restoreVectorCatch()
            except Exception:  # noqa: BLE001
                pass
            try:
                self.server.stop(wait=True)
            except TypeError:
                self.server.stop()
            except Exception:  # noqa: BLE001
                pass
            self.server = None
        if self.session is not None:
            try:
                self.session.close()
            except Exception:  # noqa: BLE001
                pass
            self.session = None
        return {"state": state["state"], "raw": state["raw"]}


def _pyocdVersion() -> str:
    try:
        import pyocd

        return getattr(pyocd, "__version__", "unknown")
    except Exception:  # noqa: BLE001
        return "unknown"


def _dispatch(worker: Worker, request: dict) -> dict:
    op = request.get("op")
    if op == "open":
        return worker.open(request.get("config") or {})
    if op == "state":
        return worker.state()
    if op == "halt":
        return worker.halt()
    if op == "resume":
        return worker.resume()
    if op == "read":
        return worker.read(request["address"], int(request["width"]), int(request["count"]))
    if op == "gdbEndpoint":
        return worker.startGdbServer()
    if op == "attachEffects":
        return {"attachEffects": worker.attachEffects}
    if op == "close":
        return worker.close()
    raise ValueError(f"未知操作: {op}")


def pyocdWorkerMain() -> int:
    logging.basicConfig(stream=sys.stderr, level=logging.WARNING)
    worker = Worker()
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        requestId = None
        try:
            request = json.loads(line)
            requestId = request.get("id")
            payload = _dispatch(worker, request)
            response = {"id": requestId, "ok": True}
            response.update(payload)
        except Exception as exc:  # noqa: BLE001 - report every failure to the client
            LOG.debug("worker error: %s", traceback.format_exc())
            response = {
                "id": requestId,
                "ok": False,
                "error": {
                    "code": getattr(exc, "code", "worker_error"),
                    "message": str(exc),
                    "details": {"type": type(exc).__name__},
                },
            }
        sys.stdout.write(json.dumps(response, ensure_ascii=False) + "\n")
        sys.stdout.flush()
    try:
        worker.close()
    except Exception:  # noqa: BLE001
        pass
    return 0

# ==========================================================================
# 合并段：memory_target
# ==========================================================================





SCRIPT_DIR = Path(__file__).resolve().parent
WORKER_PATH = SCRIPT_DIR / "memory_pyocd.py"

OPENOCD_TCL_END = b"\x1a"
_IAC_SEQUENCE = re.compile(rb"\xff[\xfb-\xfe].")


def _cleanTelnet(raw: bytes) -> str:
    """去掉 telnet IAC 协商、NUL、CR 与退格，得到可读文本。"""
    data = _IAC_SEQUENCE.sub(b"", raw)
    text = data.decode("utf-8", "replace").replace("\x00", "")
    out: list[str] = []
    for char in text:
        if char == "\x08":
            if out:
                out.pop()
        elif char != "\r":
            out.append(char)
    return "".join(out)


def _telnetComplete(text: str) -> bool:
    """telnet 交互提示符是 ``> ``；出现即表示当前命令已执行完毕。"""
    return text.rstrip().endswith(">")


_OPENOCD_LOG_LINE = re.compile(
    r"^(?:Info|Warn|Error|Debug|User)\s*:|^(?:accepting|dropped)\s+'?[a-z]*'?\s*connection"
)


def _telnetPayload(text: str, command: str) -> str:
    """去掉命令回显、异步日志行与尾部提示符，仅保留结果正文。"""
    lines = text.split("\n")
    if lines and command.strip() and command.strip() in lines[0]:
        lines = lines[1:]
    lines = [line for line in lines if not _OPENOCD_LOG_LINE.match(line.strip())]
    while lines and lines[-1].strip() in (">", ""):
        lines.pop()
    return "\n".join(lines).strip()


CONSISTENCY = "core_halted_non_atomic"
CONSISTENCY_RUNNING = "core_running_non_atomic"
CACHE_COHERENCE = "unknown"

#: 运行中读取失败的排查提示（16:40 实测 AXI/D2 SRAM 亦可读，此提示仅作会话异常兜底）。
RUNNING_READ_HINT = (
    "运行中读取失败：请检查探针会话状态；也可把监控变量放入 DTCM（不经 D-cache）"
    "或改用 haltMode=perSample"
)


def _readConsistency(session) -> str:
    """按本次会话的读取模式披露一致性口径。"""
    return CONSISTENCY_RUNNING if getattr(session, "readMode", "halt") == "running" else CONSISTENCY


class TargetError(Exception):
    """Backend/session error with stable code, message and details."""

    def __init__(self, code: str, message: str, details: dict | None = None):
        super().__init__(message)
        self.code = code
        self.message = message
        self.details = details or {}

    def toDict(self) -> dict:
        record: dict[str, Any] = {"code": self.code, "message": self.message}
        if self.details:
            record["details"] = self.details
        return record


# ---------------------------------------------------------------------------
# Port and process helpers
# ---------------------------------------------------------------------------


def _portInUse(host: str, port: int, timeout: float = 0.2) -> bool:
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.settimeout(timeout)
    try:
        return sock.connect_ex((host, port)) == 0
    finally:
        sock.close()


def _precheckPorts(config: dict) -> None:
    host = "127.0.0.1"
    backend = config["connection"]["backend"]
    ports: list[tuple[str, int]] = []
    if backend == "openocd":
        ports.append(("tclPort", config["backends"]["openocd"]["tclPort"]))
    ports.append(("gdb.port", config["gdb"]["port"]))
    for label, port in ports:
        if _portInUse(host, port):
            raise TargetError(
                "port_in_use",
                f"端口 {port}（{label}）已被占用，拒绝接管外部进程",
                {"port": port, "field": label},
            )


def _resolveConfigFile(value: str, searchPaths: list[str], executable: str) -> str:
    candidate = Path(value)
    if candidate.is_absolute():
        return str(candidate)
    for base in searchPaths:
        probe = Path(base) / value
        if probe.exists():
            return str(probe)
    toolDir = Path(executable).resolve().parent
    for guess in (toolDir.parent / "share" / "openocd" / "scripts", toolDir / "scripts"):
        probe = guess / value
        if probe.exists():
            return str(probe)
    return value


# ---------------------------------------------------------------------------
# TargetSession interface
# ---------------------------------------------------------------------------


class TargetSession:
    backend = ""

    def open(self, config: dict, image=None) -> None:  # pragma: no cover - interface
        raise NotImplementedError

    def getState(self) -> dict:  # pragma: no cover - interface
        raise NotImplementedError

    def initialState(self) -> dict:
        """连接前的目标状态估计；默认即当前状态。"""
        return self.getState()

    def halt(self, timeoutMs: int = 5000) -> None:  # pragma: no cover - interface
        raise NotImplementedError

    def resume(self) -> None:  # pragma: no cover - interface
        raise NotImplementedError

    def readMemory(self, address: int, widthBits: int, count: int) -> dict:  # pragma: no cover
        raise NotImplementedError

    def gdbEndpoint(self) -> dict:  # pragma: no cover - interface
        raise NotImplementedError

    def ensureGdbServer(self) -> None:  # pragma: no cover - interface
        """确保 GDB server 已启动；OpenOCD 在 init 时已启动，pyOCD 需显式创建。"""
        return None

    def attachEffects(self) -> list:  # pragma: no cover - interface
        raise NotImplementedError

    def close(self) -> None:  # pragma: no cover - interface
        raise NotImplementedError


# ---------------------------------------------------------------------------
# OpenOCD backend
# ---------------------------------------------------------------------------


class OpenOcdSession(TargetSession):
    backend = "openocd"

    def __init__(self) -> None:
        self.config: dict | None = None
        self.process: subprocess.Popen | None = None
        self.socket: socket.socket | None = None
        self.host = "127.0.0.1"
        self.tclPort = 0
        self.telnetPort = 0
        self.gdbPort = 0
        self.channel = "tcl"
        self.targetName = ""
        self.assumeRunningAfterInit = True
        self.initHalted = False
        self._effects: list[dict] = []
        self._stderrTail: list[str] = []

    # -- lifecycle ---------------------------------------------------------

    def _buildArgv(self, config: dict) -> list[str]:
        backend = config["backends"]["openocd"]
        adapter = config["connection"]["adapter"]
        probe = config["probes"][adapter]
        executable = backend["executable"]
        interface = _resolveConfigFile(backend["interfaceConfigs"][adapter], backend["searchPaths"], executable)
        target = _resolveConfigFile(backend["targetConfig"], backend["searchPaths"], executable)
        argv = [executable, "-f", interface]
        argv += ["-c", f"adapter speed {probe['speedHz'] // 1000}"]
        if probe.get("uid"):
            argv += ["-c", f"adapter serial {probe['uid']}"]
        argv += ["-f", target]
        argv += ["-c", f"tcl port {backend['tclPort']}"]
        argv += ["-c", f"telnet port {backend.get('telnetPort', 4444)}"]
        argv += ["-c", f"gdb port {config['gdb']['port']}"]
        argv += ["-c", "init"]
        return argv

    def open(self, config: dict, image=None) -> None:
        self.config = config
        backend = config["backends"]["openocd"]
        self.tclPort = backend["tclPort"]
        self.telnetPort = int(backend.get("telnetPort", 4444))
        self.gdbPort = config["gdb"]["port"]
        self.assumeRunningAfterInit = bool(backend.get("assumeRunningAfterInit", True))
        argv = self._buildArgv(config)
        self._effects = [
            {"effect": "openocd-init", "detail": "执行 OpenOCD init/examine，vendor cfg 会配置 DBGMCU 与调试基础设施"},
            {"effect": "gdb-server", "detail": f"GDB server 监听 127.0.0.1:{self.gdbPort}"},
            {"effect": "vector-catch", "detail": "GDB attach 可能改变 vector-catch 行为，由会话恢复"},
        ]
        try:
            self.process = subprocess.Popen(
                argv,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                bufsize=1,
            )
        except OSError as exc:
            raise TargetError("tool_unavailable", f"无法启动 OpenOCD: {exc}", {"argv": argv}) from exc
        self._startLogDrain()
        self._establishChannel(config["session"]["startupTimeoutMs"])
        if self.channel == "telnet":
            self._effects.append(
                {
                    "effect": "tcl-rpc-fallback",
                    "detail": f"Tcl RPC 端口 {self.tclPort} 无响应（该 OpenOCD 构建缺陷），改用 telnet 端口 {self.telnetPort}",
                }
            )
        self._configureGdbEvents()
        # OpenOCD 的 init/examine 会把目标 halt，无法在连上之前获知真实前态；
        # 记录该事实，供 initialState() 按配置解释。缓存避免 halt 后重算。
        attached = self.getState()
        self.initHalted = attached["state"] == "halted"
        if self.assumeRunningAfterInit and self.initHalted:
            self._initialState = {
                "state": "running",
                "raw": attached.get("raw"),
                "assumed": True,
                "reason": "openocd_init_halts_target",
            }
        else:
            self._initialState = attached

    def initialState(self) -> dict:
        return getattr(self, "_initialState", None) or self.getState()

    def _startLogDrain(self) -> None:
        def drain(stream, sink):
            if stream is None:
                return
            for line in stream:
                sink.append(line.rstrip())
                if len(sink) > 40:
                    del sink[0]

        self._stdoutTail: list[str] = []
        threading.Thread(target=drain, args=(self.process.stdout, self._stdoutTail), daemon=True).start()
        threading.Thread(target=drain, args=(self.process.stderr, self._stderrTail), daemon=True).start()

    def _establishChannel(self, timeoutMs: int) -> None:
        """优先使用 Tcl RPC 端口；该构建无响应时退回 telnet 端口。"""
        deadline = time.monotonic() + timeoutMs / 1000.0
        lastError: Exception | None = None
        # 1. 等 Tcl 端口可连接，并探测一条真实命令是否回显。
        while time.monotonic() < deadline:
            if self.process is not None and self.process.poll() is not None:
                detail = "; ".join((self._stderrTail or self._stdoutTail)[-5:])
                raise TargetError("backend_unavailable", f"OpenOCD 启动后退出: {detail}")
            try:
                sock = socket.create_connection((self.host, self.tclPort), timeout=0.3)
            except OSError as exc:
                lastError = exc
                time.sleep(0.05)
                continue
            if self._probeTcl(sock, min(1500, max(300, timeoutMs // 4))):
                sock.settimeout(self.config["session"]["commandTimeoutMs"] / 1000.0)
                self.socket = sock
                self.channel = "tcl"
                return
            try:
                sock.close()
            except OSError:
                pass
            break
        # 2. Tcl RPC 不可用，退回 telnet 端口。
        telnetDeadline = time.monotonic() + timeoutMs / 1000.0
        while time.monotonic() < telnetDeadline:
            if self.process is not None and self.process.poll() is not None:
                detail = "; ".join((self._stderrTail or self._stdoutTail)[-5:])
                raise TargetError("backend_unavailable", f"OpenOCD 启动后退出: {detail}")
            try:
                sock = socket.create_connection((self.host, self.telnetPort), timeout=0.3)
                sock.settimeout(self.config["session"]["commandTimeoutMs"] / 1000.0)
                self.socket = sock
                self.channel = "telnet"
                self._telnetDrain(0.3)
                self.targetName = self._telnetResolveTarget()
                return
            except OSError as exc:
                lastError = exc
                time.sleep(0.05)
        raise TargetError(
            "backend_unavailable",
            f"OpenOCD Tcl 端口 {self.tclPort} 与 telnet 端口 {self.telnetPort} 均未就绪: {lastError}",
        )

    def _probeTcl(self, sock: socket.socket, timeoutMs: int) -> bool:
        marker = "__memory_reader_probe__"
        try:
            sock.sendall(f"echo {marker}\n".encode("utf-8"))
        except OSError:
            return False
        chunks = bytearray()
        deadline = time.monotonic() + timeoutMs / 1000.0
        while time.monotonic() < deadline:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            try:
                sock.settimeout(min(0.25, remaining))
                chunk = sock.recv(4096)
            except socket.timeout:
                continue
            except OSError:
                return False
            if not chunk:
                return False
            chunks.extend(chunk)
            if marker.encode("utf-8") in chunks:
                return True
        return False

    # -- telnet channel (fallback) ----------------------------------------

    def _telnetDrain(self, seconds: float) -> None:
        """丢弃连接初始的 IAC 协商与 banner。"""
        if self.socket is None:
            return
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            self.socket.settimeout(0.05)
            try:
                if not self.socket.recv(4096):
                    return
            except (socket.timeout, OSError):
                return

    def _telnetFlush(self) -> None:
        """清掉通道里尚未读走的异步日志，避免污染下一条命令的响应。"""
        if self.socket is None:
            return
        try:
            previous = self.socket.gettimeout()
        except OSError:
            return
        try:
            self.socket.settimeout(0)
            while True:
                try:
                    if not self.socket.recv(4096):
                        return
                except (BlockingIOError, InterruptedError):
                    return
                except (socket.timeout, OSError):
                    return
        finally:
            try:
                self.socket.settimeout(previous)
            except OSError:
                pass

    def _telnetExec(self, command: str, timeoutMs: int | None = None) -> str:
        """执行一条 telnet（Jim Tcl）命令，返回去掉回显与提示符的正文。"""
        if self.socket is None:
            raise TargetError("backend_unavailable", "OpenOCD telnet 通道未建立")
        self._telnetFlush()
        timeout = (self.config["session"]["commandTimeoutMs"] if timeoutMs is None else timeoutMs) / 1000.0
        try:
            self.socket.sendall(command.encode("utf-8") + b"\n")
        except OSError as exc:
            raise TargetError("backend_unavailable", f"telnet 通道写入失败: {exc}") from exc
        chunks = bytearray()
        deadline = time.monotonic() + timeout
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TargetError("backend_timeout", f"telnet 命令超时: {command}")
            self.socket.settimeout(min(0.25, remaining))
            try:
                chunk = self.socket.recv(4096)
            except socket.timeout:
                if _telnetComplete(_cleanTelnet(chunks)):
                    break
                continue
            except ConnectionResetError as exc:
                raise TargetError("backend_eof", f"OpenOCD telnet 通道被重置: {command}") from exc
            except OSError as exc:
                raise TargetError("backend_eof", f"OpenOCD telnet 通道读写失败: {exc}") from exc
            if not chunk:
                raise TargetError("backend_eof", "OpenOCD telnet 通道已关闭")
            chunks.extend(chunk)
            if _telnetComplete(_cleanTelnet(chunks)):
                break
        text = _cleanTelnet(chunks)
        return _telnetPayload(text, command)

    def _telnetResolveTarget(self) -> str:
        text = self._telnetExec("targets")
        match = re.search(r"(\S+)\s+cortex_m\b", text)
        if match:
            return match.group(1)
        match = re.search(r"^\s*\d+\*?\s+(\S+)", text, re.MULTILINE)
        return match.group(1) if match else "stm32h7x.cpu0"

    def _configureGdbEvents(self) -> None:
        try:
            names = self._telnetExec("targets") if self.channel == "telnet" else self._tcl("target names")
        except TargetError:
            return
        if self.channel == "telnet":
            targets = re.findall(r"(\S+)\s+(?:cortex_m|mem_ap)\b", names)
        else:
            targets = names.split()
        for name in targets:
            for event in ("gdb-attach", "gdb-detach", "gdb-end"):
                try:
                    if self.channel == "telnet":
                        self._telnetExec(f"{name} configure -event {event} {{ }}")
                    else:
                        self._tcl(f"{name} configure -event {event} {{ }}")
                except TargetError:
                    pass

    # -- Tcl RPC -----------------------------------------------------------

    def _tcl(self, command: str) -> str:
        if self.socket is None:
            raise TargetError("backend_unavailable", "OpenOCD Tcl 通道未建立")
        try:
            self.socket.sendall(command.encode("utf-8") + b"\n")
        except OSError as exc:
            raise TargetError("backend_unavailable", f"Tcl 通道写入失败: {exc}") from exc
        chunks = bytearray()
        try:
            while True:
                chunk = self.socket.recv(4096)
                if not chunk:
                    raise TargetError("backend_eof", "OpenOCD Tcl 通道已关闭")
                chunks.extend(chunk)
                if chunks.endswith(OPENOCD_TCL_END):
                    break
        except socket.timeout as exc:
            raise TargetError("backend_timeout", f"Tcl 命令超时: {command}") from exc
        text = bytes(chunks[:-1]).decode("utf-8", "replace")
        if text.startswith("-"):
            raise TargetError("openocd_command_failed", text[1:].strip(), {"command": command})
        return text

    # -- state / memory ----------------------------------------------------

    def _command(self, command: str) -> str:
        return self._telnetExec(command) if self.channel == "telnet" else self._tcl(command)

    def getState(self) -> dict:
        try:
            if self.channel == "telnet":
                # telnet console 会混入异步日志；直接扫描状态关键字更稳。
                payload = self._telnetExec(f"{self.targetName} curstate")
                tokens = payload.split()
                raw = next((item for item in tokens if item in ("halted", "running", "reset")), "")
            else:
                raw = self._tcl("curstate").strip()
        except TargetError:
            return {"state": "unknown", "raw": None}
        if raw == "halted":
            return {"state": "halted", "raw": raw}
        if raw == "running":
            return {"state": "running", "raw": raw}
        if raw == "reset":
            return {"state": "reset", "raw": raw}
        return {"state": "unknown", "raw": raw or None}

    def halt(self, timeoutMs: int = 5000) -> None:
        self._command("halt")
        deadline = time.monotonic() + timeoutMs / 1000.0
        while time.monotonic() < deadline:
            if self.getState()["state"] == "halted":
                return
            time.sleep(0.02)
        raise TargetError("halt_failed", "halt 后未能确认目标进入 halted")

    def resume(self) -> None:
        self._command("resume")

    def readMemory(self, address: int, widthBits: int, count: int) -> dict:
        if widthBits not in (8, 16, 32):
            raise TargetError("width_unsupported", f"OpenOCD 原生读取不支持 {widthBits} 位宽度")
        if self.channel == "telnet":
            return self._telnetReadMemory(address, widthBits, count)
        text = self._tcl(f"read_memory 0x{address:08x} {widthBits} {count}")
        tokens = text.replace("{", " ").replace("}", " ").split()
        try:
            values = [int(token, 0) for token in tokens]
        except ValueError as exc:
            raise TargetError("backend_bad_response", f"无法解析 read_memory 响应: {text!r}") from exc
        if len(values) != count:
            raise TargetError(
                "read_unavailable",
                f"read_memory 在 0x{address:08X} 返回 {len(values)} 项，期望 {count}；"
                "该地址可能不可读，或目标芯片与 ELF/链接脚本布局不匹配",
                {"address": hex(address), "widthBits": widthBits, "count": count, "response": text},
            )
        return {
            "values": values,
            "transfers": count,
            "requestedWidth": widthBits,
            "backendPrimitive": "openocd.read_memory",
        }

    def _telnetReadMemory(self, address: int, widthBits: int, count: int) -> dict:
        verb = {8: "mdb", 16: "mdh", 32: "mdw"}[widthBits]
        text = self._telnetExec(f"{verb} 0x{address:08x} {count}")
        values: list[int] = []
        for line in text.splitlines():
            match = re.match(r"\s*0x[0-9a-fA-F]+:\s*(.*)$", line)
            if not match:
                continue
            for token in match.group(1).split():
                if re.fullmatch(r"[0-9a-fA-F]+", token):
                    values.append(int(token, 16))
        if len(values) != count:
            raise TargetError(
                "read_unavailable",
                f"{verb} 在 0x{address:08X} 返回 {len(values)} 项，期望 {count}；"
                "该地址可能不可读，或目标芯片与 ELF/链接脚本布局不匹配",
                {"address": hex(address), "widthBits": widthBits, "count": count, "response": text},
            )
        return {
            "values": values,
            "transfers": count,
            "requestedWidth": widthBits,
            "backendPrimitive": f"openocd.telnet.{verb}",
        }

    def gdbEndpoint(self) -> dict:
        return {"host": self.host, "port": self.gdbPort}

    def ensureGdbServer(self) -> None:
        return None

    def attachEffects(self) -> list:
        return list(self._effects)

    def close(self) -> None:
        if self.socket is not None:
            try:
                self._command("shutdown")
            except TargetError:
                pass
            try:
                self.socket.close()
            except OSError:
                pass
            self.socket = None
        if self.process is not None:
            try:
                self.process.wait(timeout=2.0)
            except subprocess.TimeoutExpired:
                self.process.terminate()
                try:
                    self.process.wait(timeout=2.0)
                except subprocess.TimeoutExpired:
                    self.process.kill()
            self.process = None


# ---------------------------------------------------------------------------
# pyOCD backend (worker client)
# ---------------------------------------------------------------------------


class PyocdSession(TargetSession):
    backend = "pyocd"

    def __init__(self) -> None:
        self.config: dict | None = None
        self.process: subprocess.Popen | None = None
        self._responses: queue.Queue = queue.Queue()
        self._nextId = 1
        self._effects: list[dict] = []
        self._port = 0

    def open(self, config: dict, image=None) -> None:
        self.config = config
        python = config["backends"]["pyocd"]["pythonExecutable"] or sys.executable

        availability = checkPyocdAvailability(config)
        if not availability.get("available"):
            raise TargetError(
                "tool_unavailable",
                f"所选解释器无法导入 pyOCD: {availability.get('error')}",
                {"python": python},
            )
        adapter = config["connection"]["adapter"]
        probe = config["probes"][adapter]
        backend = config["backends"]["pyocd"]
        try:
            self.process = subprocess.Popen(
                [python, str(WORKER_PATH)],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                bufsize=1,
            )
        except OSError as exc:
            raise TargetError("tool_unavailable", f"无法启动 pyOCD worker: {exc}", {"python": python}) from exc
        threading.Thread(target=self._readLoop, daemon=True).start()
        threading.Thread(target=self._drainStderr, daemon=True).start()
        response = self._rpc(
            "open",
            timeoutMs=config["session"]["startupTimeoutMs"],
            config={
                "target": backend["target"],
                "probeType": backend["probeTypes"][adapter],
                "uid": probe.get("uid"),
                "frequency": probe["speedHz"],
                "connectMode": backend["connectMode"],
                "resumeOnDisconnect": backend["resumeOnDisconnect"],
                "gdbPort": config["gdb"]["port"],
                "regions": _readableRegions(config, image),
            },
        )
        self._port = int(response.get("gdbPort") or config["gdb"]["port"])
        self._effects = response.get("attachEffects") or []
        self._state = response.get("state")
        # 连接后立即缓存初始状态，避免读取期 halt 后再被当成“连接前状态”。
        self._initialState = self.getState()

    def initialState(self) -> dict:
        return getattr(self, "_initialState", None) or self.getState()

    def _drainStderr(self) -> None:
        assert self.process is not None and self.process.stderr is not None
        for _line in self.process.stderr:
            pass

    def _readLoop(self) -> None:
        assert self.process is not None and self.process.stdout is not None
        for line in self.process.stdout:
            line = line.strip()
            if not line:
                continue
            try:
                self._responses.put(json.loads(line))
            except json.JSONDecodeError:
                self._effects.append({"effect": "worker-log", "detail": line[:200]})

    def _rpc(self, op: str, timeoutMs: int = 10000, **params) -> dict:
        if self.process is None or self.process.stdin is None:
            raise TargetError("backend_unavailable", "pyOCD worker 未启动")
        requestId = self._nextId
        self._nextId += 1
        payload = {"id": requestId, "op": op}
        payload.update(params)
        try:
            self.process.stdin.write(json.dumps(payload, ensure_ascii=False) + "\n")
            self.process.stdin.flush()
        except OSError as exc:
            raise TargetError("backend_unavailable", f"worker 写入失败: {exc}") from exc
        try:
            response = self._responses.get(timeout=timeoutMs / 1000.0)
        except queue.Empty as exc:
            raise TargetError("backend_timeout", f"pyOCD worker 响应超时: {op}") from exc
        if not response.get("ok"):
            error = response.get("error") or {}
            raise TargetError(error.get("code", "worker_error"), error.get("message", "worker 返回错误"), error.get("details"))
        return response

    def getState(self) -> dict:
        response = self._rpc("state", timeoutMs=self.config["session"]["commandTimeoutMs"])
        return {"state": response.get("state", "unknown"), "raw": response.get("raw")}

    def halt(self, timeoutMs: int = 5000) -> None:
        self._rpc("halt", timeoutMs=timeoutMs)
        if self.getState()["state"] != "halted":
            raise TargetError("halt_failed", "pyOCD halt 后未能确认 halted")

    def resume(self) -> None:
        self._rpc("resume", timeoutMs=self.config["session"]["commandTimeoutMs"])

    def readMemory(self, address: int, widthBits: int, count: int) -> dict:
        response = self._rpc(
            "read",
            timeoutMs=self.config["session"]["commandTimeoutMs"],
            address=f"0x{address:08x}",
            width=widthBits,
            count=count,
        )
        return {
            "values": response.get("values", []),
            "transfers": response.get("transfers", count),
            "requestedWidth": widthBits,
            "backendPrimitive": "pyocd.read_memory",
        }

    def gdbEndpoint(self) -> dict:
        return {"host": "127.0.0.1", "port": self._port}

    def ensureGdbServer(self) -> None:
        response = self._rpc("gdbEndpoint", timeoutMs=self.config["session"]["commandTimeoutMs"])
        self._port = int(response.get("gdbPort") or self._port)

    def attachEffects(self) -> list:
        return list(self._effects)

    def close(self) -> None:
        if self.process is not None:
            try:
                self._rpc("close", timeoutMs=self.config["session"]["cleanupTimeoutMs"])
            except TargetError:
                pass
            try:
                self.process.wait(timeout=2.0)
            except subprocess.TimeoutExpired:
                self.process.terminate()
            self.process = None


def _readableRegions(config: dict, image=None) -> list[dict]:
    """Regions passed to the pyOCD worker's controlled GDB server filter."""
    regions: list[dict] = []
    if image is not None:
        for record in image.regionSummary().get("regions", []):
            if record.get("kind") in ("ram", "flash"):
                regions.append({"start": record["origin"], "size": record["length"], "kind": record["kind"]})
    for record in config.get("memoryRegions", []):
        if record["kind"] in ("ram", "flash"):
            regions.append({"start": record["start"], "size": record["size"], "kind": record["kind"]})
    return regions


def createSession(config: dict) -> TargetSession:
    backend = config["connection"]["backend"]
    if backend == "openocd":
        return OpenOcdSession()
    if backend == "pyocd":
        return PyocdSession()
    raise TargetError("backend_unavailable", f"未知 backend: {backend}")


# ---------------------------------------------------------------------------
# GDB attach helpers
# ---------------------------------------------------------------------------


def _openGdb(session: TargetSession, config: dict, image) -> Any:

    endpoint = session.gdbEndpoint()
    gdb = GdbController(
        config["gdb"]["executable"],
        image.identity()["elf"]["path"],
        host=endpoint["host"],
        port=endpoint["port"],
        timeoutMs=config["session"]["commandTimeoutMs"],
    )
    gdb.start()
    gdb.loadElf()
    session.ensureGdbServer()
    endpoint = session.gdbEndpoint()
    result = gdb.command(f"-target-select remote {endpoint['host']}:{endpoint['port']}")
    if result.get("type") not in ("connected", "done"):
        raise TargetError("gdb_connect_failed", f"GDB 连接目标失败: {result.get('payload')}")
    return gdb


def _detachGdb(gdb) -> list:
    errors: list[dict] = []
    if gdb is None:
        return errors
    try:
        gdb.command("-target-detach")
    except Exception as exc:  # noqa: BLE001 - cleanup must not mask read errors
        errors.append({"code": "gdb_detach_failed", "message": str(exc)})
    try:
        gdb.stop()
    except Exception as exc:  # noqa: BLE001
        errors.append({"code": "gdb_stop_failed", "message": str(exc)})
    return errors


# ---------------------------------------------------------------------------
# Read primitives
# ---------------------------------------------------------------------------


def _bytesFromValues(values: list[int], widthBits: int) -> bytes:
    data = bytearray()
    bytesPer = widthBits // 8
    try:
        for value in values:
            data.extend(int(value).to_bytes(bytesPer, "little", signed=False))
    except (OverflowError, ValueError) as exc:
        raise TargetError(
            "backend_bad_response",
            f"后端返回值超出 {widthBits} 位宽度: {exc}",
            {"widthBits": widthBits, "values": values[:8]},
        ) from exc
    return bytes(data)


def _checkAlignment(address: int, widthBits: int) -> None:
    alignment = max(1, widthBits // 8)
    if address % alignment != 0:
        raise TargetError(
            "misaligned_read",
            f"地址 0x{address:08x} 未按 {widthBits} 位自然对齐",
            {"address": hex(address), "widthBits": widthBits},
        )


def _readRaw(session: TargetSession, image, profile: dict) -> dict:
    """Execute one read profile and return the raw read payload."""

    kind = profile["kind"]
    allowMmio = bool(profile.get("allowMmio", False))
    if kind == "variable":
        def readPointer(storageAddress: int, pointerSize: int, segmentIndex: int) -> int:
            storageClass = image.classify(storageAddress, pointerSize)
            if storageClass["kind"] == "unknown":
                raise TargetError(
                    "region_unknown",
                    f"指针存储地址 0x{storageAddress:08x} 不在已确认区域",
                    {"address": hex(storageAddress), "segment": segmentIndex},
                )
            if storageClass["kind"] == "mmio" and not allowMmio:
                raise TargetError(
                    "mmio_not_allowed",
                    f"指针存储地址 0x{storageAddress:08x} 属于 MMIO，任务未设置 allowMmio=true",
                    {"address": hex(storageAddress), "segment": segmentIndex},
                )
            _checkAlignment(storageAddress, pointerSize * 8)
            value = int(session.readMemory(storageAddress, pointerSize * 8, 1)["values"][0])
            targetClass = image.classify(value, 1)
            if targetClass["kind"] == "unknown":
                raise TargetError(
                    "region_unknown",
                    f"指针指向地址 0x{value:08x} 不在已确认区域",
                    {"address": hex(value), "segment": segmentIndex},
                )
            if targetClass["kind"] == "mmio" and not allowMmio:
                raise TargetError(
                    "mmio_not_allowed",
                    f"指针指向地址 0x{value:08x} 属于 MMIO，任务未设置 allowMmio=true",
                    {"address": hex(value), "segment": segmentIndex},
                )
            return value

        resolved = image.resolve(
            profile["name"],
            source=profile.get("source"),
            frame=profile.get("frame"),
            readPointer=readPointer,
        )
        if resolved.get("status") != "resolved" or not resolved.get("candidates"):
            raise TargetError(
                resolved.get("status", "not_found"),
                f"无法解析变量 {profile['name']}: {resolved.get('status')}",
                {"name": profile["name"], "candidates": len(resolved.get("candidates", []))},
            )
        candidate = resolved["candidates"][0]
        address = int(candidate["address"], 16)
        objectSize = int(candidate.get("size") or 1)
        if "width" in profile:
            widthBits = int(profile["width"])
            count = int(profile["count"])
            totalBytes = widthBits * count // 8
            if totalBytes > objectSize:
                raise TargetError(
                    "read_out_of_bounds",
                    f"变量 {profile['name']} 只有 {objectSize} 字节，请求 {totalBytes} 字节越界",
                    {"name": profile["name"], "objectSize": objectSize, "requestedBytes": totalBytes},
                )
        else:
            widthBits = 8
            count = objectSize
            totalBytes = objectSize
        typeName = candidate.get("typeName")
    else:
        address = parseAddress(profile["address"])
        widthBits = int(profile["width"])
        count = int(profile["count"])
        totalBytes = widthBits * count // 8
        typeName = None

    classification = image.classify(address, totalBytes)
    kindOfRegion = classification.get("kind")
    if kindOfRegion == "mmio":
        if not allowMmio:
            raise TargetError(
                "mmio_not_allowed",
                f"地址 0x{address:08x} 属于 MMIO 区域，任务未设置 allowMmio=true",
                {"address": hex(address), "region": classification.get("region")},
            )
        if widthBits not in (8, 16, 32):
            raise TargetError("width_unsupported", "MMIO 读取只支持 8/16/32 位宽度", {"widthBits": widthBits})
    elif kindOfRegion == "unknown":
        raise TargetError(
            "region_unknown",
            f"地址 0x{address:08x} 不在任何已确认 RAM/Flash/MMIO 区域",
            {"address": hex(address), "size": totalBytes},
        )
    _checkAlignment(address, widthBits)

    if widthBits == 64:
        values: list[int] = []
        transfers = 0
        for index in range(count):
            low = session.readMemory(address + index * 8, 32, 1)
            high = session.readMemory(address + index * 8 + 4, 32, 1)
            transfers += low.get("transfers", 1) + high.get("transfers", 1)
            values.append(int(low["values"][0]) | (int(high["values"][0]) << 32))
        raw = _bytesFromValues(values, 64)
        nonAtomic = True
    else:
        response = session.readMemory(address, widthBits, count)
        values = response["values"]
        if len(values) != count:
            raise TargetError(
                "backend_bad_response",
                f"后端返回 {len(values)} 项，期望 {count} 项",
                {"address": hex(address), "widthBits": widthBits, "count": count},
            )
        transfers = response.get("transfers", count)
        raw = _bytesFromValues(values, widthBits)
        nonAtomic = False

    readMode = getattr(session, "readMode", "halt")
    payload = {
        "kind": kind,
        "name": profile.get("name"),
        "address": hex(address),
        "widthBits": widthBits,
        "count": count,
        "bytes": totalBytes,
        "values": values,
        "rawBytes": raw.hex(),
        "typeName": typeName,
        "classification": classification,
        "requestedWidth": widthBits,
        "transfers": transfers,
        "backendPrimitive": session.backend + ".read_memory",
        "nonAtomic": nonAtomic,
        "consistency": _readConsistency(session),
        "readMode": readMode,
        "targetStateAtRead": getattr(session, "targetStateAtRead", "halted"),
        "cacheCoherence": CACHE_COHERENCE,
    }
    if readMode == "running":
        payload["runningRead"] = True
        payload["tearingRisk"] = "concurrent_writer"
        payload["consistencyNote"] = (
            "CPU 持续运行中读取：多字节与跨地址读数可能被并发写撕裂，"
            "调试总线访问亦会与内核争用总线，不等价于零侵入"
        )
    if kindOfRegion == "mmio":
        payload["busSemantics"] = "best_effort"
        payload["sideEffectSemantics"] = "unknown"
        payload["softwareApiWidthEvidence"] = "requested"
        payload["physicalBusWidthEvidence"] = "unverified"
    return payload


def _readTypedValue(session: TargetSession, image, profile: dict) -> dict:
    try:
        payload = _readRaw(session, image, profile)
    except TargetError as exc:
        if getattr(session, "readMode", "halt") == "running":
            details = {**exc.details, "runningReadHint": RUNNING_READ_HINT}
            raise TargetError(exc.code, exc.message, details) from exc
        raise
    widthBits = payload["widthBits"]
    values = payload["values"]
    payload["typedValue"] = values[0] if len(values) == 1 else values
    if payload["typeName"] and "bitfield" in str(payload["typeName"]).lower():
        payload["bitfieldMetadataAvailable"] = False
    return payload


def _cpuRegisters(session: TargetSession, config: dict, image) -> dict:
    if getattr(session, "readMode", "halt") == "running":
        raise TargetError(
            "cpu_regs_requires_halt",
            "运行中不 halt 读取模式无法读 CPU 寄存器：GDB attach 会停止内核，"
            "且运行中寄存器值无稳定语义；请改用 halt 模式或单独执行 cpu-regs 命令",
        )
    gdb = _openGdb(session, config, image)
    try:
        return gdb.cpuRegisters()
    finally:
        errors = _detachGdb(gdb)
        if errors:
            raise TargetError("gdb_detach_failed", "读取 CPU 寄存器后 GDB 断开失败", {"errors": errors})


def _targetInfo(session: TargetSession, config: dict, image) -> dict:
    return {
        "state": session.initialState(),
        "currentState": session.getState(),
        "backend": config["connection"]["backend"],
        "adapter": config["connection"]["adapter"],
        "target": _targetName(config),
        "speedHz": config["probes"][config["connection"]["adapter"]]["speedHz"],
        "gdbEndpoint": session.gdbEndpoint(),
        "attachEffects": session.attachEffects(),
        "readMode": getattr(session, "readMode", "halt"),
        "consistency": _readConsistency(session),
        "cacheCoherence": CACHE_COHERENCE,
        "imageIdentity": "unverified",
    }


def _targetName(config: dict) -> str:
    if config["connection"]["backend"] == "openocd":
        return config["backends"]["openocd"]["targetConfig"]
    return config["backends"]["pyocd"]["target"]


# ---------------------------------------------------------------------------
# Orchestration
# ---------------------------------------------------------------------------


def _newResult(action: str) -> dict:
    return {
        "schemaVersion": 1,
        "status": "ok",
        "action": action,
        "summary": "",
        "context": {},
        "details": {},
        "errors": [],
        "primaryError": None,
        "cleanupErrors": [],
    }


def _applyCleanup(result: dict, errors: list[dict]) -> None:
    if errors:
        result["cleanupErrors"] = errors


# pyOCD 在 Cortex-M 执行 WFI 时把内核报告为 State.SLEEPING；它不是 halted，
# 与 running 一样属于“本会话可能拥有 halt 归属”的运行等价态。
_RUNNING_LIKE_STATES = frozenset({"running", "sleeping"})


def _isRunningLike(record: dict | None) -> bool:
    return bool(record) and record.get("state") in _RUNNING_LIKE_STATES


def _ensureRunning(
    session: TargetSession,
    config: dict,
    beforeAttach: dict,
    targetState: dict,
    force: bool = False,
) -> dict:
    """running 读取模式：撤销 attach 造成的 halt，确保读取前 CPU 真正在运行。

    OpenOCD 的 ``init``/``examine`` 会把目标 halt，``assumeRunningAfterInit``
    只是把 ``beforeAttach`` 记为「假定原本 running」，物理状态仍是 halted。
    旧的 ``haltMode=none`` 既不撤销这个 halt、也不在收尾 resume，实际是在读
    一个静止内核。这里显式 ``resume``，让「不 halt 读取」真正成立。

    ``force=True`` 时（``readMode="running"``）无论 halt 归属都恢复运行；
    ``force=False`` 时只在确认是本会话 init 副作用时才撤销，否则拒绝接管
    外部调试器持有的停止状态。
    """
    state = session.getState()
    if _isRunningLike(state):
        return state
    if state["state"] != "halted":
        raise TargetError(
            "running_read_state_unknown",
            f"running 读取模式要求目标处于运行态，当前状态为 {state['state']}",
            {"state": state},
        )
    ownedInitHalt = bool(beforeAttach.get("assumed")) and _isRunningLike(
        {"state": beforeAttach.get("state")}
    )
    if not force and not ownedInitHalt and not _isRunningLike(beforeAttach):
        raise TargetError(
            "running_read_requires_running_target",
            "目标当前 halted 且不是本会话附着造成的 halt，running 模式不会接管外部调试器的停止状态",
            {"state": state, "beforeAttach": beforeAttach},
        )
    session.resume()
    after = session.getState()
    if not _isRunningLike(after):
        raise TargetError(
            "running_read_resume_failed",
            f"resume 后状态为 {after['state']}，未进入运行态，放弃运行中读取",
            {"state": after},
        )
    targetState["initHaltUndone"] = True
    return after


def runTargetAction(request: dict) -> dict:

    action = request["action"]
    profile = request["profile"]
    profileName = request["profileName"]
    config = request["config"]
    image = request["image"]

    result = _newResult(action)
    result["context"] = buildContext(config, profileName, profile)
    targetState: dict[str, Any] = {
        "beforeAttach": None,
        "afterAttach": None,
        "beforeRead": None,
        "afterDetach": None,
        "final": None,
        "haltOwner": None,
        "readMode": None,
        "initHaltUndone": False,
        "restoreRequested": None,
        "restoreSucceeded": None,
    }
    session: TargetSession | None = None
    primary: TargetError | None = None
    payload: dict = {}
    status = "ok"
    errors: list[dict] = []

    try:
        _precheckPorts(config)
        session = createSession(config)
        readMode = profile.get("readMode") or config["session"].get("readMode", "halt")
        session.readMode = readMode
        targetState["readMode"] = readMode
        session.open(config, image)
        targetState["beforeAttach"] = session.initialState()
        targetState["afterAttach"] = session.getState()
        if targetState["beforeAttach"]["state"] == "unknown":
            raise TargetError(
                "initial_state_unknown",
                "无法在 attach 后确认原始目标状态，禁止把连接后 halted 当作连接前状态",
                {"state": targetState["beforeAttach"]},
            )

        if readMode == "running":
            if action == "cpu-regs":
                raise TargetError(
                    "cpu_regs_requires_halt",
                    "运行中不 halt 读取模式无法读 CPU 寄存器：GDB attach 会停止内核；"
                    "请把 session.readMode 改回 halt 或单独执行 cpu-regs",
                )
            # 本会话从不 halt，halt 归属记为 none；finally 只负责保持运行态。
            targetState["haltOwner"] = "none"
            targetState["beforeRead"] = _ensureRunning(
                session, config, targetState["beforeAttach"], targetState, force=True
            )
        else:
            beforeRead = session.getState()
            if _isRunningLike(beforeRead):
                session.halt(config["session"]["commandTimeoutMs"])
                targetState["haltOwner"] = "tool"
                halted = session.getState()
                if halted["state"] != "halted":
                    raise TargetError("halt_owner_unknown", "halt 后状态不是 halted，保留当前状态", {"state": halted})
                targetState["beforeRead"] = halted
            elif beforeRead["state"] == "halted":
                # OpenOCD init 已经把目标 halt：这是本会话的附着副作用，不是外部调试器
                # 持有的 halt，所以按工具持有处理，结束时恢复到假设的运行态。
                if targetState["beforeAttach"].get("assumed") and _isRunningLike(
                    {"state": targetState["beforeAttach"].get("state")}
                ):
                    targetState["haltOwner"] = "tool"
                else:
                    targetState["haltOwner"] = "external"
                targetState["beforeRead"] = beforeRead
            else:
                targetState["beforeRead"] = beforeRead
        session.targetStateAtRead = targetState["beforeRead"]["state"]

        if action == "target-info":
            payload = _targetInfo(session, config, image)
        elif action == "cpu-regs":
            payload = {"cpuRegisters": _cpuRegisters(session, config, image)}
        elif action == "read":
            payload = _readTypedValue(session, image, profile)
        elif action == "batch":
            payload, status, errors = _runBatch(session, config, image, request.get("batch") or [])
        else:  # pragma: no cover - guarded by CLI
            raise TargetError("action_unknown", f"未知目标动作: {action}")

        result["details"] = payload
        if status == "partial":
            result["status"] = "partial"
            result["errors"].extend(errors)
        result["summary"] = _summaryFor(action, payload, status)
    except TargetError as exc:
        primary = exc
        result["status"] = "error"
        result["primaryError"] = exc.toDict()
        result["errors"].append(exc.toDict())
        result["summary"] = exc.message
    except Exception as exc:  # noqa: BLE001 - convert unexpected backend failures
        primary = TargetError("unexpected_error", f"意外错误: {exc}")
        result["status"] = "error"
        result["primaryError"] = primary.toDict()
        result["errors"].append(primary.toDict())
        result["summary"] = primary.message
    finally:
        cleanupErrors: list[dict] = []
        if session is not None:
            try:
                stateBeforeRestore = session.getState()
                targetState["afterDetach"] = stateBeforeRestore
                if targetState.get("readMode") == "running":
                    targetState["restoreRequested"] = "running"
                    targetState["restoreSucceeded"] = _isRunningLike(stateBeforeRestore)
                    if not targetState["restoreSucceeded"]:
                        cleanupErrors.append(
                            {
                                "code": "state_restore_failed",
                                "message": f"不 halt 读取结束时目标状态为 {stateBeforeRestore['state']}，未保持运行态",
                                "details": {"state": stateBeforeRestore},
                            }
                        )
                elif (
                    config["session"]["haltPolicy"] == "snapshot"
                    and targetState.get("haltOwner") == "tool"
                    and _isRunningLike(targetState["beforeAttach"])
                ):
                    if stateBeforeRestore["state"] == "halted":
                        targetState["restoreRequested"] = "running"
                        try:
                            session.resume()
                            afterResume = session.getState()
                            targetState["restoreSucceeded"] = _isRunningLike(afterResume)
                            if not targetState["restoreSucceeded"]:
                                cleanupErrors.append(
                                    {
                                        "code": "state_restore_failed",
                                        "message": f"resume 后状态为 {afterResume['state']}，未回到运行等价态",
                                        "details": {"state": afterResume},
                                    }
                                )
                        except TargetError as exc:
                            cleanupErrors.append({"code": "state_restore_failed", "message": exc.message})
                    else:
                        cleanupErrors.append(
                            {
                                "code": "state_restore_failed",
                                "message": f"恢复前状态为 {stateBeforeRestore['state']}，放弃盲目 resume",
                            }
                        )
                elif config["session"]["haltPolicy"] == "always":
                    targetState["restoreRequested"] = "halted"
                    targetState["restoreSucceeded"] = stateBeforeRestore["state"] == "halted"
                else:
                    targetState["restoreRequested"] = None
                    targetState["restoreSucceeded"] = True
                targetState["final"] = session.getState()
            except TargetError as exc:
                cleanupErrors.append({"code": "state_restore_failed", "message": exc.message})
            try:
                session.close()
            except Exception as exc:  # noqa: BLE001
                cleanupErrors.append({"code": "cleanup_failed", "message": str(exc)})
        result["context"]["targetState"] = targetState
        result["context"]["attachEffects"] = session.attachEffects() if session is not None else None
        _applyCleanup(result, cleanupErrors)
        if cleanupErrors and result["status"] == "ok":
            result["status"] = "error"
            result["primaryError"] = {"code": "cleanup_failed", "message": "会话清理失败"}
    return result


def _runBatch(session: TargetSession, config: dict, image, batch: list[dict]) -> tuple[dict, str, list]:
    items: list[dict] = []
    errors: list[dict] = []
    status = "ok"
    for entry in batch:
        name = entry["name"]
        subProfile = entry["profile"]
        try:
            if subProfile["action"] == "read":
                data = _readTypedValue(session, image, subProfile)
                items.append({"name": name, "status": "ok", "data": data})
            elif subProfile["action"] == "cpu-regs":
                data = _cpuRegisters(session, config, image)
                items.append({"name": name, "status": "ok", "data": data})
            else:
                raise TargetError("config_batch_action", f"任务 {name} 的 action 不支持批量执行")
        except TargetError as exc:
            status = "partial"
            record = {"name": name, "status": "error", "error": exc.toDict()}
            items.append(record)
            errors.append({"code": exc.code, "message": f"{name}: {exc.message}", "details": {"profile": name}})
    return {"requests": items}, status, errors


def _watchReadProfile(sample: dict) -> dict:
    """把一个 watch 采样项转换成 read profile。"""
    profile: dict[str, Any] = {"action": "read", "kind": sample["kind"]}
    for key in ("name", "address", "width", "count", "source", "frame", "allowMmio"):
        if key in sample:
            profile[key] = sample[key]
    return profile


def runWatch(request: dict) -> dict:
    """周期采样一组内存目标，通过 ``emit`` 逐条输出。

    采样策略（``haltMode``）：

    - ``perSample``：每轮采样前 halt、读完 resume。读数一致，但每轮会打断内核。
    - ``hold``：整个监控期间保持 halt，退出时按 snapshot 规则恢复。
    - ``running``：**不 halt 持续读取**（推荐）。撤销 OpenOCD init 附着的 halt，
      采样期间 CPU 全程运行、一次 halt 都不发，结束仍保持 running。
    - ``none``：兼容模式。不主动 halt；仅撤销 init 附着造成的 halt，外部持有的
      halt 保持不变（此时读的是停止内核，结果会标 ``runningRead=false``）。

    单项读取失败不会终止监控：该标签记为 ``null``、错误进入 ``errors``，
    整体状态变 ``partial``。
    """

    profile = request["profile"]
    profileName = request["profileName"]
    config = request["config"]
    image = request["image"]
    emit = request.get("emit")

    intervalMs = int(profile["intervalMs"])
    durationMs = int(profile.get("durationMs") or 0)
    maxSamples = int(profile.get("maxSamples") or 0)
    haltMode = profile.get("haltMode", "perSample")
    changeOnly = bool(profile.get("changeOnly", False))
    samples = profile["samples"]

    result = _newResult("watch")
    result["context"] = buildContext(config, profileName, profile)
    targetState: dict[str, Any] = {
        "beforeAttach": None,
        "afterAttach": None,
        "beforeSample": None,
        "afterDetach": None,
        "final": None,
        "haltOwner": None,
        "readMode": None,
        "runningRead": False,
        "initHaltUndone": False,
        "restoreRequested": None,
        "restoreSucceeded": None,
    }
    session: TargetSession | None = None
    errors: list[dict] = []
    initial: dict = {}
    seq = 0
    everHalted = False
    runningRead = False
    stopReason = "completed"
    sampleErrors = 0
    changedTotal = 0
    prevRaw: dict[str, Any] = {}
    started = time.monotonic()

    try:
        _precheckPorts(config)
        session = createSession(config)
        session.open(config, image)
        initial = session.initialState()
        targetState["beforeAttach"] = initial
        targetState["afterAttach"] = session.getState()
        if initial["state"] == "unknown":
            raise TargetError(
                "initial_state_unknown",
                "无法在 attach 后确认原始目标状态，禁止把连接后 halted 当作连接前状态",
                {"state": initial},
            )

        attached = session.getState()
        if haltMode in ("perSample", "hold"):
            if _isRunningLike(attached):
                session.halt(config["session"]["commandTimeoutMs"])
                everHalted = True
                targetState["haltOwner"] = "tool"
            elif attached["state"] == "halted":
                targetState["haltOwner"] = "external"
        elif haltMode in ("running", "none"):
            # 关键修复：OpenOCD init/examine 已经把目标 halt，旧的 none 模式既不
            # 撤销这个 halt、也不在收尾恢复，实际是在读一个静止内核。这里显式
            # resume，让「不 halt 持续读取」真正成立。
            if not _isRunningLike(attached):
                if attached["state"] != "halted":
                    raise TargetError(
                        "running_read_state_unknown",
                        f"不 halt 读取要求目标处于运行/停止之一，当前状态为 {attached['state']}",
                        {"state": attached},
                    )
                ownedInitHalt = bool(initial.get("assumed")) and _isRunningLike(
                    {"state": initial.get("state")}
                )
                if haltMode == "running" or ownedInitHalt:
                    session.resume()
                    targetState["initHaltUndone"] = True
                    afterResume = session.getState()
                    if not _isRunningLike(afterResume):
                        raise TargetError(
                            "running_read_resume_failed",
                            f"resume 后状态为 {afterResume['state']}，未进入运行态，放弃运行中读取",
                            {"state": afterResume},
                        )
                    targetState["haltOwner"] = "none"
                else:
                    # none + 外部持有的 halt：保持停止，如实披露不是运行中读取。
                    targetState["haltOwner"] = "external"
            else:
                targetState["haltOwner"] = "none"
        else:  # pragma: no cover - guarded by config validation
            raise TargetError("config_enum", f"未知 haltMode: {haltMode}")

        sampleState = session.getState()
        targetState["beforeSample"] = sampleState
        runningRead = _isRunningLike(sampleState)
        session.readMode = "running" if runningRead else "halt"
        session.targetStateAtRead = sampleState["state"]
        targetState["runningRead"] = runningRead
        targetState["readMode"] = session.readMode

        started = time.monotonic()
        while True:
            if maxSamples and seq >= maxSamples:
                stopReason = "maxSamples"
                break
            elapsedMs = (time.monotonic() - started) * 1000.0
            if durationMs and elapsedMs >= durationMs:
                stopReason = "duration"
                break
            if seq > 0:
                due = started + seq * intervalMs / 1000.0
                wait = due - time.monotonic()
                if wait > 0:
                    time.sleep(wait)

            if haltMode == "perSample":
                state = session.getState()["state"]
                if state != "halted":
                    session.halt(config["session"]["commandTimeoutMs"])
                    everHalted = True
                    targetState["haltOwner"] = "tool"

            values: dict[str, Any] = {}
            raw: dict[str, Any] = {}
            changed: list[str] = []
            itemErrors: dict[str, dict] = {}
            for sample in samples:
                label = sample["label"]
                try:
                    data = _readTypedValue(session, image, _watchReadProfile(sample))
                    values[label] = data["typedValue"]
                    raw[label] = data["rawBytes"]
                except TargetError as exc:
                    values[label] = None
                    raw[label] = None
                    itemErrors[label] = {"code": exc.code, "message": exc.message}
                    sampleErrors += 1
                    errors.append(
                        {
                            "code": exc.code,
                            "message": f"{label}: {exc.message}",
                            "details": {"label": label, "seq": seq, **exc.details},
                        }
                    )
                except Exception as exc:  # noqa: BLE001 - 单项失败不应终止监控
                    values[label] = None
                    raw[label] = None
                    itemErrors[label] = {"code": "unexpected_error", "message": str(exc)}
                    sampleErrors += 1
                    errors.append(
                        {
                            "code": "unexpected_error",
                            "message": f"{label}: {exc}",
                            "details": {"label": label, "seq": seq, "type": type(exc).__name__},
                        }
                    )

            for label, current in raw.items():
                if current is not None and label in prevRaw and prevRaw[label] != current:
                    changed.append(label)
            changedTotal += len(changed)
            prevRaw = raw

            event = {
                "type": "sample",
                "seq": seq,
                "tMs": round((time.monotonic() - started) * 1000.0, 1),
                "values": values,
                "raw": raw,
                "changed": changed,
                "errors": itemErrors,
            }
            if emit is not None and (not changeOnly or changed or seq == 0):
                emit(event)
            seq += 1

            if haltMode == "perSample" and everHalted:
                session.resume()
                everHalted = False

        if not stopReason:
            stopReason = "completed"
    except KeyboardInterrupt:
        stopReason = "interrupted"
    except TargetError as exc:
        result["status"] = "error"
        result["primaryError"] = exc.toDict()
        result["errors"].append(exc.toDict())
        result["summary"] = exc.message
    except Exception as exc:  # noqa: BLE001
        primary = TargetError("unexpected_error", f"意外错误: {exc}")
        result["status"] = "error"
        result["primaryError"] = primary.toDict()
        result["errors"].append(primary.toDict())
        result["summary"] = primary.message
    finally:
        cleanupErrors: list[dict] = []
        if session is not None:
            try:
                stateBeforeRestore = session.getState()
                targetState["afterDetach"] = stateBeforeRestore
                if targetState.get("runningRead"):
                    targetState["restoreRequested"] = "running"
                    targetState["restoreSucceeded"] = _isRunningLike(stateBeforeRestore)
                    if not targetState["restoreSucceeded"]:
                        cleanupErrors.append(
                            {
                                "code": "state_restore_failed",
                                "message": f"不 halt 持续读取结束时目标状态为 {stateBeforeRestore['state']}，未保持运行态",
                                "details": {"state": stateBeforeRestore},
                            }
                        )
                elif (
                    config["session"]["haltPolicy"] == "snapshot"
                    and targetState.get("haltOwner") == "tool"
                    and _isRunningLike(initial)
                ):
                    if stateBeforeRestore["state"] == "halted":
                        targetState["restoreRequested"] = "running"
                        try:
                            session.resume()
                            afterResume = session.getState()
                            targetState["restoreSucceeded"] = _isRunningLike(afterResume)
                            if not targetState["restoreSucceeded"]:
                                cleanupErrors.append(
                                    {
                                        "code": "state_restore_failed",
                                        "message": f"resume 后状态为 {afterResume['state']}，未回到运行等价态",
                                        "details": {"state": afterResume},
                                    }
                                )
                        except TargetError as exc:
                            cleanupErrors.append({"code": "state_restore_failed", "message": exc.message})
                    else:
                        targetState["restoreSucceeded"] = True
                else:
                    targetState["restoreSucceeded"] = True
                targetState["final"] = session.getState()
            except TargetError as exc:
                cleanupErrors.append({"code": "state_restore_failed", "message": exc.message})
            try:
                session.close()
            except Exception as exc:  # noqa: BLE001
                cleanupErrors.append({"code": "cleanup_failed", "message": str(exc)})

        result["context"]["targetState"] = targetState
        result["context"]["attachEffects"] = session.attachEffects() if session is not None else None
        _applyCleanup(result, cleanupErrors)
        if cleanupErrors and result["status"] == "ok":
            result["status"] = "error"
            result["primaryError"] = {"code": "cleanup_failed", "message": "会话清理失败"}

        totalMs = round((time.monotonic() - started) * 1000.0, 1) if seq else 0
        if result["status"] in ("ok", "partial") or not result.get("primaryError"):
            result["status"] = "partial" if sampleErrors and result["status"] == "ok" else result["status"]
        result["details"] = {
            "samples": seq,
            "labels": [sample["label"] for sample in samples],
            "requestedIntervalMs": intervalMs,
            "actualDurationMs": totalMs,
            "stopReason": stopReason,
            "haltMode": haltMode,
            "readMode": "running" if runningRead else "halt",
            "runningRead": runningRead,
            "initHaltUndone": bool(targetState.get("initHaltUndone")),
            "changedTotal": changedTotal,
            "sampleErrors": sampleErrors,
        }
        if not result.get("summary"):
            suffix = "（CPU 持续运行，未 halt）" if runningRead else ""
            result["summary"] = (
                f"采样 {seq} 次，{len(samples)} 个目标，{changedTotal} 次数值变化" + suffix
                + (f"，{sampleErrors} 次单项失败" if sampleErrors else "")
            )
        if errors:
            result["errors"].extend(errors)
    return result


def _summaryFor(action: str, payload: dict, status: str) -> str:
    if status == "partial":
        return "批量读取部分失败"
    if action == "read":
        return f"读取 {payload.get('bytes', 0)} 字节 @ {payload.get('address')}"
    if action == "cpu-regs":
        registers = payload.get("cpuRegisters", {}).get("registers", [])
        return f"读取 {len(registers)} 个 CPU 寄存器"
    if action == "target-info":
        return f"目标状态 {payload.get('state', {}).get('state')}"
    if action == "batch":
        return f"批量执行 {len(payload.get('requests', []))} 项"
    return action

# ==========================================================================
# 合并段：CLI / 配置 / dispatch
# ==========================================================================





SCRIPT_DIR = Path(__file__).resolve().parent
DEFAULT_CONFIG_PATH = SCRIPT_DIR / "memory.json"
SCHEMA_VERSION = 1

EXIT_OK = 0
EXIT_ARGUMENT = 2
EXIT_IMAGE = 3
EXIT_BACKEND = 4
EXIT_READ = 5
EXIT_CLEANUP = 6

COMMANDS = ("image", "regions", "symbols", "resolve", "read", "watch", "cpu-regs", "target-info", "batch")
OFFLINE_COMMANDS = ("image", "regions", "symbols", "resolve")
TARGET_COMMANDS = ("read", "watch", "cpu-regs", "target-info", "batch")
ADAPTERS = ("stlink", "cmsis-dap")
BACKENDS = ("openocd", "pyocd")
WIDTHS = (8, 16, 32, 64)
BATCH_ACTIONS = ("read", "cpu-regs")

#: Built-in MMIO windows: STM32H7 peripherals and the Cortex-M System Control Space.
BUILTIN_MMIO = (
    {"name": "peripherals", "start": 0x40000000, "size": 0x20000000, "kind": "mmio"},
    {"name": "cortexM_scs", "start": 0xE0000000, "size": 0x00100000, "kind": "mmio"},
)

_ALLOWED_KEYS = {
    "root": {
        # init_project.py stamps every rendered config with a "_comment" banner.
        # Accepting it here keeps memory.json on the same footing as the other
        # rendered files instead of forcing callers to strip it first.
        "_comment",
        "schemaVersion",
        "projectRoot",
        "memoryRegions",
        "firmware",
        "connection",
        "probes",
        "backends",
        "gdb",
        "session",
        "output",
        "defaults",
        "profiles",
    },
    "firmware": {"mode", "modes", "linkerScript", "allowPartialImage"},
    "firmwareMode": {"elf", "map"},
    "connection": {"backend", "adapter"},
    "probe": {"uid", "speedHz", "transport"},
    "openocd": {
        "executable",
        "searchPaths",
        "targetConfig",
        "interfaceConfigs",
        "tclPort",
        "telnetPort",
        "assumeRunningAfterInit",
    },
    "pyocd": {
        "pythonExecutable",
        "target",
        "probeTypes",
        "connectMode",
        "resumeOnDisconnect",
        "vectorCatch",
        "memoryCache",
        "registerCache",
    },
    "gdb": {"executable", "port"},
    "session": {
        "haltPolicy",
        "readMode",
        "startupTimeoutMs",
        "commandTimeoutMs",
        "cleanupTimeoutMs",
        "maxReadBytes",
        "maxBatchRequests",
    },
    "output": {"format"},
    "defaults": {"profiles"},
    "region": {"name", "start", "size", "kind"},
    "profileCommon": {"action"},
    "symbols": {"action", "pattern"},
    "resolve": {"action", "name", "source", "frame"},
    "read": {"action", "kind", "name", "address", "width", "count", "source", "frame", "allowMmio", "readMode"},
    "watch": {
        "action",
        "intervalMs",
        "durationMs",
        "maxSamples",
        "haltMode",
        "format",
        "csvPath",
        "changeOnly",
        "samples",
    },
    "watchSample": {"kind", "label", "name", "address", "width", "count", "source", "frame", "allowMmio"},
    "batch": {"action", "requests", "readMode"},
}

READ_MODES = ("halt", "running")
WATCH_HALT_MODES = ("perSample", "hold", "none", "running")
WATCH_FORMATS = ("table", "csv", "jsonl")
WATCH_MIN_INTERVAL_MS = 50


class ToolError(Exception):
    """Base error carrying a stable code, message, details and process exit code."""

    exitCode = EXIT_ARGUMENT

    def __init__(self, code: str, message: str, details: dict | None = None, path: str | None = None):
        super().__init__(message)
        self.code = code
        self.message = message
        self.details = details or {}
        self.path = path

    def toDict(self) -> dict:
        record: dict[str, Any] = {"code": self.code, "message": self.message}
        if self.path:
            record["path"] = self.path
        if self.details:
            record["details"] = self.details
        return record


class ConfigError(ToolError):
    exitCode = EXIT_ARGUMENT


class ImageToolError(ToolError):
    exitCode = EXIT_IMAGE


class BackendError(ToolError):
    exitCode = EXIT_BACKEND


class ReadToolError(ToolError):
    exitCode = EXIT_READ


class CleanupToolError(ToolError):
    exitCode = EXIT_CLEANUP


class _DuplicateKeyError(Exception):
    def __init__(self, key: str):
        super().__init__(key)
        self.key = key


# ---------------------------------------------------------------------------
# Configuration loading and validation
# ---------------------------------------------------------------------------


def _strictPairs(pairs: list[tuple[str, Any]]) -> dict:
    record: dict[str, Any] = {}
    for key, value in pairs:
        if key in record:
            raise _DuplicateKeyError(key)
        record[key] = value
    return record


def _configError(code: str, message: str, configPath: Path | None = None, details: dict | None = None) -> ConfigError:
    return ConfigError(code, message, details=details, path=str(configPath) if configPath else None)


def loadConfigFile(configPath: Path) -> dict:
    """Load the selected JSON configuration and reject duplicate keys."""
    try:
        text = configPath.read_text(encoding="utf-8")
    except OSError as exc:
        raise _configError(
            "config_unreadable",
            f"无法读取配置文件: {configPath} ({exc})",
            configPath,
            {"reason": str(exc)},
        )
    try:
        data = json.loads(text, object_pairs_hook=_strictPairs)
    except _DuplicateKeyError as exc:
        raise _configError(
            "config_duplicate_key",
            f"配置包含重复键: {exc.key}",
            configPath,
            {"key": exc.key},
        )
    except json.JSONDecodeError as exc:
        raise _configError(
            "config_invalid_json",
            f"配置 JSON 语法错误: 第 {exc.lineno} 行第 {exc.colno} 列",
            configPath,
            {"line": exc.lineno, "column": exc.colno, "message": exc.msg},
        )
    if not isinstance(data, dict):
        raise _configError("config_root_not_object", "配置根节点必须是对象", configPath)
    return data


def _checkKeys(record: dict, allowed: set[str], path: str) -> None:
    unknown = sorted(set(record) - allowed)
    if unknown:
        field = f"{path}.{unknown[0]}" if path else unknown[0]
        raise ConfigError("config_unknown_field", f"未知配置字段: {field}", details={"path": field})


def _requireObject(value: Any, path: str) -> dict:
    if not isinstance(value, dict):
        raise ConfigError("config_type", f"配置字段 {path} 必须是对象", details={"path": path})
    return value


def _requireString(value: Any, path: str, allowEmpty: bool = False) -> str:
    if not isinstance(value, str) or (not allowEmpty and not value):
        raise ConfigError("config_type", f"配置字段 {path} 必须是非空字符串", details={"path": path})
    return value


def _requireInt(value: Any, path: str, minimum: int | None = None, maximum: int | None = None) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ConfigError("config_type", f"配置字段 {path} 必须是整数", details={"path": path})
    if minimum is not None and value < minimum:
        raise ConfigError("config_range", f"配置字段 {path} 不能小于 {minimum}", details={"path": path})
    if maximum is not None and value > maximum:
        raise ConfigError("config_range", f"配置字段 {path} 不能大于 {maximum}", details={"path": path})
    return value


def _requireBool(value: Any, path: str) -> bool:
    if not isinstance(value, bool):
        raise ConfigError("config_type", f"配置字段 {path} 必须是布尔值", details={"path": path})
    return value


def _requireEnum(value: Any, allowed: tuple, path: str) -> Any:
    if isinstance(value, bool) or value not in allowed:
        raise ConfigError(
            "config_enum",
            f"配置字段 {path} 必须是 {', '.join(str(item) for item in allowed)} 之一",
            details={"path": path, "allowed": list(allowed)},
        )
    return value


def _requireStringList(value: Any, path: str, allowEmpty: bool = True) -> list[str]:
    if not isinstance(value, list):
        raise ConfigError("config_type", f"配置字段 {path} 必须是数组", details={"path": path})
    if not allowEmpty and not value:
        raise ConfigError("config_range", f"配置字段 {path} 不能为空数组", details={"path": path})
    for index, item in enumerate(value):
        _requireString(item, f"{path}[{index}]")
    return list(value)


def _normaliseAddress(value: Any, path: str) -> int:
    try:
        return parseAddress(value)
    except ImageError as exc:
        raise ConfigError("invalid_address", f"配置字段 {path} 不是合法 32 位地址", details={"path": path}, ) from exc


def validateMemoryRegions(entries: Any) -> list[dict]:
    """Validate ``memoryRegions`` entries and reject overlapping declarations."""
    if entries is None:
        return []
    if not isinstance(entries, list):
        raise ConfigError("config_type", "配置字段 memoryRegions 必须是数组", details={"path": "memoryRegions"})
    regions: list[dict] = []
    names: set[str] = set()
    for index, raw in enumerate(entries):
        path = f"memoryRegions[{index}]"
        record = _requireObject(raw, path)
        _checkKeys(record, _ALLOWED_KEYS["region"], path)
        name = _requireString(record.get("name"), f"{path}.name")
        start = _normaliseAddress(record.get("start"), f"{path}.start")
        size = _requireInt(record.get("size"), f"{path}.size", minimum=1, maximum=0x1_0000_0000)
        kind = _requireEnum(record.get("kind"), ("ram", "flash", "mmio"), f"{path}.kind")
        if name in names:
            raise ConfigError("region_duplicate_name", f"memoryRegions 名称重复: {name}", details={"path": f"{path}.name"})
        names.add(name)
        end = start + size
        if end > 0x1_0000_0000:
            raise ConfigError(
                "region_overflow",
                f"{path} 的 start+size 超出 32 位地址空间",
                details={"path": path, "start": hex(start), "size": size},
            )
        for builtin in BUILTIN_MMIO:
            if _overlaps(start, end, builtin["start"], builtin["start"] + builtin["size"]):
                if kind != "mmio":
                    raise ConfigError(
                        "region_mmio_redeclared",
                        f"{path} 与内置 MMIO 区域 {builtin['name']} 重叠，禁止声明为 {kind}",
                        details={"path": path, "builtin": builtin["name"]},
                    )
        for previous in regions:
            if _overlaps(start, end, previous["start"], previous["start"] + previous["size"]):
                raise ConfigError(
                    "region_overlap",
                    f"{path} 与自定义区域 {previous['name']} 重叠",
                    details={"path": path, "other": previous["name"]},
                )
        regions.append({"name": name, "start": start, "size": size, "kind": kind})
    return regions


def _overlaps(aStart: int, aEnd: int, bStart: int, bEnd: int) -> bool:
    return aStart < bEnd and bStart < aEnd


def _normaliseRelative(value: str, base: Path, path: str) -> str:
    candidate = Path(value)
    if candidate.is_absolute():
        return str(candidate)
    return str((base / candidate).resolve())


def _resolveToolCommand(value: str, projectRoot: Path) -> str:
    """Resolve a tool path: separators -> projectRoot, bare name -> PATH lookup."""
    if os.path.isabs(value):
        return value
    if "/" in value or "\\" in value:
        return str((projectRoot / value).resolve())
    found = shutil.which(value)
    return found or value


def _checkBackend(record: dict, adapter: str, path: str, projectRoot: Path) -> dict:
    _checkKeys(record, _ALLOWED_KEYS["openocd"], path)
    executable = _resolveToolCommand(_requireString(record.get("executable"), f"{path}.executable"), projectRoot)
    searchPaths = [
        _normaliseRelative(item, projectRoot, f"{path}.searchPaths[{index}]")
        for index, item in enumerate(_requireStringList(record.get("searchPaths", []), f"{path}.searchPaths"))
    ]
    targetConfig = _requireString(record.get("targetConfig"), f"{path}.targetConfig")
    interfaceConfigs = _requireObject(record.get("interfaceConfigs"), f"{path}.interfaceConfigs")
    _checkKeys(interfaceConfigs, set(ADAPTERS), f"{path}.interfaceConfigs")
    interfaces = {key: _requireString(interfaceConfigs[key], f"{path}.interfaceConfigs.{key}") for key in interfaceConfigs}
    if adapter not in interfaces:
        raise ConfigError(
            "config_reference_missing",
            f"backends.openocd.interfaceConfigs 缺少 {adapter} 映射",
            details={"path": f"{path}.interfaceConfigs.{adapter}"},
        )
    tclPort = _requireInt(record.get("tclPort"), f"{path}.tclPort", minimum=1, maximum=65535)
    telnetPort = _requireInt(record.get("telnetPort", 4444), f"{path}.telnetPort", minimum=1, maximum=65535)
    assumeRunningAfterInit = _requireBool(
        record.get("assumeRunningAfterInit", True), f"{path}.assumeRunningAfterInit"
    )
    return {
        "executable": executable,
        "searchPaths": searchPaths,
        "targetConfig": targetConfig,
        "interfaceConfigs": interfaces,
        "tclPort": tclPort,
        "telnetPort": telnetPort,
        "assumeRunningAfterInit": assumeRunningAfterInit,
    }


def _checkPyocdBackend(record: dict, adapter: str, path: str, projectRoot: Path) -> dict:
    _checkKeys(record, _ALLOWED_KEYS["pyocd"], path)
    pythonExecutable = record.get("pythonExecutable")
    if pythonExecutable is None:
        pythonExecutable = sys.executable
    else:
        pythonExecutable = _resolveToolCommand(_requireString(pythonExecutable, f"{path}.pythonExecutable"), projectRoot)
    target = _requireString(record.get("target"), f"{path}.target")
    probeTypes = _requireObject(record.get("probeTypes"), f"{path}.probeTypes")
    _checkKeys(probeTypes, set(ADAPTERS), f"{path}.probeTypes")
    probes = {key: _requireString(probeTypes[key], f"{path}.probeTypes.{key}") for key in probeTypes}
    if adapter not in probes:
        raise ConfigError(
            "config_reference_missing",
            f"backends.pyocd.probeTypes 缺少 {adapter} 映射",
            details={"path": f"{path}.probeTypes.{adapter}"},
        )
    connectMode = _requireEnum(record.get("connectMode"), ("attach",), f"{path}.connectMode")
    resumeOnDisconnect = _requireBool(record.get("resumeOnDisconnect"), f"{path}.resumeOnDisconnect")
    if resumeOnDisconnect:
        raise ConfigError("config_contract", f"{path}.resumeOnDisconnect 首版只接受 false", details={"path": f"{path}.resumeOnDisconnect"})
    vectorCatch = _requireEnum(record.get("vectorCatch"), ("preserve",), f"{path}.vectorCatch")
    memoryCache = _requireBool(record.get("memoryCache"), f"{path}.memoryCache")
    registerCache = _requireBool(record.get("registerCache"), f"{path}.registerCache")
    if memoryCache or registerCache:
        raise ConfigError("config_contract", f"{path} 首版只接受 memoryCache=false 且 registerCache=false", details={"path": path})
    return {
        "pythonExecutable": pythonExecutable,
        "target": target,
        "probeTypes": probes,
        "connectMode": connectMode,
        "resumeOnDisconnect": resumeOnDisconnect,
        "vectorCatch": vectorCatch,
        "memoryCache": memoryCache,
        "registerCache": registerCache,
    }


def _checkSpeed(value: Any, path: str, backend: str) -> int:
    speed = _requireInt(value, path, minimum=1, maximum=100_000_000)
    if backend == "openocd" and speed % 1000 != 0:
        raise ConfigError(
            "config_speed_not_divisible",
            f"配置字段 {path} 必须能被 1000 整除才能转换为 OpenOCD kHz",
            details={"path": path, "speedHz": speed},
        )
    return speed


def _validateProfileShape(name: str, profile: dict, maxReadBytes: int) -> None:
    path = f"profiles.{name}"
    action = _requireEnum(profile.get("action"), COMMANDS, f"{path}.action")
    if action in ("image", "regions", "cpu-regs", "target-info"):
        _checkKeys(profile, _ALLOWED_KEYS["profileCommon"], path)
        return
    if action == "symbols":
        _checkKeys(profile, _ALLOWED_KEYS["symbols"], path)
        pattern = _requireString(profile.get("pattern"), f"{path}.pattern")
        try:
            re.compile(pattern)
        except re.error as exc:
            raise ConfigError("config_pattern", f"{path}.pattern 不是合法正则: {exc}", details={"path": f"{path}.pattern"}) from exc
        return
    if action == "resolve":
        _checkKeys(profile, _ALLOWED_KEYS["resolve"], path)
        _requireString(profile.get("name"), f"{path}.name")
        if "source" in profile:
            _requireString(profile["source"], f"{path}.source")
        if "frame" in profile:
            _validateFrame(profile["frame"], f"{path}.frame")
        return
    if action == "read":
        _checkKeys(profile, _ALLOWED_KEYS["read"], path)
        kind = _requireEnum(profile.get("kind"), ("variable", "memory"), f"{path}.kind")
        if kind == "variable":
            if "address" in profile:
                raise ConfigError("config_selector_conflict", f"{path} 同时给出 variable name 与 memory address", details={"path": path})
            _requireString(profile.get("name"), f"{path}.name")
            if "source" in profile:
                _requireString(profile["source"], f"{path}.source")
            if "frame" in profile:
                _validateFrame(profile["frame"], f"{path}.frame")
            if ("width" in profile) != ("count" in profile):
                raise ConfigError("config_type", f"{path} 的 width 与 count 必须同时给出", details={"path": path})
            if "width" in profile:
                _requireEnum(profile["width"], tuple(WIDTHS), f"{path}.width")
                _requireInt(profile["count"], f"{path}.count", minimum=1)
        else:
            if "name" in profile or "source" in profile or "frame" in profile:
                raise ConfigError("config_selector_conflict", f"{path} 的 memory 读取不接受 name/source/frame", details={"path": path})
            _normaliseAddress(profile.get("address"), f"{path}.address")
            _requireEnum(profile.get("width"), tuple(WIDTHS), f"{path}.width")
            _requireInt(profile.get("count"), f"{path}.count", minimum=1)
        if "allowMmio" in profile:
            _requireBool(profile["allowMmio"], f"{path}.allowMmio")
        if "readMode" in profile:
            _requireEnum(profile["readMode"], READ_MODES, f"{path}.readMode")
        width = int(profile.get("width", 8))
        count = int(profile.get("count", 1))
        totalBytes = width * count // 8
        if totalBytes > maxReadBytes:
            raise ConfigError(
                "config_read_limit",
                f"{path} 请求 {totalBytes} 字节，超过 session.maxReadBytes={maxReadBytes}",
                details={"path": path, "bytes": totalBytes, "maxReadBytes": maxReadBytes},
            )
        return
    if action == "watch":
        _checkKeys(profile, _ALLOWED_KEYS["watch"], path)
        _requireInt(profile.get("intervalMs"), f"{path}.intervalMs", minimum=WATCH_MIN_INTERVAL_MS)
        if "durationMs" in profile:
            _requireInt(profile["durationMs"], f"{path}.durationMs", minimum=0)
        if "maxSamples" in profile:
            _requireInt(profile["maxSamples"], f"{path}.maxSamples", minimum=0)
        if "haltMode" in profile:
            _requireEnum(profile["haltMode"], WATCH_HALT_MODES, f"{path}.haltMode")
        if "format" in profile:
            _requireEnum(profile["format"], WATCH_FORMATS, f"{path}.format")
        if "csvPath" in profile:
            _requireString(profile["csvPath"], f"{path}.csvPath")
        if "changeOnly" in profile:
            _requireBool(profile["changeOnly"], f"{path}.changeOnly")
        samples = profile.get("samples")
        if not isinstance(samples, list) or not samples:
            raise ConfigError("config_type", f"{path}.samples 必须是非空数组", details={"path": f"{path}.samples"})
        labels: set[str] = set()
        for index, sample in enumerate(samples):
            samplePath = f"{path}.samples[{index}]"
            record = _requireObject(sample, samplePath)
            _checkKeys(record, _ALLOWED_KEYS["watchSample"], samplePath)
            label = _requireString(record.get("label"), f"{samplePath}.label")
            if label in labels:
                raise ConfigError("config_duplicate", f"采样标签重复: {label}", details={"path": f"{samplePath}.label"})
            labels.add(label)
            kind = _requireEnum(record.get("kind"), ("variable", "memory"), f"{samplePath}.kind")
            if kind == "variable":
                if "address" in record:
                    raise ConfigError("config_selector_conflict", f"{samplePath} 不能同时给 name 与 address", details={"path": samplePath})
                _requireString(record.get("name"), f"{samplePath}.name")
                if "source" in record:
                    _requireString(record["source"], f"{samplePath}.source")
                if "frame" in record:
                    _validateFrame(record["frame"], f"{samplePath}.frame")
                if ("width" in record) != ("count" in record):
                    raise ConfigError("config_type", f"{samplePath} 的 width 与 count 必须同时给出", details={"path": samplePath})
                if "width" in record:
                    _requireEnum(record["width"], tuple(WIDTHS), f"{samplePath}.width")
                    _requireInt(record["count"], f"{samplePath}.count", minimum=1)
            else:
                if "name" in record or "source" in record or "frame" in record:
                    raise ConfigError("config_selector_conflict", f"{samplePath} 的 memory 采样不接受 name/source/frame", details={"path": samplePath})
                _normaliseAddress(record.get("address"), f"{samplePath}.address")
                _requireEnum(record.get("width"), tuple(WIDTHS), f"{samplePath}.width")
                _requireInt(record.get("count"), f"{samplePath}.count", minimum=1)
            if "allowMmio" in record:
                _requireBool(record["allowMmio"], f"{samplePath}.allowMmio")
            width = int(record.get("width", 8))
            count = int(record.get("count", 1))
            totalBytes = width * count // 8
            if totalBytes > maxReadBytes:
                raise ConfigError(
                    "config_read_limit",
                    f"{samplePath} 请求 {totalBytes} 字节，超过 session.maxReadBytes={maxReadBytes}",
                    details={"path": samplePath, "bytes": totalBytes, "maxReadBytes": maxReadBytes},
                )
        return
    if action == "batch":
        _checkKeys(profile, _ALLOWED_KEYS["batch"], path)
        _requireStringList(profile.get("requests"), f"{path}.requests", allowEmpty=False)
        if "readMode" in profile:
            _requireEnum(profile["readMode"], READ_MODES, f"{path}.readMode")
        return
    raise ConfigError("config_action_unknown", f"{path}.action 不受支持", details={"path": f"{path}.action"})


def _validateFrame(value: Any, path: str) -> None:
    if isinstance(value, bool):
        raise ConfigError("config_type", f"配置字段 {path} 必须是帧号或帧说明字符串", details={"path": path})
    if isinstance(value, int):
        if value < 0:
            raise ConfigError("config_range", f"配置字段 {path} 不能为负数", details={"path": path})
        return
    _requireString(value, path)


def _validateBatchReferences(config: dict) -> None:
    profiles = config["profiles"]
    seen: set[str] = set()
    maxBatch = config["session"]["maxBatchRequests"]
    for name, profile in profiles.items():
        path = f"profiles.{name}"
        if profile["action"] != "batch":
            continue
        requests = profile["requests"]
        expanded: list[str] = []
        for index, child in enumerate(requests):
            if child not in profiles:
                raise ConfigError(
                    "config_reference_missing",
                    f"{path}.requests[{index}] 引用了不存在的任务 {child}",
                    details={"path": f"{path}.requests[{index}]", "profile": child},
                )
            childProfile = profiles[child]
            if childProfile["action"] == "batch":
                raise ConfigError(
                    "config_batch_nested",
                    f"{path}.requests[{index}] 不能嵌套 batch 任务 {child}",
                    details={"path": f"{path}.requests[{index}]", "profile": child},
                )
            if childProfile["action"] not in BATCH_ACTIONS:
                raise ConfigError(
                    "config_batch_action",
                    f"{path}.requests[{index}] 的 action={childProfile['action']} 不能进入 batch",
                    details={"path": f"{path}.requests[{index}]", "profile": child},
                )
            expanded.append(child)
        if len(expanded) > maxBatch:
            raise ConfigError(
                "config_batch_limit",
                f"{path} 展开后 {len(expanded)} 项，超过 session.maxBatchRequests={maxBatch}",
                details={"path": path, "count": len(expanded), "maxBatchRequests": maxBatch},
            )
        seen.add(name)


def validateConfig(raw: dict, configPath: Path) -> dict:
    """Validate and normalise a complete configuration document."""
    _checkKeys(raw, _ALLOWED_KEYS["root"], "")
    schemaVersion = raw.get("schemaVersion")
    if schemaVersion != SCHEMA_VERSION:
        raise ConfigError(
            "config_schema_version",
            f"不支持的 schemaVersion: {schemaVersion!r}，当前只支持 {SCHEMA_VERSION}",
            details={"path": "schemaVersion", "schemaVersion": schemaVersion},
        )

    projectRootValue = raw.get("projectRoot", "..")
    projectRoot = _normaliseRelative(_requireString(projectRootValue, "projectRoot"), configPath.parent, "projectRoot")
    projectRootPath = Path(projectRoot)

    firmwareRaw = _requireObject(raw.get("firmware"), "firmware")
    _checkKeys(firmwareRaw, _ALLOWED_KEYS["firmware"], "firmware")
    mode = _requireString(firmwareRaw.get("mode"), "firmware.mode")
    modesRaw = _requireObject(firmwareRaw.get("modes"), "firmware.modes")
    modes: dict[str, dict] = {}
    for modeName, modeRecord in modesRaw.items():
        path = f"firmware.modes.{modeName}"
        record = _requireObject(modeRecord, path)
        _checkKeys(record, _ALLOWED_KEYS["firmwareMode"], path)
        modes[modeName] = {
            "elf": _normaliseRelative(_requireString(record.get("elf"), f"{path}.elf"), projectRootPath, f"{path}.elf"),
            "map": _normaliseRelative(_requireString(record["map"], f"{path}.map"), projectRootPath, f"{path}.map") if "map" in record else None,
        }
    if mode not in modes:
        raise ConfigError("config_reference_missing", f"firmware.mode={mode} 未在 firmware.modes 中定义", details={"path": "firmware.mode"})
    linkerScript = firmwareRaw.get("linkerScript")
    if linkerScript is not None:
        linkerScript = _normaliseRelative(_requireString(linkerScript, "firmware.linkerScript"), projectRootPath, "firmware.linkerScript")
    allowPartial = _requireBool(firmwareRaw.get("allowPartialImage", False), "firmware.allowPartialImage")

    connectionRaw = _requireObject(raw.get("connection"), "connection")
    _checkKeys(connectionRaw, _ALLOWED_KEYS["connection"], "connection")
    backend = _requireEnum(connectionRaw.get("backend"), BACKENDS, "connection.backend")
    adapter = _requireEnum(connectionRaw.get("adapter"), ADAPTERS, "connection.adapter")

    probesRaw = _requireObject(raw.get("probes"), "probes")
    _checkKeys(probesRaw, set(ADAPTERS), "probes")
    probes: dict[str, dict] = {}
    for adapterName in ADAPTERS:
        if adapterName not in probesRaw:
            raise ConfigError("config_reference_missing", f"probes 缺少 {adapterName} 记录", details={"path": f"probes.{adapterName}"})
        path = f"probes.{adapterName}"
        record = _requireObject(probesRaw[adapterName], path)
        _checkKeys(record, _ALLOWED_KEYS["probe"], path)
        uid = record.get("uid")
        if uid is not None:
            uid = _requireString(uid, f"{path}.uid")
        speed = _checkSpeed(record.get("speedHz"), f"{path}.speedHz", backend)
        transport = _requireEnum(record.get("transport"), ("swd",), f"{path}.transport")
        probes[adapterName] = {"uid": uid, "speedHz": speed, "transport": transport}

    backendsRaw = _requireObject(raw.get("backends"), "backends")
    _checkKeys(backendsRaw, set(BACKENDS), "backends")
    if backend not in backendsRaw:
        raise ConfigError("config_reference_missing", f"backends 缺少 {backend} 记录", details={"path": f"backends.{backend}"})
    backends: dict[str, dict] = {}
    if "openocd" in backendsRaw:
        backends["openocd"] = _checkBackend(_requireObject(backendsRaw["openocd"], "backends.openocd"), adapter, "backends.openocd", projectRootPath)
    if "pyocd" in backendsRaw:
        backends["pyocd"] = _checkPyocdBackend(_requireObject(backendsRaw["pyocd"], "backends.pyocd"), adapter, "backends.pyocd", projectRootPath)
    if backend not in backends:
        raise ConfigError("config_reference_missing", f"backends.{backend} 未配置", details={"path": f"backends.{backend}"})

    gdbRaw = _requireObject(raw.get("gdb"), "gdb")
    _checkKeys(gdbRaw, _ALLOWED_KEYS["gdb"], "gdb")
    gdb = {
        "executable": _resolveToolCommand(_requireString(gdbRaw.get("executable"), "gdb.executable"), projectRootPath),
        "port": _requireInt(gdbRaw.get("port"), "gdb.port", minimum=1, maximum=65535),
    }

    sessionRaw = _requireObject(raw.get("session"), "session")
    _checkKeys(sessionRaw, _ALLOWED_KEYS["session"], "session")
    session = {
        "haltPolicy": _requireEnum(sessionRaw.get("haltPolicy"), ("snapshot", "always"), "session.haltPolicy"),
        "readMode": _requireEnum(sessionRaw.get("readMode", "halt"), READ_MODES, "session.readMode"),
        "startupTimeoutMs": _requireInt(sessionRaw.get("startupTimeoutMs"), "session.startupTimeoutMs", minimum=100),
        "commandTimeoutMs": _requireInt(sessionRaw.get("commandTimeoutMs"), "session.commandTimeoutMs", minimum=100),
        "cleanupTimeoutMs": _requireInt(sessionRaw.get("cleanupTimeoutMs"), "session.cleanupTimeoutMs", minimum=100),
        "maxReadBytes": _requireInt(sessionRaw.get("maxReadBytes"), "session.maxReadBytes", minimum=1, maximum=1 << 20),
        "maxBatchRequests": _requireInt(sessionRaw.get("maxBatchRequests"), "session.maxBatchRequests", minimum=1),
    }
    if backends.get("openocd"):
        openocdPorts = {
            "tclPort": backends["openocd"]["tclPort"],
            "telnetPort": backends["openocd"]["telnetPort"],
        }
        for portName, portValue in openocdPorts.items():
            if portValue == gdb["port"]:
                raise ConfigError(
                    "config_port_conflict",
                    f"OpenOCD {portName} 不能与 gdb.port 相同",
                    details={"path": f"backends.openocd.{portName}"},
                )
        if openocdPorts["tclPort"] == openocdPorts["telnetPort"]:
            raise ConfigError(
                "config_port_conflict",
                "OpenOCD tclPort 与 telnetPort 不能相同",
                details={"path": "backends.openocd.telnetPort"},
            )

    outputRaw = _requireObject(raw.get("output", {"format": "json"}), "output")
    _checkKeys(outputRaw, _ALLOWED_KEYS["output"], "output")
    output = {"format": _requireEnum(outputRaw.get("format", "json"), ("json", "text"), "output.format")}

    defaultsRaw = _requireObject(raw.get("defaults"), "defaults")
    _checkKeys(defaultsRaw, _ALLOWED_KEYS["defaults"], "defaults")
    defaultsProfilesRaw = _requireObject(defaultsRaw.get("profiles"), "defaults.profiles")
    _checkKeys(defaultsProfilesRaw, set(COMMANDS), "defaults.profiles")
    defaultsProfiles: dict[str, str] = {}
    for command, profileName in defaultsProfilesRaw.items():
        defaultsProfiles[command] = _requireString(profileName, f"defaults.profiles.{command}")

    profilesRaw = _requireObject(raw.get("profiles"), "profiles")
    profiles: dict[str, dict] = {}
    for name, profileRecord in profilesRaw.items():
        profile = _requireObject(profileRecord, f"profiles.{name}")
        _validateProfileShape(name, profile, session["maxReadBytes"])
        profiles[name] = profile

    for command, profileName in defaultsProfiles.items():
        if profileName not in profiles:
            raise ConfigError(
                "config_reference_missing",
                f"defaults.profiles.{command} 引用了不存在的任务 {profileName}",
                details={"path": f"defaults.profiles.{command}", "profile": profileName},
            )

    memoryRegions = validateMemoryRegions(raw.get("memoryRegions", []))

    config = {
        "schemaVersion": SCHEMA_VERSION,
        "projectRoot": projectRoot,
        "memoryRegions": memoryRegions,
        "firmware": {
            "mode": mode,
            "modes": modes,
            "linkerScript": linkerScript,
            "allowPartialImage": allowPartial,
        },
        "connection": {"backend": backend, "adapter": adapter},
        "probes": probes,
        "backends": backends,
        "gdb": gdb,
        "session": session,
        "output": output,
        "defaults": {"profiles": defaultsProfiles},
        "profiles": profiles,
        "_meta": {"configPath": str(configPath), "projectRoot": projectRoot},
    }
    _validateBatchReferences(config)
    _validateProfileVariablePaths(config)
    _validateReadModeContracts(config)
    return config


def _validateReadModeContracts(config: dict) -> None:
    """running 读取与 ``haltPolicy=always``（结束后保留 halted）语义互斥。

    ``readMode="running"`` / ``haltMode="running"`` 承诺 CPU 全程运行，而
    ``always`` 承诺结束时目标停在 halted，两者不能同时成立，配置阶段就拒绝。
    """
    if config["session"]["haltPolicy"] != "always":
        return
    if config["session"]["readMode"] == "running":
        raise ConfigError(
            "config_contract",
            "session.readMode=running 与 session.haltPolicy=always 冲突：running 模式不会 halt，也就不能保留 halted",
            details={"path": "session.readMode"},
        )
    for name, profile in config["profiles"].items():
        wantsRunning = profile.get("readMode") == "running" or (
            profile["action"] == "watch" and profile.get("haltMode") == "running"
        )
        if wantsRunning:
            raise ConfigError(
                "config_contract",
                f"profiles.{name} 要求运行中读取，但 haltPolicy=always 会保留 halted，两者冲突",
                details={"path": f"profiles.{name}"},
            )


def _validateProfileVariablePaths(config: dict) -> None:
    """Validate restricted variable paths for read/resolve profiles.

    The parser lives in ``memory_gdb`` so that CLI validation and GDB query
    share one grammar. Import lazily: offline image/regions commands must not
    require the GDB module to be importable.
    """
    def profileHasVariable(profile: dict) -> bool:
        if profile["action"] in ("read", "resolve") and "name" in profile:
            return True
        if profile["action"] == "watch":
            return any(
                sample.get("kind") == "variable" and "name" in sample
                for sample in profile.get("samples") or []
            )
        return False

    needsParser = any(profileHasVariable(profile) for profile in config["profiles"].values())
    if not needsParser:
        return
    # 单文件实现：变量路径解析器已内置，不再需要外部模块导入。
    def checkPath(configPath: str, variable: str) -> None:
        try:
            parseRestrictedPath(variable)
        except PathSyntaxError as exc:
            raise ConfigError(
                "invalid_path",
                f"{configPath} 含非法变量路径: {exc.message}",
                details={"path": configPath, "token": exc.details.get("token") if exc.details else None},
            ) from exc

    for name, profile in config["profiles"].items():
        if profile["action"] in ("read", "resolve"):
            variable = profile.get("name")
            if variable is not None:
                checkPath(f"profiles.{name}.name", variable)
        elif profile["action"] == "watch":
            for index, sample in enumerate(profile.get("samples") or []):
                if sample.get("kind") == "variable" and sample.get("name"):
                    checkPath(f"profiles.{name}.samples[{index}].name", sample["name"])


# ---------------------------------------------------------------------------
# Config-derived views
# ---------------------------------------------------------------------------


def firmwarePaths(config: dict) -> dict:
    mode = config["firmware"]["mode"]
    record = config["firmware"]["modes"][mode]
    return {
        "mode": mode,
        "elf": record["elf"],
        "map": record["map"],
        "linkerScript": config["firmware"]["linkerScript"],
        "allowPartialImage": config["firmware"]["allowPartialImage"],
    }


def targetName(config: dict) -> str:
    backend = config["connection"]["backend"]
    if backend == "openocd":
        return config["backends"]["openocd"]["targetConfig"]
    return config["backends"]["pyocd"]["target"]


def targetSpeedHz(config: dict) -> int:
    return config["probes"][config["connection"]["adapter"]]["speedHz"]


def selectProfile(config: dict, command: str, requested: str | None) -> tuple[str, dict]:
    name = requested or config["defaults"]["profiles"].get(command)
    if not name:
        raise ConfigError(
            "profile_missing_default",
            f"命令 {command} 没有默认任务，且未指定 --profile",
            details={"path": f"defaults.profiles.{command}"},
        )
    if name not in config["profiles"]:
        raise ConfigError("profile_unknown", f"任务不存在: {name}", details={"profile": name})
    profile = config["profiles"][name]
    if profile["action"] != command:
        raise ConfigError(
            "profile_action_mismatch",
            f"任务 {name} 的 action={profile['action']} 与命令 {command} 不匹配",
            details={"profile": name, "action": profile["action"], "command": command},
        )
    return name, profile


def expandBatch(config: dict, profileName: str) -> list[dict]:
    profile = config["profiles"][profileName]
    if profile["action"] != "batch":
        raise ConfigError("profile_action_mismatch", f"任务 {profileName} 不是 batch", details={"profile": profileName})
    expanded: list[dict] = []
    for index, child in enumerate(profile["requests"]):
        childProfile = config["profiles"].get(child)
        if childProfile is None:
            raise ConfigError("config_reference_missing", f"batch 引用了不存在的任务 {child}", details={"index": index})
        if childProfile["action"] not in BATCH_ACTIONS:
            raise ConfigError("config_batch_action", f"任务 {child} 不能进入 batch", details={"index": index})
        expanded.append({"name": child, "profile": childProfile})
    if len(expanded) > config["session"]["maxBatchRequests"]:
        raise ConfigError("config_batch_limit", f"batch 展开后超过 {config['session']['maxBatchRequests']} 项")
    return expanded


def buildImage(config: dict) -> ImageIndex:
    firmware = firmwarePaths(config)
    try:
        return ImageIndex(
            firmware["elf"],
            mapPath=firmware["map"],
            linkerScriptPath=firmware["linkerScript"],
            allowPartialImage=firmware["allowPartialImage"],
            extraRegions=config["memoryRegions"],
        )
    except ImageError as exc:
        raise ImageToolError(exc.code, exc.message, details=exc.details) from exc


def resolvePythonExecutable(config: dict) -> str:
    value = config["backends"]["pyocd"]["pythonExecutable"]
    return value or sys.executable


def checkPyocdAvailability(config: dict, timeoutMs: int | None = None) -> dict:
    """Check pyOCD inside the *selected* interpreter, not the current one."""
    python = resolvePythonExecutable(config)
    timeout = (timeoutMs or config["session"]["startupTimeoutMs"]) / 1000.0
    command = [python, "-c", "import pyocd,sys;sys.stdout.write(pyocd.__version__)"]
    try:
        completed = subprocess.run(command, capture_output=True, text=True, timeout=timeout)
    except (OSError, subprocess.SubprocessError) as exc:
        return {"available": False, "python": python, "error": str(exc)}
    if completed.returncode != 0:
        return {
            "available": False,
            "python": python,
            "error": (completed.stderr or "").strip() or f"exit {completed.returncode}",
        }
    return {"available": True, "python": python, "version": (completed.stdout or "").strip()}


# ---------------------------------------------------------------------------
# Result contract
# ---------------------------------------------------------------------------


def makeResult(action: str, summary: str) -> dict:
    return {
        "schemaVersion": SCHEMA_VERSION,
        "status": "ok",
        "action": action,
        "summary": summary,
        "context": {},
        "details": {},
        "errors": [],
        "primaryError": None,
        "cleanupErrors": [],
    }


def errorResult(action: str | None, error: ToolError) -> dict:
    result = makeResult(action or "", error.message)
    result["status"] = "error"
    result["primaryError"] = error.toDict()
    result["errors"].append(error.toDict())
    return result


def buildContext(config: dict, profileName: str, profile: dict) -> dict:
    firmware = firmwarePaths(config)
    identity = {"elf": firmware["elf"], "map": firmware["map"], "linkerScript": firmware["linkerScript"]}
    context = {
        "configPath": config["_meta"]["configPath"],
        "profile": profileName,
        "backend": config["connection"]["backend"],
        "adapter": config["connection"]["adapter"],
        "target": targetName(config),
        "speedHz": targetSpeedHz(config),
        "probeUid": config["probes"][config["connection"]["adapter"]]["uid"],
        "firmware": firmware,
        "imageIdentity": "unverified",
        "readMode": config["session"]["readMode"],
        "targetState": None,
        "attachEffects": None,
    }
    if profile["action"] in ("read", "batch") and "readMode" in profile:
        context["readMode"] = profile["readMode"]
    if profile["action"] == "watch":
        context["haltMode"] = profile.get("haltMode", "perSample")
    if profile["action"] == "batch":
        context["batchRequests"] = list(profile["requests"])
    return context


def _summariseImage(payload: dict) -> str:
    totals = payload.get("totals", {})
    return (
        f"镜像 {payload.get('entryPoint')}，Flash 初始化 {totals.get('flashInitBytes')} 字节，"
        f"RAM 分配 {totals.get('ramAllocatedBytes')} 字节"
    )


def _summariseRegions(payload: dict) -> str:
    return f"共 {len(payload.get('regions', []))} 个内存区域"


def _summariseSymbols(payload: dict) -> str:
    return f"匹配到 {payload.get('count', 0)} 个符号"


def _summariseResolve(payload: dict) -> str:
    return f"解析状态 {payload.get('status')}，候选 {len(payload.get('candidates', []))} 个"


def runOffline(command: str, profileName: str, profile: dict, config: dict) -> dict:
    image = buildImage(config)
    if command == "image":
        payload = image.imageSummary()
        summary = _summariseImage(payload)
    elif command == "regions":
        payload = image.regionSummary()
        summary = _summariseRegions(payload)
    elif command == "symbols":
        payload = image.symbolCandidates(profile["pattern"])
        summary = _summariseSymbols(payload)
    elif command == "resolve":
        payload = image.resolve(profile["name"], source=profile.get("source"), frame=profile.get("frame"))
        summary = _summariseResolve(payload)
    else:  # pragma: no cover - guarded by dispatch
        raise ConfigError("command_unknown", f"未知命令: {command}")
    result = makeResult(command, summary)
    result["details"] = payload
    result["context"] = buildContext(config, profileName, profile)
    if command == "resolve" and payload.get("status") in ("ambiguous_symbol", "not_found", "unsupported"):
        result["status"] = "partial"
        result["errors"].append({"code": payload.get("status"), "message": summary})
    return result


def dispatch(command: str, profileName: str, profile: dict, config: dict, emit=None) -> dict:
    if command in OFFLINE_COMMANDS:
        return runOffline(command, profileName, profile, config)

    request = {
        "action": command,
        "profileName": profileName,
        "profile": profile,
        "config": config,
        "image": buildImage(config),
        "batch": expandBatch(config, profileName) if command == "batch" else None,
    }
    target = _targetRunner()
    if command == "watch":
        request["emit"] = emit
        return target.runWatch(request)
    return target.runTargetAction(request)


def exitCodeFor(result: dict) -> int:
    status = result.get("status")
    if status == "ok":
        return EXIT_OK
    if result.get("cleanupErrors"):
        return EXIT_CLEANUP
    if status == "partial":
        return EXIT_READ
    primary = result.get("primaryError") or {}
    code = primary.get("code", "")
    if code in ("state_restore_failed", "cleanup_failed", "halt_owner_unknown"):
        return EXIT_CLEANUP
    if code in ("port_in_use", "probe_unavailable", "backend_unavailable", "tool_unavailable", "backend_version_unsupported"):
        return EXIT_BACKEND
    if code in ("image_incomplete", "image_mismatch"):
        return EXIT_IMAGE
    return EXIT_READ


def renderText(result: dict) -> str:
    lines = [f"[{result.get('status')}] {result.get('action')}: {result.get('summary')}"]
    details = result.get("details")
    if isinstance(details, dict):
        for key, value in details.items():
            if isinstance(value, (int, str, bool)) or value is None:
                lines.append(f"  {key}: {value}")
    for error in result.get("errors", []):
        lines.append(f"  error: {error.get('code')}: {error.get('message')}")
    return "\n".join(lines)


def emitResult(result: dict, fmt: str) -> None:
    if fmt == "text":
        sys.stdout.write(renderText(result) + "\n")
    else:
        sys.stdout.write(json.dumps(result, ensure_ascii=False, indent=2) + "\n")


def _formatWatchValue(value: Any) -> str:
    if value is None:
        return "-"
    if isinstance(value, bool):
        return "1" if value else "0"
    if isinstance(value, int):
        return f"0x{value:08X}"
    return str(value)


def buildWatchEmitter(profile: dict, config: dict) -> tuple:
    """构造 watch 的逐条输出回调，返回 ``(emit, close)``。

    ``format`` 取 ``table``（默认）、``csv``、``jsonl``。提供 ``csvPath`` 时
    代码强制写 CSV 文件，stdout 只留最终 summary。
    """
    labels = [sample["label"] for sample in profile["samples"]]
    fmt = profile.get("format", "table")
    csvHandle = None
    stream = sys.stdout
    if profile.get("csvPath"):
        base = Path(config["_meta"]["configPath"]).parent
        csvPath = Path(profile["csvPath"])
        if not csvPath.is_absolute():
            csvPath = (base / csvPath).resolve()
        csvHandle = csvPath.open("w", encoding="utf-8", newline="")
        stream = csvHandle
        fmt = "csv"

    headerWritten = False

    def emit(event: dict) -> None:
        nonlocal headerWritten
        if fmt == "jsonl":
            sys.stdout.write(json.dumps(event, ensure_ascii=False) + "\n")
            sys.stdout.flush()
            return
        if fmt == "csv":
            if not headerWritten:
                stream.write("seq,tMs," + ",".join(labels) + ",changed\n")
                headerWritten = True
            cells = [str(event["seq"]), str(event["tMs"])]
            for label in labels:
                value = event["values"].get(label)
                cells.append("" if value is None else str(value))
            cells.append("|".join(event["changed"]))
            stream.write(",".join(cells) + "\n")
            stream.flush()
            return
        if not headerWritten:
            headerWritten = True
            sys.stdout.write(
                f"{'seq':>4} {'t(ms)':>10}  "
                + "  ".join(f"{label:>18}" for label in labels)
                + "  changed\n"
            )
        cells = [_formatWatchValue(event["values"].get(label)).rjust(18) for label in labels]
        line = f"{event['seq']:>4} {event['tMs']:>10.1f}  " + "  ".join(cells)
        if event["changed"]:
            line += "  <- " + ",".join(event["changed"])
        sys.stdout.write(line + "\n")
        sys.stdout.flush()

    def close() -> None:
        if csvHandle is not None:
            csvHandle.close()

    return emit, close


def emitWatchSummary(result: dict, fmt: str) -> None:
    details = result.get("details") or {}
    if fmt == "text":
        sys.stdout.write(
            f"[{result.get('status')}] watch: {result.get('summary')}"
            f"（间隔 {details.get('requestedIntervalMs')} ms，"
            f"耗时 {details.get('actualDurationMs')} ms，停止原因 {details.get('stopReason')}）\n"
        )
    else:
        sys.stdout.write(json.dumps(result, ensure_ascii=False, indent=2) + "\n")
    for error in result.get("errors", [])[:20]:
        sys.stderr.write(f"{error.get('code')}: {error.get('message')}\n")


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def buildParser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="memory.py",
        description="STM32H743 固件内存读取工具（ELF/DWARF/MAP + OpenOCD/pyOCD）",
        epilog="默认配置为脚本目录下的 memory.json；所有可调参数均来自 JSON。",
    )
    parser.add_argument("command", choices=COMMANDS, help="查询或读取命令")
    parser.add_argument("--config", metavar="FILE", default=None, help="替换默认 memory.json 的完整配置")
    parser.add_argument("--profile", metavar="NAME", default=None, help="选择命名任务，覆盖 defaults.profiles")
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = buildParser()
    args = parser.parse_args(argv)
    configPath = Path(args.config).resolve() if args.config else DEFAULT_CONFIG_PATH
    try:
        raw = loadConfigFile(configPath)
        config = validateConfig(raw, configPath)
        profileName, profile = selectProfile(config, args.command, args.profile)
        if args.command == "watch":
            emit, closeEmitter = buildWatchEmitter(profile, config)
            try:
                result = dispatch(args.command, profileName, profile, config, emit=emit)
            finally:
                closeEmitter()
            emitWatchSummary(result, config["output"]["format"])
            return exitCodeFor(result)
        result = dispatch(args.command, profileName, profile, config)
        emitResult(result, config["output"]["format"])
        return exitCodeFor(result)
    except ToolError as exc:
        result = errorResult(args.command, exc)
        emitResult(result, "json")
        return exc.exitCode
    except ImageError as exc:
        toolError = ImageToolError(exc.code, exc.message, details=exc.details)
        result = errorResult(args.command, toolError)
        emitResult(result, "json")
        return toolError.exitCode




if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "--pyocd-worker":
        raise SystemExit(pyocdWorkerMain())
    raise SystemExit(main())
