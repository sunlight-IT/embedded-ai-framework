#!/usr/bin/env python3
"""Verify that the bundled skill's CHANGELOG matches its current files.

The manifest is a content digest over every skill file except CHANGELOG.md
itself. Changing a skill file without adding a new CHANGELOG entry therefore
breaks the check, which is what makes the log travel with the skill rather
than rely on discipline.

Usage:
  python check_skill_log.py                      # check the skill directory
  python check_skill_log.py --show               # print the current manifest
  python check_skill_log.py --zip <skill.zip>    # check a packaged skill
  python check_skill_log.py --skill <dir>        # check a copied skill
"""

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
    if name in EXCLUDED_NAMES:
        return False
    if any(name.endswith(suffix) for suffix in EXCLUDED_SUFFIXES):
        return False
    return True


def digest(files):
    """files: iterable of (relative_path, bytes). Returns (hash, file_count)."""
    items = sorted(
        (normalise(rel), data) for rel, data in files if included(normalise(rel))
    )
    acc = hashlib.sha256()
    for rel, data in items:
        acc.update(rel.encode("utf-8"))
        acc.update(b"\0")
        acc.update(hashlib.sha256(data).hexdigest().encode("ascii"))
        acc.update(b"\n")
    return acc.hexdigest()[:HASH_LEN], len(items)


def read_skill_dir(skill_dir):
    files = []
    for path in sorted(skill_dir.rglob("*")):
        if path.is_file():
            files.append((path.relative_to(skill_dir).as_posix(), path.read_bytes()))
    changelog = (skill_dir / CHANGELOG_NAME).read_text(encoding="utf-8-sig")
    skill_md = (skill_dir / "SKILL.md").read_text(encoding="utf-8-sig")
    return files, changelog, skill_md


def read_skill_zip(zip_path):
    files = []
    changelog = None
    skill_md = None
    with zipfile.ZipFile(zip_path) as archive:
        for info in archive.infolist():
            if info.is_dir():
                continue
            name = normalise(info.filename)
            # package_skill.py stores arcnames as "<skill-name>/<rel>".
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
    """CHANGELOG is newest-first. Returns (version, manifest, block)."""
    matches = list(VERSION_RE.finditer(changelog))
    if not matches:
        return None, None, None
    first = matches[0]
    end = matches[1].start() if len(matches) > 1 else len(changelog)
    block = changelog[first.start():end]
    found = MANIFEST_RE.search(block)
    return first.group(1), (found.group(1) if found else None), block


def frontmatter_version(skill_md):
    found = FRONTMATTER_VERSION_RE.search(skill_md or "")
    return found.group(1) if found else None


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--skill", help="Skill directory (default: parent of scripts/)")
    parser.add_argument("--zip", dest="zip_path", help="Check a packaged .zip instead")
    parser.add_argument("--show", action="store_true", help="Print manifest and exit")
    args = parser.parse_args()

    skill_dir = Path(args.skill).resolve() if args.skill else Path(__file__).resolve().parent.parent
    label = "directory"
    try:
        if args.zip_path:
            files, changelog, skill_md = read_skill_zip(Path(args.zip_path).resolve())
            label = "zip"
        else:
            files, changelog, skill_md = read_skill_dir(skill_dir)
    except (OSError, KeyError, ValueError, zipfile.BadZipFile) as error:
        print("[log] cannot read skill source: %s" % error)
        return 2

    current, count = digest(files)
    print("[log] source: %s" % label)
    print("[log] files hashed: %d (CHANGELOG.md excluded)" % count)
    print("[log] manifest: %s" % current)

    if args.show:
        return 0

    if changelog is None:
        print("[log] FAIL: CHANGELOG.md is missing from the skill package")
        return 1

    version, recorded, _ = latest_entry(changelog)
    declared = frontmatter_version(skill_md)
    problems = []

    if version is None:
        problems.append("CHANGELOG.md has no '## vX.Y.Z' version heading")
    if recorded is None:
        problems.append("newest CHANGELOG entry has no 'manifest:' line")
    elif recorded.lower() != current:
        problems.append(
            "manifest mismatch: CHANGELOG says %s, files hash to %s. "
            "Skill files changed without a new CHANGELOG entry." % (recorded, current)
        )
    if declared is None:
        problems.append("SKILL.md frontmatter has no version")
    elif version and declared != version:
        problems.append(
            "version mismatch: SKILL.md says %s, CHANGELOG newest is v%s" % (declared, version)
        )

    if problems:
        for problem in problems:
            print("[log] FAIL: %s" % problem)
        print("[log] fix: add a newest-first '## vX.Y.Z' entry to CHANGELOG.md, "
              "paste the manifest above, and bump SKILL.md version to match.")
        return 1

    print("[log] OK: v%s matches manifest %s; log travels with the skill." % (version, current))
    return 0


if __name__ == "__main__":
    sys.exit(main())
