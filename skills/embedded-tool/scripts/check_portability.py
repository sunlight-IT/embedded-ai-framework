#!/usr/bin/env python3
"""Report project/chip anchors embedded in the bundled tool/ source.

Configuration-driven values are handled by init_project.py and are listed as
"covered". Values compiled into Python source cannot be changed by a JSON
manifest; they are listed as "source anchor" with the exact location and the
remediation to apply before reusing the skill on a different chip or project.

Usage:
    python check_portability.py
    python check_portability.py --json
    python check_portability.py --root <project>
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

SKILL_DIR = Path(__file__).resolve().parent.parent
ASSETS = SKILL_DIR / "assets" / "tool"

COVERED = [
    ("Project root, CMakeLists, build dir, ELF/HEX/MAP names", "project.json: paths / artifacts"),
    ("Build presets and standalone clangd flags", "project.json: modes.presets / clangd.config"),
    ("Probe adapter, target cfg, GDB/TCL/telnet ports", "project.json: probe"),
    ("RTT symbol, search window, TCP ports, channels, log names", "project.json: rtt"),
    ("Memory profiles, linker script, memory regions", "project.json: memory"),
    ("verify.py tool_root and stage config paths", "rendered verify.json"),
]

SOURCE_ANCHORS = [
    ("build/build.py", r'cfg\.get\("project_name", "STM32H743"\)',
     "Fallback project name", "Harmless when project.json supplies projectName; neutralise the literal when rebranding."),
    ("build/check_dma_layout.py", r"0x30020000|0x30000000|0x38000000|DMA_SYMBOLS|STM32H743\.elf",
     "Chip SRAM window, DMA symbol list, ELF name", "Replace the constants or leave this capability disabled (default)."),
    ("rtt/rtt.py", r'rtt_log\.txt|default_adapter="stlink"|"SEGGER RTT"',
     "Source-level defaults", "Overridden by the rendered rtt.json; keep as fallback only."),
    ("memory/memory.py", r'ADAPTERS = |BACKENDS = |stm32h743xx|0x08000000|BUILTIN_MMIO',
     "Adapter/backend whitelist, default chip, built-in MMIO ranges",
     "Widen the whitelist or supply matching values before using a non-STM32 probe."),
    ("tool/tests/*contract*.py", r"parents\[2\]|Usr/|cmake/",
     "Project contract tests", "Do not run these against another project; replace with that project's contracts."),
]

GENERIC_PATTERNS = [
    ("chip identifier", re.compile(r"STM32H743|stm32h743", re.I)),
    ("hardcoded address", re.compile(r"0x[23][0-9A-Fa-f]{7}")),
    ("port number", re.compile(r"\b(?:3333|4444|6666|9091|9093)\b")),
]


def configure_stdout():
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, ValueError):
        pass


def scan_counts():
    counts = {name: 0 for name, _ in GENERIC_PATTERNS}
    files = 0
    for path in ASSETS.rglob("*"):
        if not path.is_file() or path.suffix not in (".py", ".json", ".md", ".ld", ".txt"):
            continue
        if "__pycache__" in path.parts:
            continue
        text = path.read_text(encoding="utf-8", errors="replace")
        files += 1
        for name, pattern in GENERIC_PATTERNS:
            counts[name] += len(pattern.findall(text))
    return files, counts


def anchor_hits():
    hits = []
    for rel, pattern, title, remedy in SOURCE_ANCHORS:
        regex = re.compile(pattern)
        matched = []
        for path in ASSETS.rglob("*"):
            if not path.is_file() or path.suffix != ".py":
                continue
            if "__pycache__" in path.parts:
                continue
            candidate = path.relative_to(ASSETS).as_posix()
            if rel.endswith("*contract*.py"):
                if "contract" not in candidate:
                    continue
            elif rel != candidate and not candidate.endswith(rel):
                continue
            for number, line in enumerate(path.read_text(encoding="utf-8", errors="replace").splitlines(), 1):
                if regex.search(line):
                    matched.append("%s:%d" % (candidate, number))
                    if len(matched) >= 4:
                        break
            if len(matched) >= 4:
                break
        hits.append({"location": rel, "title": title, "present": bool(matched),
                     "examples": matched, "remedy": remedy})
    return hits


def main():
    configure_stdout()
    parser = argparse.ArgumentParser(add_help=True)
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--root", default=None, help="Optional project root, only used to report whether a manifest exists")
    args = parser.parse_args()

    files, counts = scan_counts()
    hits = anchor_hits()
    manifest = None
    if args.root:
        candidate = (Path(args.root).resolve() / ".embedded-tool" / "project.json")
        manifest = {"path": str(candidate), "exists": candidate.is_file()}

    report = {
        "bundledToolFiles": files,
        "genericCounts": counts,
        "coveredByConfig": [{"item": item, "where": where} for item, where in COVERED],
        "sourceAnchors": hits,
        "manifest": manifest,
        "verdict": "Configuration-driven portability is in place; %d source anchors still require manual adaptation for a different chip." % sum(1 for h in hits if h["present"]),
    }

    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0

    print("[portability] bundled tool text files: %d" % files)
    print("[portability] generic literal counts: %s" % ", ".join("%s=%d" % kv for kv in counts.items()))
    print("[portability] covered by project.json / rendered configs:")
    for item, where in COVERED:
        print("    - %-62s %s" % (item, where))
    print("[portability] source anchors (not configurable through JSON):")
    for hit in hits:
        state = "PRESENT" if hit["present"] else "absent"
        print("    - [%s] %-24s %s" % (state, hit["location"], hit["title"]))
        if hit["examples"]:
            print("        at %s" % ", ".join(hit["examples"]))
        print("        fix: %s" % hit["remedy"])
    if manifest:
        print("[portability] project manifest: %s (%s)" % (
            manifest["path"], "found" if manifest["exists"] else "missing"))
    print("[portability] %s" % report["verdict"])
    return 0


if __name__ == "__main__":
    sys.exit(main())
