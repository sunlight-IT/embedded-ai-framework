import struct
import sys
import tempfile
import unittest
from pathlib import Path


TOOL_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TOOL_ROOT))

import memory_image


WORK_ROOT = TOOL_ROOT.parents[1]
DEBUG_ELF = WORK_ROOT / "build" / "Debug" / "STM32H743.elf"
DEBUG_MAP = WORK_ROOT / "build" / "Debug" / "STM32H743.map"
DEBUG_LD = WORK_ROOT / "STM32H743xx_FLASH.ld"

_EHDR_SIZE = 52
_PHDR_SIZE = 32
_SHDR_SIZE = 40

LINKER_FIXTURE = """
/* MEMORY 注释里的 INCLUDE 不应触发错误 */
MEMORY
{
  FLASH (rx)  : ORIGIN = 0x08000000, LENGTH = 1024K
  RAM   (xrw) : ORIGIN = 0x24000000, LENGTH = 64K
}
"""

MAP_FIXTURE = """Memory Configuration

Name             Origin             Length             Attributes
FLASH            0x08000000         0x00100000         xr
RAM              0x24000000         0x00010000         xrw
*default*        0x00000000         0xffffffff

Linker script and memory map

.text           0x08000000       0x40
                0x08000000                . = ALIGN (0x4)
 *(.text)
 .text          0x08000000       0x40 build/obj/foo.o
                0x08000000                mainVar
 *fill*         0x08000040        0x4
.data           0x24000000       0x20 load address 0x08000100
 *(.data)
 .data          0x24000000       0x20 build/obj/foo.o
.bss            0x24000020       0x40 load address 0x08000108
 *(.bss)
 .bss           0x24000020       0x40 build/obj/foo.o
.debug_info     0x00000000      0x100
 .debug_info    0x00000000       0x10 build/obj/foo.o
"""


def _align(value, alignment=4):
    return (value + alignment - 1) // alignment * alignment


