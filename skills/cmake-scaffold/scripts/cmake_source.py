#!/usr/bin/env python3
"""Manage a CMake target's source list.

Config: <project>/cmake-source.json
{
  "sourceRoots": ["source", "extra"],
  "target": "usr",
  "manifest": "obj/cmake/Usr/workbench_sources.cmake",
  "exclude": ["source/test/host", "source/stm_hal_ll", "source/core"],
  "sources": ["source/main.c"],
  "includeDirs": ["source/driver"],
  "includeVisibility": "PUBLIC"
}

Legacy configs with a single string ``sourceRoot`` are still accepted and
normalized to ``sourceRoots`` on write.

All paths in the config and on the command line are relative to the project
root and use forward slashes.

Usage:
  python tools/cmake_source.py [--project DIR] list
  python tools/cmake_source.py [--project DIR] add PATH...
  python tools/cmake_source.py [--project DIR] remove PATH...
  python tools/cmake_source.py [--project DIR] list-includes
  python tools/cmake_source.py [--project DIR] add-include DIR...
  python tools/cmake_source.py [--project DIR] remove-include DIR...
  python tools/cmake_source.py [--project DIR] list-roots
  python tools/cmake_source.py [--project DIR] add-root DIR...
  python tools/cmake_source.py [--project DIR] remove-root DIR...
  python tools/cmake_source.py [--project DIR] clean-missing

`add` accepts files and directories (recursively collects .c/.S files).
`remove` only edits the list; it never deletes files. `includeDirs` are
project-relative directories passed to target_include_directories with
``includeVisibility`` (default PUBLIC). ``sourceRoots`` are the project-relative
folders the workbench scans and discovers files in; source paths may appear in
any configured root.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
from pathlib import Path

COMPILE_EXTENSIONS = {".c", ".s"}
_TARGET_PATTERN = re.compile(r"[A-Za-z0-9_.+-]+")


class CliError(Exception):
    pass


def clean_rel(value: object) -> str:
    if not isinstance(value, str):
        raise CliError("path must be a string")
    text = value.strip().replace("\\", "/")
    if not text or text.startswith("/") or (len(text) > 1 and text[1] == ":"):
        raise CliError(f"path must be project-relative: {value!r}")
    parts: list[str] = []
    for part in text.split("/"):
        if part in ("", "."):
            continue
        if part == "..":
            raise CliError(f"path must not contain '..': {value!r}")
        parts.append(part)
    if not parts:
        raise CliError(f"path must not be empty: {value!r}")
    cleaned = "/".join(parts)
    if any(ch in cleaned for ch in '"$;\r\n\0'):
        raise CliError(f"path contains an unsupported character: {value!r}")
    return cleaned


def load_config(project: Path) -> dict:
    config_path = project / "cmake-source.json"
    try:
        data = json.loads(config_path.read_text(encoding="utf-8-sig"))
    except OSError as exc:
        raise CliError(f"cannot read {config_path}: {exc}") from exc
    except json.JSONDecodeError as exc:
        raise CliError(f"invalid JSON in {config_path}: {exc}") from exc
    if not isinstance(data, dict):
        raise CliError("cmake-source.json must be a JSON object")

    raw_roots = data.get("sourceRoots")
    if raw_roots is None:
        legacy_root = data.get("sourceRoot")
        if not isinstance(legacy_root, str):
            raise CliError(
                "sourceRoots must be a non-empty list of paths "
                "(or a legacy string sourceRoot)"
            )
        raw_roots = [legacy_root]
    if not isinstance(raw_roots, list) or not raw_roots:
        raise CliError("sourceRoots must be a non-empty list of paths")
    source_roots: list[str] = []
    seen_roots: set[str] = set()
    for value in raw_roots:
        if not isinstance(value, str):
            raise CliError("sourceRoots must be a list of paths")
        text = value.strip().replace("\\", "/")
        if not text:
            raise CliError("sourceRoots must be a list of paths")
        root = "." if text in (".", "./") else clean_rel(value)
        key = root.casefold()
        if key not in seen_roots:
            seen_roots.add(key)
            source_roots.append(root)
    target = data.get("target")
    if not isinstance(target, str) or not _TARGET_PATTERN.fullmatch(target):
        raise CliError("target must be a valid CMake target name")
    manifest = clean_rel(data.get("manifest"))
    if manifest == "cmake-source.json":
        raise CliError("manifest must not be cmake-source.json")

    exclude = data.get("exclude", [])
    if not isinstance(exclude, list):
        raise CliError("exclude must be a list of paths")
    excludes = sorted({clean_rel(item) for item in exclude}, key=str.casefold)

    sources = data.get("sources")
    if sources is None:
        sources = []
    if not isinstance(sources, list):
        raise CliError("sources must be a list of paths")
    configured = sorted({clean_rel(item) for item in sources}, key=str.casefold)

    include_dirs = data.get("includeDirs", [])
    if not isinstance(include_dirs, list):
        raise CliError("includeDirs must be a list of paths")
    includes = sorted(
        {clean_rel(item) for item in include_dirs}, key=str.casefold
    )
    raw_visibility = data.get("includeVisibility", "PUBLIC")
    if not isinstance(raw_visibility, str):
        raise CliError("includeVisibility must be PUBLIC, PRIVATE or INTERFACE")
    include_visibility = raw_visibility.strip().upper()
    if include_visibility not in {"PUBLIC", "PRIVATE", "INTERFACE"}:
        raise CliError("includeVisibility must be PUBLIC, PRIVATE or INTERFACE")

    return {
        "sourceRoots": source_roots,
        "target": target,
        "manifest": manifest,
        "exclude": excludes,
        "sources": configured,
        "includeDirs": includes,
        "includeVisibility": include_visibility,
    }


def is_excluded(rel: str, excludes: list[str]) -> bool:
    key = rel.casefold()
    for item in excludes:
        prefix = item.casefold()
        if key == prefix or key.startswith(prefix + "/"):
            return True
    return False


def resolve_under_project(project: Path, value: str) -> tuple[str, Path]:
    rel = clean_rel(value)
    root = project.resolve()
    path = (root / rel).resolve()
    try:
        actual = path.relative_to(root).as_posix()
    except ValueError as exc:
        raise CliError(f"path is outside the project: {value!r}") from exc
    if actual == ".":
        raise CliError("project root cannot be used as a source path")
    return actual, path


def add_sources(project: Path, config: dict, values: list[str]) -> list[str]:
    source_roots: list[Path] = []
    for root in config["sourceRoots"]:
        candidate = (project / root).resolve()
        if not candidate.is_dir():
            raise CliError(f"sourceRoot does not exist: {root!r}")
        source_roots.append(candidate)
    excludes = config["exclude"]
    existing = set(config["sources"])
    added: list[str] = []

    for value in values:
        rel, path = resolve_under_project(project, value)
        if not any(_is_within(path, root) for root in source_roots):
            raise CliError(f"path is outside sourceRoots: {value!r}")
        if is_excluded(rel, excludes):
            raise CliError(f"path is excluded: {value!r}")

        if path.is_dir():
            for root, dirs, files in os.walk(path):
                root_path = Path(root)
                dirs[:] = sorted(
                    name
                    for name in dirs
                    if not is_excluded(
                        (root_path / name).relative_to(project).as_posix(),
                        excludes,
                    )
                )
                for name in sorted(files):
                    file_path = root_path / name
                    if file_path.suffix.lower() not in COMPILE_EXTENSIONS:
                        continue
                    file_rel = file_path.relative_to(project).as_posix()
                    if is_excluded(file_rel, excludes):
                        continue
                    if file_rel not in existing:
                        existing.add(file_rel)
                        added.append(file_rel)
        elif path.is_file():
            if path.suffix.lower() not in COMPILE_EXTENSIONS:
                raise CliError(f"not a .c/.S source: {value!r}")
            if rel not in existing:
                existing.add(rel)
                added.append(rel)
        else:
            raise CliError(f"path does not exist: {value!r}")

    config["sources"] = sorted(existing, key=str.casefold)
    return sorted(added, key=str.casefold)


def _is_within(path: Path, root: Path) -> bool:
    try:
        path.relative_to(root)
    except ValueError:
        return False
    return True


def _root_covered(rel: str, roots: list[str]) -> str | None:
    key = rel.casefold()
    for root in roots:
        root_key = root.casefold()
        if root == "." or key == root_key or key.startswith(root_key + "/"):
            return root
    return None


def add_source_roots(project: Path, config: dict, values: list[str]) -> list[str]:
    roots = list(config["sourceRoots"])
    added: list[str] = []
    for value in values:
        rel, path = resolve_under_project(project, value)
        if not path.is_dir():
            raise CliError(f"source root is not a directory: {value!r}")
        covered = _root_covered(rel, roots)
        if covered is not None:
            if covered.casefold() == rel.casefold():
                continue
            raise CliError(
                f"source root is already covered by {covered!r}: {value!r}"
            )
        key = rel.casefold()
        nested = [
            root
            for root in roots
            if root != "." and root.casefold().startswith(key + "/")
        ]
        if nested:
            raise CliError(
                "source root contains existing scan folders "
                f"({', '.join(nested)}); remove them first: {value!r}"
            )
        roots.append(rel)
        added.append(rel)
    config["sourceRoots"] = roots
    return added


def remove_source_roots(project: Path, config: dict, values: list[str]) -> list[str]:
    del project
    roots = list(config["sourceRoots"])
    removed: list[str] = []
    for value in values:
        text = value.strip().replace("\\", "/")
        if not text:
            raise CliError("source root must not be empty")
        key = "." if text in (".", "./") else clean_rel(value).casefold()
        kept: list[str] = []
        for root in roots:
            if root.casefold() == key:
                removed.append(root)
            else:
                kept.append(root)
        roots = kept
    if not roots:
        raise CliError("at least one source root must remain")
    config["sourceRoots"] = roots
    return removed


def remove_sources(project: Path, config: dict, values: list[str]) -> list[str]:
    del project
    remaining = set(config["sources"])
    removed: list[str] = []
    for value in values:
        key = clean_rel(value).casefold()
        for source in sorted(remaining, key=str.casefold):
            source_key = source.casefold()
            if source_key == key or source_key.startswith(key + "/"):
                remaining.remove(source)
                removed.append(source)
    config["sources"] = sorted(remaining, key=str.casefold)
    return sorted(removed, key=str.casefold)


def add_include_dirs(project: Path, config: dict, values: list[str]) -> list[str]:
    remaining = list(config["includeDirs"])
    existing = {item.casefold() for item in remaining}
    added: list[str] = []
    for value in values:
        rel, path = resolve_under_project(project, value)
        if not path.is_dir():
            raise CliError(f"include path is not a directory: {value!r}")
        if rel.casefold() not in existing:
            existing.add(rel.casefold())
            remaining.append(rel)
            added.append(rel)
    config["includeDirs"] = sorted(remaining, key=str.casefold)
    return sorted(added, key=str.casefold)


def remove_include_dirs(project: Path, config: dict, values: list[str]) -> list[str]:
    del project
    remaining = set(config["includeDirs"])
    removed: list[str] = []
    for value in values:
        key = clean_rel(value).casefold()
        for include_dir in sorted(remaining, key=str.casefold):
            if include_dir.casefold() == key:
                remaining.remove(include_dir)
                removed.append(include_dir)
    config["includeDirs"] = sorted(remaining, key=str.casefold)
    return sorted(removed, key=str.casefold)


def clean_missing(project: Path, config: dict) -> list[str]:
    kept: list[str] = []
    removed: list[str] = []
    for source in config["sources"]:
        if (project / source).is_file():
            kept.append(source)
        else:
            removed.append(source)
    config["sources"] = sorted(kept, key=str.casefold)

    kept_includes: list[str] = []
    for include_dir in config["includeDirs"]:
        if (project / include_dir).is_dir():
            kept_includes.append(include_dir)
        else:
            removed.append(include_dir)
    config["includeDirs"] = sorted(kept_includes, key=str.casefold)
    return sorted(removed, key=str.casefold)


def render_manifest(project: Path, config: dict) -> str:
    root = project.resolve()
    manifest_path = (root / config["manifest"]).resolve()
    relative = os.path.relpath(root, manifest_path.parent).replace(os.sep, "/")
    root_expr = (
        "${CMAKE_CURRENT_LIST_DIR}"
        if relative == "."
        else f"${{CMAKE_CURRENT_LIST_DIR}}/{relative}"
    )
    sources = config["sources"]
    include_dirs = config.get("includeDirs", [])
    lines = ["# Generated by tools/cmake_source.py. Do not edit by hand."]
    if sources or include_dirs:
        lines.append(f'set(_CMAKE_PROJECT_ROOT "{root_expr}")')
    if sources:
        lines.append(f"target_sources({config['target']} PRIVATE")
        for source in sources:
            lines.append(
                f'    "${{_CMAKE_PROJECT_ROOT}}/{source}"'
            )
        lines.append(")")
    if include_dirs:
        visibility = config.get("includeVisibility", "PUBLIC")
        lines.append(
            f"target_include_directories({config['target']} {visibility}"
        )
        for include_dir in include_dirs:
            lines.append(
                f'    "${{_CMAKE_PROJECT_ROOT}}/{include_dir}"'
            )
        lines.append(")")
    if sources or include_dirs:
        lines.append("unset(_CMAKE_PROJECT_ROOT)")
    else:
        lines.append("# No sources or include directories listed.")
    lines.append("")
    return "\n".join(lines)


def write_outputs(project: Path, config: dict) -> None:
    try:
        manifest_path = project / config["manifest"]
        manifest_path.parent.mkdir(parents=True, exist_ok=True)
        manifest_path.write_text(render_manifest(project, config), encoding="utf-8")
        (project / "cmake-source.json").write_text(
            json.dumps(config, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
    except OSError as exc:
        raise CliError(f"cannot write files: {exc}") from exc


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Manage a CMake target source list.")
    parser.add_argument("--project", default=".", help="project root (default: .)")
    subparsers = parser.add_subparsers(dest="command", required=True)
    subparsers.add_parser("list", help="list configured sources")
    add = subparsers.add_parser("add", help="add files or directories")
    add.add_argument("paths", nargs="+")
    remove = subparsers.add_parser("remove", help="remove files or directories")
    remove.add_argument("paths", nargs="+")
    subparsers.add_parser("list-includes", help="list include directories")
    subparsers.add_parser("list-roots", help="list scanned source folders")
    add_include = subparsers.add_parser(
        "add-include", help="add include directories"
    )
    add_include.add_argument("paths", nargs="+")
    remove_include = subparsers.add_parser(
        "remove-include", help="remove include directories"
    )
    remove_include.add_argument("paths", nargs="+")
    add_root = subparsers.add_parser(
        "add-root", help="add a folder scanned for sources"
    )
    add_root.add_argument("paths", nargs="+")
    remove_root = subparsers.add_parser(
        "remove-root", help="remove a scanned source folder"
    )
    remove_root.add_argument("paths", nargs="+")
    subparsers.add_parser("clean-missing", help="remove entries whose files are gone")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    project = Path(args.project).resolve()
    try:
        if not project.is_dir():
            raise CliError(f"project directory does not exist: {project}")
        config = load_config(project)
        if args.command == "list":
            for source in config["sources"]:
                print(source)
            return 0
        if args.command == "list-includes":
            for include_dir in config["includeDirs"]:
                print(include_dir)
            return 0
        if args.command == "list-roots":
            for root in config["sourceRoots"]:
                print(root)
            return 0
        if args.command == "add":
            added = add_sources(project, config, args.paths)
            write_outputs(project, config)
            for source in added:
                print(f"added {source}")
            if not added:
                print("no sources added")
            return 0
        if args.command == "remove":
            removed = remove_sources(project, config, args.paths)
            write_outputs(project, config)
            for source in removed:
                print(f"removed {source}")
            if not removed:
                print("no sources removed")
            return 0
        if args.command == "add-include":
            added = add_include_dirs(project, config, args.paths)
            write_outputs(project, config)
            for include_dir in added:
                print(f"added include {include_dir}")
            if not added:
                print("no include paths added")
            return 0
        if args.command == "add-root":
            added = add_source_roots(project, config, args.paths)
            if added:
                write_outputs(project, config)
            for root in added:
                print(f"added root {root}")
            if not added:
                print("no source roots added")
            return 0
        if args.command == "remove-root":
            removed = remove_source_roots(project, config, args.paths)
            if removed:
                write_outputs(project, config)
            for root in removed:
                print(f"removed root {root}")
            if not removed:
                print("no source roots removed")
            return 0
        if args.command == "remove-include":
            removed = remove_include_dirs(project, config, args.paths)
            write_outputs(project, config)
            for include_dir in removed:
                print(f"removed include {include_dir}")
            if not removed:
                print("no include paths removed")
            return 0
        if args.command == "clean-missing":
            removed = clean_missing(project, config)
            write_outputs(project, config)
            for source in removed:
                print(f"removed {source}")
            if not removed:
                print("no missing sources")
            return 0
        raise CliError(f"unknown command: {args.command}")
    except CliError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
