#!/usr/bin/env python3
"""Verify that this skill's CHANGELOG matches its current files.

Independent implementation of the project-level skill log guardrail: the
manifest is a content digest over every skill file except CHANGELOG.md.
Editing any skill file without adding a newest-first CHANGELOG entry breaks
the check, so the log travels with the skill instead of relying on memory.

Usage:
  python check_skill_log.py                  # check the skill directory
  python check_skill_log.py --show           # print the current manifest
  python check_skill_log.py --zip <file>     # check a packaged zip
  python check_skill_log.py --skill <dir>    # check a copied skill
"""
from __future__ import annotations

import argparse
import hashlib
import re
import sys
import zipfile
from pathlib import Path

CHANGELOG_NAME = "CHANGELOG.md"
EXCLUDED_NAMES = {CHANGELOG_NAME, ".DS_Store", "Thumbs.db"}
EXCLUDED_SUFFIXES = (".pyc", ".zip")
HASH_LEN = 16

VERSION_RE = re.compile(r"^##\s+v?(\d+\.\d+\.\d+)\b", re.M)
MANIFEST_RE = re.compile(r"manifest:\s*`?([0-9a-fA-F]{16,64})`?", re.I)
FRONTMATTER_VERSION_RE = re.compile(r'^version:\s*["\']?(\d+\.\d+\.\d+)', re.M)


def normalise(rel):
    return rel.replace("\\", "/")


def included(rel):
    parts = normalise(rel).split("/")
    if any(part == "__pycache__" for part in parts):
        return False
    name = parts[-1]
    if name in EXCLUDED_NAMES or any(name.endswith(s) for s in EXCLUDED_SUFFIXES):
        return False
    return True


def digest(files):
    items = sorted((normalise(rel), data) for rel, data in files
                   if included(normalise(rel)))
    acc = hashlib.sha256()
    for rel, data in items:
        acc.update(rel.encode("utf-8"))
        acc.update(b"\0")
        acc.update(hashlib.sha256(data).hexdigest().encode("ascii"))
        acc.update(b"\n")
    return acc.hexdigest()[:HASH_LEN], len(items)


def read_dir(skill_dir):
    files = [(p.relative_to(skill_dir).as_posix(), p.read_bytes())
             for p in sorted(skill_dir.rglob("*")) if p.is_file()]
    return files, (skill_dir / CHANGELOG_NAME).read_text(encoding="utf-8-sig"), \
        (skill_dir / "SKILL.md").read_text(encoding="utf-8-sig")


def read_zip(zip_path):
    files, changelog, skill_md = [], None, None
    with zipfile.ZipFile(zip_path) as archive:
        for info in archive.infolist():
            if info.is_dir():
                continue
            name = normalise(info.filename)
            rel = name.split("/", 1)[1] if "/" in name else name
            data = archive.read(info)
            if rel == CHANGELOG_NAME:
                changelog = data.decode("utf-8-sig")
                continue
            files.append((rel, data))
            if rel == "SKILL.md":
                skill_md = data.decode("utf-8-sig")
    return files, changelog, skill_md


def latest_entry(changelog):
    matches = list(VERSION_RE.finditer(changelog or ""))
    if not matches:
        return None, None
    first = matches[0]
    end = matches[1].start() if len(matches) > 1 else len(changelog)
    found = MANIFEST_RE.search(changelog[first.start():end])
    return first.group(1), (found.group(1) if found else None)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--skill", help="skill directory (default: parent of scripts/)")
    parser.add_argument("--zip", dest="zip_path", help="check a packaged .zip")
    parser.add_argument("--show", action="store_true", help="print manifest and exit")
    args = parser.parse_args()

    skill_dir = Path(args.skill).resolve() if args.skill else Path(__file__).resolve().parent.parent
    try:
        if args.zip_path:
            files, changelog, skill_md = read_zip(Path(args.zip_path).resolve())
            label = "zip"
        else:
            files, changelog, skill_md = read_dir(skill_dir)
            label = "directory"
    except (OSError, KeyError, ValueError, zipfile.BadZipFile) as error:
        print("[log] cannot read skill source: %s" % error)
        return 2

    current, count = digest(files)
    print("[log] source: %s" % label)
    print("[log] files hashed: %d (CHANGELOG.md excluded)" % count)
    print("[log] manifest: %s" % current)
    if args.show:
        return 0

    version, recorded = latest_entry(changelog) if changelog else (None, None)
    declared = FRONTMATTER_VERSION_RE.search(skill_md or "")
    declared = declared.group(1) if declared else None
    problems = []
    if changelog is None:
        problems.append("CHANGELOG.md is missing")
    if version is None:
        problems.append("CHANGELOG.md has no '## vX.Y.Z' heading")
    if recorded is None:
        problems.append("newest CHANGELOG entry has no 'manifest:' line")
    elif recorded.lower() != current:
        problems.append("manifest mismatch: log says %s, files hash to %s"
                        % (recorded, current))
    if declared is None:
        problems.append("SKILL.md frontmatter has no version")
    elif version and declared != version:
        problems.append("version mismatch: SKILL.md %s vs CHANGELOG v%s"
                        % (declared, version))
    if problems:
        for problem in problems:
            print("[log] FAIL: %s" % problem)
        return 1
    print("[log] OK: v%s matches manifest %s" % (version, current))
    return 0


if __name__ == "__main__":
    sys.exit(main())