def _buildElf(sectionDefs, segmentDefs, symbolDefs):
    """构造最小 32 位小端 ARM ET_EXEC ELF，供离线单测使用。"""

    sectionNames = [""] + [definition["name"] for definition in sectionDefs]
    sectionNames += [".symtab", ".strtab", ".shstrtab"]

    strtab = bytearray(b"\x00")
    nameOffsets = {}
    for symbol in symbolDefs:
        if symbol["name"] not in nameOffsets:
            nameOffsets[symbol["name"]] = len(strtab)
            strtab += symbol["name"].encode("utf-8") + b"\x00"

    def sectionIndexOf(target):
        if target == "ABS":
            return 0xFFF1
        return 1 + next(
            index for index, definition in enumerate(sectionDefs) if definition["name"] == target
        )

    def encodeSymbol(name, value, size, bind, symbolType, shndx):
        nameOffset = nameOffsets.get(name, 0) if name else 0
        info = ((bind << 4) | symbolType) & 0xFF
        return struct.pack("<IIIBBH", nameOffset, value, size, info, 0, shndx)

    locals_ = [symbol for symbol in symbolDefs if symbol.get("bind", 1) == 0]
    globals_ = [symbol for symbol in symbolDefs if symbol.get("bind", 1) != 0]
    firstGlobal = 1 + len(locals_)
    symtab = bytearray(encodeSymbol("", 0, 0, 0, 0, 0))
    for symbol in locals_ + globals_:
        symtab += encodeSymbol(
            symbol["name"],
            symbol.get("value", 0),
            symbol.get("size", 0),
            symbol.get("bind", 1),
            symbol.get("type", 1),
            sectionIndexOf(symbol.get("shndx", 0)),
        )

    shstrtab = bytearray(b"\x00")
    shstrOffsets = {}
    for name in sectionNames:
        if not name:
            shstrOffsets[name] = 0
            continue
        shstrOffsets[name] = len(shstrtab)
        shstrtab += name.encode("utf-8") + b"\x00"

    symtabIndex = len(sectionDefs) + 1
    strtabIndex = len(sectionDefs) + 2
    allDefs = [dict(definition) for definition in sectionDefs]
    allDefs.append(
        {
            "name": ".symtab",
            "type": 2,
            "flags": 0,
            "addr": 0,
            "data": bytes(symtab),
            "link": strtabIndex,
            "info": firstGlobal,
            "alignment": 4,
            "entsize": 16,
        }
    )
    allDefs.append(
        {
            "name": ".strtab",
            "type": 3,
            "flags": 0,
            "addr": 0,
            "data": bytes(strtab),
            "link": 0,
            "info": 0,
            "alignment": 1,
            "entsize": 0,
        }
    )
    allDefs.append(
        {
            "name": ".shstrtab",
            "type": 3,
            "flags": 0,
            "addr": 0,
            "data": bytes(shstrtab),
            "link": 0,
            "info": 0,
            "alignment": 1,
            "entsize": 0,
        }
    )

    body = bytearray(_EHDR_SIZE + _PHDR_SIZE * len(segmentDefs))
    offset = _align(len(body), 4)
    if len(body) < offset:
        body += b"\x00" * (offset - len(body))

    layout = []
    for definition in allDefs:
        payload = definition.get("data")
        if definition.get("type") == 8:
            sectionOffset = offset
            size = definition.get("size", 0)
        elif payload:
            offset = _align(offset, 4)
            if len(body) < offset:
                body += b"\x00" * (offset - len(body))
            sectionOffset = offset
            body += payload
            size = len(payload)
            offset += size
        else:
            sectionOffset = offset
            size = 0
        layout.append(dict(definition, offset=sectionOffset, size=size))

    layoutByName = {entry["name"]: entry for entry in layout}
    programHeaders = []
    for segment in segmentDefs:
        first = layoutByName[segment["sections"][0]]
        if "filesz" in segment:
            fileSize = segment["filesz"]
        else:
            fileSize = sum(
                layoutByName[name]["size"]
                for name in segment["sections"]
                if layoutByName[name]["type"] != 8
            )
        if "memsz" in segment:
            memorySize = segment["memsz"]
        else:
            memorySize = sum(layoutByName[name]["size"] for name in segment["sections"])
        programHeaders.append(
            struct.pack(
                "<IIIIIIII",
                1,
                first["offset"],
                first["addr"],
                segment["paddr"],
                fileSize,
                memorySize,
                segment["flags"],
                4,
            )
        )

    sectionHeaderOffset = _align(offset, 4)
    if len(body) < sectionHeaderOffset:
        body += b"\x00" * (sectionHeaderOffset - len(body))

    sectionHeaders = [struct.pack("<IIIIIIIIII", 0, 0, 0, 0, 0, 0, 0, 0, 0, 0)]
    for entry in layout:
        sectionHeaders.append(
            struct.pack(
                "<IIIIIIIIII",
                shstrOffsets[entry["name"]],
                entry["type"],
                entry.get("flags", 0),
                entry.get("addr", 0),
                entry["offset"],
                entry["size"],
                entry.get("link", 0),
                entry.get("info", 0),
                entry.get("alignment", 1),
                entry.get("entsize", 0),
            )
        )
    body += b"".join(sectionHeaders)

    ident = b"\x7fELF" + bytes([1, 1, 1, 0]) + b"\x00" * 8
    header = struct.pack(
        "<16sHHIIIIIHHHHHH",
        ident,
        2,
        40,
        1,
        0x08000000,
        _EHDR_SIZE,
        sectionHeaderOffset,
        0,
        _EHDR_SIZE,
        _PHDR_SIZE,
        len(programHeaders),
        _SHDR_SIZE,
        len(sectionHeaders),
        len(sectionNames) - 1,
    )
    body[0:_EHDR_SIZE] = header
    body[_EHDR_SIZE : _EHDR_SIZE + _PHDR_SIZE * len(programHeaders)] = b"".join(programHeaders)
    return bytes(body)


