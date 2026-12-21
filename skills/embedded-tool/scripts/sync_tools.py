#!/usr/bin/env python3
"""Keep the bundled tool/ master copy aligned with a project's tool/ tree.

The skill owns assets/tool/ as the portable master. A project may keep its own
tool/ tree. This script reports drift and can copy text files in either
direction. Binary caches (__pycache__, *.pyc) are always excluded, and so is
telemetry decoding (tlm/), which is project-owned since it was extracted from
this skill.

Usage:
    python sync_tools.py --from-project <project> --check
    python sync_tools.py --from-project <project> --apply
    python sync_tools.py --to-project <project> --check
    python sync_tools.py --to-project <project> --apply
"""

from __future__ import annotations

import argparse
import hashlib
import sys
from pathlib import Path

SKILL_DIR = Path(__file__).resolve().parent.parent
MASTER = SKILL_DIR / "assets" / "tool"
EXCLUDE_DIRS = {"__pycache__"}
# Telemetry decoding is no longer shipped with this skill: it was extracted on
# 2026-12-07 and the project-side tool/tlm tree became the only copy. Projects
# may keep their own tlm directory, so it must not be reported as drift.
# clangd/ and codegraph/ are standalone skill tools since v2.6.0; project-side
# copies are synced explicitly, never silently adopted as the master.
IGNORE_REL_PREFIXES = ("tlm/",)
IGNORE_REL_FILES = {"tests/test_tlm_contract.py"}


def configure_stdout():
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, ValueError):
        pass


def snapshot(root):
    if not root.is_dir():
        raise RuntimeError("Not a directory: %s" % root)
    result = {}
    for path in root.rglob("*"):
        if not path.is_file():
            continue
        if any(part in EXCLUDE_DIRS for part in path.relative_to(root).parts):
            continue
        if path.suffix in (".pyc", ".pyo"):
            continue
        rel = path.relative_to(root).as_posix()
        if rel.startswith(IGNORE_REL_PREFIXES) or rel in IGNORE_REL_FILES:
            continue
        data = path.read_bytes()
        result[rel] = hashlib.sha256(data).hexdigest()
    return result


def compare(source, target):
    added = sorted(set(source) - set(target))
    removed = sorted(set(target) - set(source))
    changed = sorted(k for k in set(source) & set(target) if source[k] != target[k])
    return added, removed, changed


def apply_copy(src_root, dst_root, rels):
    for rel in rels:
        source = src_root / rel
        destination = dst_root / rel
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_bytes(source.read_bytes())


def main():
    configure_stdout()
    parser = argparse.ArgumentParser(add_help=True)
    direction = parser.add_mutually_exclusive_group(required=True)
    direction.add_argument("--from-project", metavar="DIR", help="Project tool/ is the source; master is the target")
    direction.add_argument("--to-project", metavar="DIR", help="Master is the source; project tool/ is the target")
    parser.add_argument("--tool-subdir", default="tool", help="Project-side directory name (default: tool)")
    parser.add_argument("--check", action="store_true", help="Report only (default)")
    parser.add_argument("--apply", action="store_true", help="Actually copy files")
    args = parser.parse_args()

    try:
        project_root = Path(args.from_project or args.to_project).resolve()
        project_tool = project_root / args.tool_subdir
        if args.from_project:
            src, dst, label = project_tool, MASTER, "project -> master"
        else:
            src, dst, label = MASTER, project_tool, "master -> project"

        source_files = snapshot(src)
        target_files = snapshot(dst) if dst.is_dir() else {}
        added, removed, changed = compare(source_files, target_files)
        todo = added + changed

        print("[sync] direction : %s" % label)
        print("[sync] source    : %s (%d files)" % (src, len(source_files)))
        print("[sync] target    : %s (%d files)" % (dst, len(target_files)))
        print("[sync] add %d, update %d, target-only %d" % (len(added), len(changed), len(removed)))
        for rel in added[:10]:
            print("       + %s" % rel)
        for rel in changed[:10]:
            print("       ~ %s" % rel)
        for rel in removed[:10]:
            print("       - target only: %s" % rel)
        if len(todo) > 10:
            print("       ... %d more" % (len(todo) - 10))

        if args.apply:
            if not src.is_dir():
                raise RuntimeError("Source directory missing: %s" % src)
            apply_copy(src, dst, todo)
            print("[sync] applied %d file(s)" % len(todo))
        else:
            print("[sync] check only; pass --apply to copy")
        return 0
    except RuntimeError as error:
        print("[sync] FAILED: %s" % error)
        return 1


if __name__ == "__main__":
    sys.exit(main())
