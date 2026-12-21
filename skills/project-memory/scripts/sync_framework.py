#!/usr/bin/env python3
"""Synchronize the framework release snapshot from its single maintenance source.

Maintenance source: any repository's ``tool/project_memory/`` directory.
Install snapshot:   ``<skill>/assets/framework/`` (shipped with this skill).

The snapshot is generated, never hand-edited. The maintenance source stays the
only place where framework code and docs are edited; this script makes drift
detectable by comparing bytes and by running the framework's own package check.

Usage:
  python sync_framework.py --source <path-to-tool/project_memory>            # verify
  python sync_framework.py --source <path-to-tool/project_memory> --sync     # rebuild
  python sync_framework.py --source <path> --skill <skill-dir> --sync
"""
from __future__ import annotations

import argparse
import hashlib
import json
import shutil
import subprocess
import sys
from pathlib import Path

EXCLUDED_NAMES = {".DS_Store", "Thumbs.db"}
EXCLUDED_SUFFIXES = (".pyc", ".zip")


def published(root: Path):
    out = []
    for path in root.rglob("*"):
        if not path.is_file():
            continue
        parts = path.relative_to(root).parts
        if any(part == "__pycache__" or part.startswith(".") for part in parts):
            continue
        if path.suffix in EXCLUDED_SUFFIXES or ".tmp-" in path.name \
                or path.name in EXCLUDED_NAMES:
            continue
        out.append((path.relative_to(root).as_posix(), path))
    return sorted(out, key=lambda item: item[0].encode("utf-8"))


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def verify_package(snapshot: Path):
    cli = snapshot / "project_memory.py"
    if not cli.is_file():
        return {"ok": False, "reason": "snapshot has no project_memory.py"}
    result = subprocess.run(
        [sys.executable, str(cli), "verify-package", "--package-dir", str(snapshot)],
        capture_output=True, text=True, encoding="utf-8", errors="replace")
    try:
        payload = json.loads(result.stdout)
    except ValueError:
        payload = {}
    return {"ok": result.returncode == 0 and payload.get("ok") is True,
            "returncode": result.returncode,
            "payload": payload,
            "stderr": result.stderr.strip()}


def compare(source: Path, snapshot: Path):
    src = {rel: sha(path.read_bytes()) for rel, path in published(source)}
    dst = {rel: sha(path.read_bytes()) for rel, path in published(snapshot)}
    missing = sorted(set(src) - set(dst))
    extra = sorted(set(dst) - set(src))
    changed = sorted(rel for rel in set(src) & set(dst) if src[rel] != dst[rel])
    return {"ok": not (missing or extra or changed),
            "sourceFiles": len(src), "snapshotFiles": len(dst),
            "missing": missing, "extra": extra, "changed": changed}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", required=True,
                        help="maintenance source: <repo>/tool/project_memory")
    parser.add_argument("--skill", help="skill directory (default: parent of scripts/)")
    parser.add_argument("--sync", action="store_true",
                        help="rebuild assets/framework/ from the maintenance source")
    args = parser.parse_args()

    source = Path(args.source).resolve()
    skill = Path(args.skill).resolve() if args.skill else Path(__file__).resolve().parent.parent
    snapshot = skill / "assets" / "framework"
    if not source.is_dir():
        print(json.dumps({"ok": False, "reason": "source not found", "source": str(source)}))
        return 2
    if not (source / "MANIFEST.sha256").is_file() or not (source / "VERSION").is_file():
        print(json.dumps({"ok": False, "reason": "source is not a fixed-version package"}))
        return 2

    if args.sync:
        if snapshot.exists():
            for _, path in published(snapshot):
                path.unlink()
        snapshot.mkdir(parents=True, exist_ok=True)
        for rel, path in published(source):
            target = snapshot / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(path, target)

    diff = compare(source, snapshot)
    package = verify_package(snapshot)
    report = {"ok": diff["ok"] and package["ok"], "source": str(source),
              "snapshot": str(snapshot), "diff": diff, "package": package}
    print(json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True))
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