_TEST_SECTIONS = [
    {
        "name": ".text",
        "type": 1,
        "flags": 0x6,
        "addr": 0x08000000,
        "data": b"\xaa" * 0x40,
    },
    {
        "name": ".data",
        "type": 1,
        "flags": 0x3,
        "addr": 0x24000000,
        "data": b"\x11" * 0x20,
    },
    {
        "name": ".bss",
        "type": 8,
        "flags": 0x3,
        "addr": 0x24000020,
        "size": 0x40,
    },
    {
        "name": ".dup",
        "type": 1,
        "flags": 0x2,
        "addr": 0x08000020,
        "data": b"",
    },
    {
        "name": ".comment",
        "type": 1,
        "flags": 0,
        "addr": 0,
        "data": b"comment",
    },
]

_TEST_SEGMENTS = [
    {"sections": [".text"], "paddr": 0x08000000, "flags": 5},
    {"sections": [".data"], "paddr": 0x08000100, "flags": 6},
    {"sections": [".bss"], "paddr": 0x08000108, "flags": 6, "filesz": 0, "memsz": 0x40},
]

_TEST_SYMBOLS = [
    {"name": "mainVar", "value": 0x24000000, "size": 4, "bind": 1, "type": 1, "shndx": ".data"},
    {"name": "sharedName", "value": 0x24000004, "size": 4, "bind": 0, "type": 1, "shndx": ".data"},
    {"name": "sharedName", "value": 0x24000020, "size": 4, "bind": 0, "type": 1, "shndx": ".bss"},
    {"name": "thumbFunc", "value": 0x08000001, "size": 8, "bind": 1, "type": 2, "shndx": ".text"},
    {
        "name": "absoluteSym",
        "value": 0x12345678,
        "size": 4,
        "bind": 1,
        "type": 1,
        "shndx": "ABS",
    },
]


class FixtureMixin:
    def setUp(self):
        self._tempDir = tempfile.TemporaryDirectory()
        self.addCleanup(self._tempDir.cleanup)
        self.tempPath = Path(self._tempDir.name)

    def write(self, name, content):
        path = self.tempPath / name
        if isinstance(content, bytes):
            path.write_bytes(content)
        else:
            path.write_text(content, encoding="utf-8")
        return path

    def createElf(self, sections=None, segments=None, symbols=None):
        payload = _buildElf(
            sections if sections is not None else _TEST_SECTIONS,
            segments if segments is not None else _TEST_SEGMENTS,
            symbols if symbols is not None else _TEST_SYMBOLS,
        )
        return self.write("fixture.elf", payload)

    def createImage(self, mapText=MAP_FIXTURE, linkerText=LINKER_FIXTURE, **kwargs):
        elfPath = kwargs.pop("elfPath", None) or self.createElf()
        mapPath = self.write("fixture.map", mapText) if mapText is not None else None
        linkerPath = self.write("fixture.ld", linkerText) if linkerText is not None else None
        return memory_image.ImageIndex(elfPath, mapPath, linkerPath, **kwargs)


class ParseAddressTests(unittest.TestCase):
    def test_accepts_integer_and_hex_string_bounds(self):
        self.assertEqual(memory_image.parseAddress(0), 0)
        self.assertEqual(memory_image.parseAddress(0xFFFFFFFF), 0xFFFFFFFF)
        self.assertEqual(memory_image.parseAddress("0x08000000"), 0x08000000)
        self.assertEqual(memory_image.parseAddress("0X1f"), 0x1F)

    def test_rejects_invalid_values(self):
        for value in (-1, 0x100000000, "1234", "0x", "0x100000000", None, True, 1.5, b"0x10"):
            with self.subTest(value=value):
                with self.assertRaises(memory_image.ImageError) as context:
                    memory_image.parseAddress(value)
                self.assertEqual(context.exception.code, "invalid_address")

    def test_error_carries_details(self):
        with self.assertRaises(memory_image.ImageError) as context:
            memory_image.parseAddress("0xZZ")
        self.assertEqual(context.exception.details["value"], "0xZZ")


class ParseLinkerMemoryTests(unittest.TestCase):
    def test_parses_hex_decimal_and_suffixes(self):
        text = """
        /* MEMORY 关键字之外的内容 */
        MEMORY
        {
          DTCMRAM (xrw) : ORIGIN = 0x20000000, LENGTH = 128K
          BIG     (rw)  : ORIGIN = 268435456, LENGTH = 1M
          NOATTR        : ORIGIN = 0x30000000, LENGTH = 0x48000
        }
        """
        entries = memory_image.parseLinkerMemory(text, "fixture.ld")

        self.assertEqual([entry["name"] for entry in entries], ["DTCMRAM", "BIG", "NOATTR"])
        self.assertEqual(entries[0]["origin"], 0x20000000)
        self.assertEqual(entries[0]["length"], 128 * 1024)
        self.assertEqual(entries[0]["attributes"], "xrw")
        self.assertEqual(entries[1]["origin"], 0x10000000)
        self.assertEqual(entries[1]["length"], 1024 * 1024)
        self.assertEqual(entries[2]["attributes"], "")
        self.assertEqual(entries[2]["length"], 0x48000)
        self.assertEqual(entries[0]["line"], 5)

    def test_missing_memory_block_returns_empty(self):
        self.assertEqual(memory_image.parseLinkerMemory("ENTRY(Reset_Handler)"), [])

    def test_include_reports_file_and_line(self):
        text = "/* header */\nINCLUDE other.ld\nMEMORY { FLASH (rx) : ORIGIN = 0x0, LENGTH = 1K }"
        with self.assertRaises(memory_image.ImageError) as context:
            memory_image.parseLinkerMemory(text, "board.ld")
        error = context.exception
        self.assertEqual(error.code, "linker_unsupported")
        self.assertEqual(error.details["file"], "board.ld")
        self.assertEqual(error.details["line"], 2)

    def test_complex_expression_reports_line(self):
        text = "MEMORY\n{\n  RAM (xrw) : ORIGIN = 0x24000000, LENGTH = ORIGIN(RAM) + 0x1000\n}\n"
        with self.assertRaises(memory_image.ImageError) as context:
            memory_image.parseLinkerMemory(text, "board.ld")
        error = context.exception
        self.assertEqual(error.code, "linker_unsupported")
        self.assertEqual(error.details["line"], 3)
        self.assertIn("ORIGIN", error.details["expression"])

    def test_comments_do_not_trigger_include(self):
        text = "/* INCLUDE a.ld */\n// INCLUDE b.ld\nMEMORY { FLASH (rx) : ORIGIN = 0x08000000, LENGTH = 2M }"
        entries = memory_image.parseLinkerMemory(text)
        self.assertEqual(entries[0]["length"], 2 * 1024 * 1024)


class ParseMapMemoryConfigurationTests(unittest.TestCase):
    def test_skips_default_region(self):
        entries = memory_image.parseMapMemoryConfiguration(MAP_FIXTURE)

        self.assertEqual([entry["name"] for entry in entries], ["FLASH", "RAM"])
        self.assertEqual(entries[0]["origin"], 0x08000000)
        self.assertEqual(entries[0]["length"], 0x00100000)
        self.assertEqual(entries[1]["attributes"], "xrw")

    def test_missing_table_returns_empty(self):
        self.assertEqual(memory_image.parseMapMemoryConfiguration("no map here"), [])


class ParseMapOutputSectionsTests(unittest.TestCase):
    def test_parses_layout_and_filters_sections(self):
        sections = memory_image.parseMapOutputSections(MAP_FIXTURE)
        byName = {section["name"]: section for section in sections}

        self.assertEqual(set(byName), {".text", ".data", ".bss"})
        self.assertEqual(byName[".text"]["vma"], 0x08000000)
        self.assertEqual(byName[".text"]["size"], 0x40)
        self.assertEqual(byName[".text"]["fillBytes"], 4)
        self.assertEqual(byName[".text"]["inputs"][0]["object"], "build/obj/foo.o")
        self.assertEqual(byName[".data"]["lma"], 0x08000100)
        self.assertEqual(byName[".bss"]["lma"], 0x08000108)
        self.assertEqual(byName[".data"]["line"], 16)

    def test_handles_wrapped_names_fill_archive_and_zero_length(self):
        text = """Linker script and memory map

.text           0x08000000       0x40
 .text          0x08000000       0x40 build/foo.o
 *fill*         0x08000040        0x4
.rodata.long.name.that.wraps
                0x08000050       0x10
 .rodata.long.name.that.wraps
                0x08000050       0x10 build/libfoo.a(bar.o)
.zero           0x08000060        0x0

Discarded input sections

 .text          0x00000000        0x8 build/dead.o

.debug_info     0x00000000      0x100
"""
        sections = memory_image.parseMapOutputSections(text)
        byName = {section["name"]: section for section in sections}

        self.assertEqual(set(byName), {".text", ".rodata.long.name.that.wraps", ".zero"})
        self.assertEqual(byName[".rodata.long.name.that.wraps"]["vma"], 0x08000050)
        self.assertEqual(byName[".rodata.long.name.that.wraps"]["size"], 0x10)
        self.assertEqual(
            byName[".rodata.long.name.that.wraps"]["inputs"][0]["archiveMember"], "bar.o"
        )
        self.assertEqual(byName[".zero"]["size"], 0)
        self.assertEqual(byName[".text"]["fillBytes"], 4)


class SyntheticImageTests(FixtureMixin, unittest.TestCase):
    def test_section_vma_lma_and_nobits(self):
        image = self.createImage()
        sections = {section["name"]: section for section in image.elfSections()}

        self.assertEqual(sections[".text"]["vma"], 0x08000000)
        self.assertEqual(sections[".text"]["lma"], 0x08000000)
        self.assertEqual(sections[".data"]["vma"], 0x24000000)
        self.assertEqual(sections[".data"]["lma"], 0x08000100)
        self.assertEqual(sections[".data"]["initializedBytes"], 0x20)
        self.assertTrue(sections[".bss"]["noBits"])
        self.assertIsNone(sections[".bss"]["lma"])
        self.assertEqual(sections[".bss"]["initializedBytes"], 0)
        self.assertTrue(sections[".dup"]["zeroLength"])
        self.assertEqual(sections[".dup"]["size"], 0)
        self.assertFalse(sections[".comment"]["alloc"])

    def test_nobits_map_load_address_is_ignored_and_reported(self):
        image = self.createImage()
        issues = image.layoutIssues()
        nobitsIssues = [issue for issue in issues if issue["code"] == "nobits_load_address_ignored"]

        self.assertEqual(len(nobitsIssues), 1)
        self.assertEqual(nobitsIssues[0]["details"]["section"], ".bss")
        self.assertIsNone(
            next(section for section in image.elfSections() if section["name"] == ".bss")["lma"]
        )

    def test_totals_are_integers_without_double_counting(self):
        image = self.createImage()
        totals = image.imageSummary()["totals"]

        for key in ("flashInitBytes", "ramAllocatedBytes", "reservedBytes", "holeBytes"):
            self.assertIsInstance(totals[key], int)
        self.assertEqual(totals["flashInitBytes"], 0x60)
        self.assertEqual(totals["ramAllocatedBytes"], 0x60)
        self.assertEqual(totals["reservedBytes"], 0)

    def test_identity_and_summary_contract(self):
        image = self.createImage()
        identity = image.identity()
        summary = image.imageSummary()

        self.assertEqual(set(identity), {"elf", "map", "linkerScript"})
        self.assertEqual(len(identity["elf"]["sha256"]), 64)
        self.assertGreater(identity["elf"]["size"], 0)
        self.assertEqual(summary["imageIdentity"], "unverified")
        self.assertEqual(summary["entryPoint"], "0x8000000")
        self.assertIn("architecture", summary)
        self.assertIn("segments", summary)
        self.assertTrue(summary["sections"])

    def test_regions_and_classification(self):
        image = self.createImage()
        regions = image.regionSummary()
        names = {region["name"] for region in regions["regions"]}

        self.assertEqual(names, {"FLASH", "RAM"})
        self.assertEqual(regions["heapStack"]["reservedBytes"], 0)
        self.assertEqual(image.classify(0x08000010)["kind"], "flash")
        self.assertEqual(image.classify(0x24000030)["kind"], "ram")
        self.assertEqual(image.classify(0x24000030)["region"], "RAM")
        self.assertEqual(image.classify(0x24010000)["kind"], "unknown")
        self.assertEqual(image.classify("0x2400ffff")["kind"], "ram")

    def test_builtin_mmio_ranges(self):
        image = self.createImage()

        for address, region in (
            (0x40000000, "peripherals"),
            (0x5FFFFFFF, "peripherals"),
            (0xE000ED00, "cortex-m-scs"),
            (0xE00FFFFF, "cortex-m-scs"),
        ):
            with self.subTest(address=address):
                result = image.classify(address)
                self.assertEqual(result["kind"], "mmio")
                self.assertEqual(result["region"], region)
                self.assertTrue(result["builtin"])
                self.assertEqual(result["source"], "builtin")

        self.assertEqual(image.classify(0x60000000)["kind"], "unknown")
        self.assertEqual(image.classify(0xE0100000)["kind"], "unknown")

    def test_custom_regions_take_precedence(self):
        image = self.createImage(
            extraRegions=[
                {"name": "extSdram", "start": "0xC0000000", "size": 0x10000, "kind": "ram"},
                {"name": "extMmio", "start": 0x60000000, "size": 0x1000, "kind": "mmio"},
            ]
        )
        regions = image.regionSummary()

        self.assertEqual([region["name"] for region in regions["customRegions"]], ["extSdram", "extMmio"])
        result = image.classify(0xC0000010)
        self.assertEqual(result["kind"], "ram")
        self.assertEqual(result["region"], "extSdram")
        self.assertEqual(result["source"], "custom")
        self.assertFalse(result["builtin"])
        mmio = image.classify(0x60000010)
        self.assertEqual(mmio["kind"], "mmio")
        self.assertEqual(mmio["region"], "extMmio")

    def test_invalid_custom_regions_are_rejected(self):
        cases = [
            [{"name": "x", "start": 0x1000, "size": 0, "kind": "ram"}],
            [{"name": "x", "start": 0x1000, "size": 0x10, "kind": "rom"}],
            [{"name": "x", "start": 0xFFFFFFF0, "size": 0x20, "kind": "ram"}],
            [
                {"name": "x", "start": 0x1000, "size": 0x10, "kind": "ram"},
                {"name": "x", "start": 0x2000, "size": 0x10, "kind": "ram"},
            ],
        ]
        for extraRegions in cases:
            with self.subTest(extraRegions=extraRegions):
                with self.assertRaises(memory_image.ImageError) as context:
                    self.createImage(extraRegions=extraRegions)
                self.assertEqual(context.exception.code, "invalid_region")

    def test_classify_rejects_invalid_size(self):
        image = self.createImage()
        with self.assertRaises(memory_image.ImageError) as context:
            image.classify(0x24000000, 0)
        self.assertEqual(context.exception.code, "invalid_size")

    def test_symbol_candidates_and_ambiguous_statics(self):
        image = self.createImage()
        result = image.symbolCandidates("^sharedName$")

        self.assertFalse(result["dwarfAvailable"])
        self.assertEqual(result["count"], 2)
        self.assertEqual([symbol["section"] for symbol in result["symbols"]], [".data", ".bss"])
        self.assertEqual(image.resolve("sharedName")["status"], "ambiguous_symbol")
        self.assertIsNone(result["symbols"][0].get("cu"))

    def test_thumb_and_absolute_symbols(self):
        image = self.createImage()

        thumb = image.resolve("thumbFunc")
        self.assertEqual(thumb["status"], "resolved")
        self.assertEqual(thumb["candidates"][0]["address"], "0x8000000")
        self.assertTrue(thumb["candidates"][0]["thumb"])

        absolute = image.resolve("absoluteSym")
        self.assertEqual(absolute["status"], "resolved")
        self.assertEqual(absolute["candidates"][0]["address"], "0x12345678")
        self.assertEqual(absolute["candidates"][0]["section"], "ABS")

    def test_resolve_statuses_without_dwarf(self):
        image = self.createImage()

        self.assertEqual(image.resolve("mainVar")["status"], "resolved")
        self.assertEqual(image.resolve("missingSymbol")["status"], "not_found")
        self.assertEqual(image.resolve("mainVar.field")["status"], "unsupported")
        self.assertEqual(image.resolve("mainVar->")["status"], "unsupported")
        self.assertEqual(image.resolve("mainVar[0]")["status"], "unsupported")

    def test_symbol_pattern_errors(self):
        image = self.createImage()
        with self.assertRaises(memory_image.ImageError) as context:
            image.symbolCandidates("[")
        self.assertEqual(context.exception.code, "invalid_pattern")

    def test_layout_conflict_raises_image_mismatch(self):
        badMap = MAP_FIXTURE.replace(".data           0x24000000", ".data           0x24000004")
        with self.assertRaises(memory_image.ImageError) as context:
            self.createImage(mapText=badMap)
        error = context.exception
        self.assertEqual(error.code, "image_mismatch")
        self.assertEqual(error.details["section"], ".data")
        self.assertEqual(error.details["elf"]["vma"], "0x24000000")
        self.assertEqual(error.details["map"]["vma"], "0x24000004")

    def test_allow_partial_image_degrades_to_elf(self):
        image = memory_image.ImageIndex(
            self.createElf(), None, None, allowPartialImage=True
        )
        issues = image.layoutIssues()

        self.assertFalse(image.hasDwarf())
        self.assertTrue(any(issue["code"] == "image_incomplete" for issue in issues))
        self.assertEqual(image.regionSummary()["regions"][0]["source"], "elf")
        self.assertEqual(image.classify(0x24000000)["kind"], "ram")
        self.assertEqual(image.classify(0x08000000)["kind"], "flash")

    def test_unreadable_elf_reports_image_unreadable(self):
        badElf = self.write("bad.elf", b"not an elf image")
        with self.assertRaises(memory_image.ImageError) as context:
            memory_image.ImageIndex(badElf, None, None, allowPartialImage=True)
        self.assertEqual(context.exception.code, "image_unreadable")

    def test_missing_map_or_linker_requires_partial_flag(self):
        with self.assertRaises(memory_image.ImageError) as context:
            memory_image.ImageIndex(self.createElf(), None, None)
        error = context.exception
        self.assertEqual(error.code, "image_incomplete")
        self.assertEqual(set(error.details["missing"]), {"map", "linkerScript"})
        self.assertFalse(error.details["allowPartialImage"])

    def test_missing_map_file_requires_partial_flag(self):
        linkerPath = self.write("fixture.ld", LINKER_FIXTURE)
        with self.assertRaises(memory_image.ImageError) as context:
            memory_image.ImageIndex(
                self.createElf(), self.tempPath / "missing.map", linkerPath
            )
        self.assertEqual(context.exception.code, "image_incomplete")

    def test_linker_unsupported_is_partial_failure(self):
        linkerText = "INCLUDE other.ld\nMEMORY { FLASH (rx) : ORIGIN = 0x08000000, LENGTH = 1M }"
        with self.assertRaises(memory_image.ImageError) as context:
            self.createImage(linkerText=linkerText)
        self.assertEqual(context.exception.code, "image_incomplete")
        self.assertEqual(context.exception.details["errors"][0]["code"], "linker_unsupported")

        image = self.createImage(linkerText=linkerText, allowPartialImage=True)
        codes = [issue["code"] for issue in image.layoutIssues()]
        self.assertIn("image_incomplete", codes)

    def test_unrecognized_map_is_partial_failure(self):
        with self.assertRaises(memory_image.ImageError) as context:
            self.createImage(mapText="this is not a GNU ld map")
        self.assertEqual(context.exception.code, "image_incomplete")

        image = self.createImage(mapText="this is not a GNU ld map", allowPartialImage=True)
        codes = [issue["code"] for issue in image.layoutIssues()]
        self.assertIn("image_incomplete", codes)


class RealFirmwareIntegrationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if not (DEBUG_ELF.is_file() and DEBUG_MAP.is_file() and DEBUG_LD.is_file()):
            raise unittest.SkipTest("缺少 build/Debug 固件产物，跳过集成用例")
        cls.image = memory_image.ImageIndex(DEBUG_ELF, DEBUG_MAP, DEBUG_LD)

    def test_image_summary_exposes_layout_and_totals(self):
        summary = self.image.imageSummary()

        self.assertTrue(summary["sections"])
        self.assertTrue(summary["segments"])
        self.assertGreater(summary["totals"]["flashInitBytes"], 0)
        self.assertGreater(summary["totals"]["ramAllocatedBytes"], 0)
        self.assertEqual(summary["imageIdentity"], "unverified")
        dataSection = next(section for section in summary["sections"] if section["name"] == ".data")
        self.assertEqual(dataSection["region"], "RAM")
        self.assertTrue(dataSection["lma"].startswith("0x8"))
        bssSection = next(section for section in summary["sections"] if section["name"] == ".bss")
        self.assertIsNone(bssSection["lma"])
        self.assertTrue(bssSection["noBits"])

    def test_region_summary_contains_ram_and_flash(self):
        regions = self.image.regionSummary()
        names = {region["name"] for region in regions["regions"]}

        self.assertIn("RAM", names)
        self.assertIn("FLASH", names)
        self.assertEqual(regions["heapStack"]["heapSize"], 0x200)
        self.assertEqual(regions["heapStack"]["stackSize"], 0x800)

    def test_symbol_candidates_include_expected_variables(self):
        result = self.image.symbolCandidates("scht16t|uartDmaBuf|comRxDiag")
        names = {symbol["name"] for symbol in result["symbols"]}

        self.assertTrue({"scht16t", "uartDmaBuf", "comRxDiag"} <= names)
        self.assertTrue(result["dwarfAvailable"])
        scht16t = next(symbol for symbol in result["symbols"] if symbol["name"] == "scht16t")
        self.assertIn("cu", scht16t)
        self.assertIn("source", scht16t)
        self.assertIn("dieOffset", scht16t)

    def test_resolve_struct_array_and_mmio(self):
        # 不硬编码变量地址：固件重编译后符号地址会整体漂移（2026-12-02 回退
        # RTEdbg 后重编译即由 0x24019b32 变为 0x2401ae92）。这里断言解析
        # 结果落在 AXI SRAM 且被分类为 ram，才是可长期成立的契约。
        member = self.image.resolve("scht16t.counter")
        self.assertEqual(member["status"], "resolved")
        memberAddress = int(member["candidates"][0]["address"], 16)
        self.assertTrue(0x24000000 <= memberAddress < 0x24080000, hex(memberAddress))
        self.assertEqual(self.image.classify(memberAddress)["kind"], "ram")
        self.assertEqual(member["candidates"][0]["storage"], "static")

        element = self.image.resolve("comRxDiag[0]")
        self.assertEqual(element["status"], "resolved")
        elementAddress = int(element["candidates"][0]["address"], 16)
        self.assertTrue(0x24000000 <= elementAddress < 0x24080000, hex(elementAddress))
        self.assertEqual(self.image.classify(elementAddress)["kind"], "ram")

        self.assertEqual(self.image.resolve("scht16t.nope")["status"], "not_found")
        self.assertEqual(self.image.classify(0x300224C0)["kind"], "ram")
        self.assertEqual(self.image.classify(0xE000ED00)["kind"], "mmio")

    def test_resolve_source_selects_compilation_unit(self):
        self.assertTrue(self.image.hasDwarf())

        selected = self.image.resolve("scht16t", source="sch16tk10.h")
        self.assertEqual(selected["status"], "resolved")

        missing = self.image.resolve("scht16t", source="no_such_unit.c")
        self.assertEqual(missing["status"], "not_found")
        self.assertEqual(missing["errors"][0]["code"], "source_not_found")


if __name__ == "__main__":
    unittest.main()
