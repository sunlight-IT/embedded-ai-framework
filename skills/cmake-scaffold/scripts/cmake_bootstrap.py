#!/usr/bin/env python3
"""Detect, plan and apply CMake build bootstrap/adaptation changes.

This is the shared backend for ``cmake-builder``.  ``detect`` and ``plan`` are
read-only; ``apply`` is the only writing command and only executes the exact
plan it is given after re-checking all input hashes.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys
from dataclasses import asdict, dataclass, field, replace
from pathlib import Path
from typing import Any, Iterable

sys.path.insert(0, str(Path(__file__).resolve().parent))
import cmake_source  # noqa: E402


TOOL_NAME = "cmake_bootstrap.py"
GENERATOR_VERSION = "1"
_PROJECT_BASE = Path(__file__).resolve().parent.parent


def _resolve_template_root(base: Path | None = None) -> Path:
    """Locate the minimal template in the workbench or packaged skill layout."""
    base = base or _PROJECT_BASE
    canonical = base / "templates" / "cortex-m7-minimal"
    if canonical.is_dir():
        return canonical
    packaged = base / "assets" / "minimal"
    if packaged.is_dir():
        return packaged
    return canonical if canonical.exists() else packaged


TEMPLATE_ROOT = _resolve_template_root()
SKIP_DIRS = {
    ".git",
    ".hg",
    ".svn",
    ".venv",
    "venv",
    "node_modules",
    "__pycache__",
    ".cache",
    "cmakefiles",
    "build",
    "out",
    ".pytest_cache",
    "dist",
}
UNRELATED_PARTS = {"tool", "tools", "tests", "test", "examples", "example"}
COMPILE_SUFFIXES = {".c", ".s"}
LIBRARY_KINDS = {"STATIC", "SHARED", "MODULE", "OBJECT", "INTERFACE"}
DEFAULT_S1_TARGET = "app"
DEFAULT_S1_MANIFEST = "obj/workbench_sources.cmake"
CUBEMX_MANIFEST = "obj/cmake/Usr/workbench_sources.cmake"
FLAT_CUBEMX_MANIFEST = "cmake/workbench_sources.cmake"
DEFAULT_FLAT_LIBC = "newlib-nano"


def _load_flat_target_profile_table() -> tuple[frozenset[tuple[str, str, str]], str]:
    """Load the validated flat-cubemx target profile table from bundled data."""
    candidates = [
        Path(__file__).resolve().with_name("flat_target_profiles.json"),
        _PROJECT_BASE / "assets" / "flat_target_profiles.json",
    ]
    path = next((candidate for candidate in candidates if candidate.is_file()), None)
    if path is None:
        raise RuntimeError(
            "flat-cubemx target profile table is missing; expected flat_target_profiles.json "
            f"next to the backend or under {_PROJECT_BASE / 'assets'}"
        )
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, json.JSONDecodeError) as exc:
        raise RuntimeError(f"cannot load flat-cubemx target profile table {path}: {exc}") from exc
    if (
        not isinstance(data, dict)
        or data.get("schema_version") != 1
        or not isinstance(data.get("profiles"), list)
    ):
        raise RuntimeError(f"invalid flat-cubemx target profile table: {path}")
    family = data.get("toolchain_family")
    if not isinstance(family, str) or not family.strip():
        raise RuntimeError(f"flat-cubemx target profile table has no toolchain_family: {path}")
    profiles: set[tuple[str, str, str]] = set()
    for index, item in enumerate(data["profiles"]):
        if not isinstance(item, dict):
            raise RuntimeError(f"flat target profile #{index} must be an object: {path}")
        unknown = set(item) - {"cpu", "fpu", "float_abi"}
        if unknown:
            raise RuntimeError(
                f"flat target profile #{index} has unexpected keys {sorted(unknown)}: {path}"
            )
        triple = (item.get("cpu"), item.get("fpu"), item.get("float_abi"))
        if not all(isinstance(value, str) and value for value in triple):
            raise RuntimeError(
                f"flat target profile #{index} needs non-empty cpu/fpu/float_abi: {path}"
            )
        profiles.add(triple)  # type: ignore[arg-type]
    if not profiles:
        raise RuntimeError(f"flat-cubemx target profile table is empty: {path}")
    return frozenset(profiles), family


FLAT_TARGET_PROFILES, FLAT_TOOLCHAIN_FAMILY = _load_flat_target_profile_table()
CUBEMX_EXCLUDES = [
    "source/core",
    "source/stm_hal_ll",
    "source/main.c",
    "source/test/host",
    "source/test/onchip",
]
CUBEMX_USR_CMAKE = """# Own application layer for a CubeMX-based project.
cmake_minimum_required(VERSION 3.22)

set(Usr_Root "${CMAKE_SOURCE_DIR}/../source")

add_library(usr OBJECT)
include("${CMAKE_CURRENT_LIST_DIR}/workbench_sources.cmake")

target_include_directories(usr PUBLIC
    "${Usr_Root}"
)

target_compile_definitions(usr PRIVATE
)

target_link_libraries(usr PUBLIC stm32cubemx)
"""


class BootstrapError(Exception):
    exit_code = 1


class BlockedError(BootstrapError):
    exit_code = 3


class StalePlanError(BootstrapError):
    exit_code = 4


class WriteError(BootstrapError):
    exit_code = 5


class ParseUnsupported(Exception):
    pass


class ProfileInputError(Exception):
    """A hardware-description cannot supply a build profile; carries the plan status."""

    def __init__(self, message: str, status: str = "needs_input"):
        super().__init__(message)
        self.status = status


@dataclass
class Options:
    target: str | None = None
    source_roots: list[str] = field(default_factory=list)
    include_dirs: list[str] = field(default_factory=list)
    excludes: list[str] = field(default_factory=list)
    mcu: str | None = None
    cpu: str | None = None
    fpu: str | None = None
    float_abi: str | None = None
    toolchain_file: str | None = None
    startup: str | None = None
    linker_script: str | None = None
    libc: str | None = None
    layout: str | None = None
    defines: list[str] = field(default_factory=list)
    modules_confirmed: bool = False
    hardware_description: str | None = None
    ignore_cmake: list[str] = field(default_factory=list)


def _clean_rel(value: str, *, allow_dot: bool = False) -> str:
    text = str(value).strip().replace("\\", "/")
    if allow_dot and text in (".", "./"):
        return "."
    return cmake_source.clean_rel(text)


def _sha_bytes(data: bytes) -> str:
    return "sha256:" + hashlib.sha256(data).hexdigest()


def _sha_file(path: Path) -> str:
    return _sha_bytes(path.read_bytes())


def _rel(root: Path, path: Path) -> str:
    return path.resolve().relative_to(root.resolve()).as_posix()


def _write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8", newline="\n")


def _read_text(path: Path) -> str:
    return path.read_text(encoding="utf-8-sig")


def _json_text(data: Any) -> str:
    return json.dumps(data, ensure_ascii=False, indent=2) + "\n"


def _is_within(root: Path, path: Path) -> bool:
    try:
        path.resolve().relative_to(root.resolve())
        return True
    except (OSError, ValueError):
        return False


def _walk_files(root: Path) -> Iterable[Path]:
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(
            d for d in dirnames
            if d.casefold() not in SKIP_DIRS and not d.startswith(".")
        )
        for name in sorted(filenames):
            yield Path(dirpath) / name


def _is_unrelated_cmake(root: Path, path: Path) -> bool:
    rel = path.resolve().relative_to(root.resolve())
    return any(part.casefold() in UNRELATED_PARTS for part in rel.parts[:-1])


def _find_cmake_files(root: Path) -> tuple[list[Path], list[Path], list[Path]]:
    all_cmake = [p for p in _walk_files(root) if p.name == "CMakeLists.txt"]
    project = [p for p in all_cmake if not _is_unrelated_cmake(root, p)]
    unrelated = [p for p in all_cmake if _is_unrelated_cmake(root, p)]
    presets = [p for p in _walk_files(root) if p.name == "CMakePresets.json"]
    return project, unrelated, presets


def _filter_ignored_cmake(
    root: Path,
    project_files: list[Path],
    unrelated_files: list[Path],
    presets: list[Path],
    ignore_cmake: list[str],
) -> tuple[list[Path], list[Path], list[Path], list[str]]:
    """Drop CMake entry files below explicitly ignored paths (vendored third-party trees)."""
    keys = [item.casefold().strip("/") for item in ignore_cmake if item.casefold().strip("/")]

    def ignored(path: Path) -> bool:
        rel = _rel(root, path).casefold()
        return any(rel == key or rel.startswith(key + "/") for key in keys)

    dropped = sorted(
        {_rel(root, p) for p in (*project_files, *unrelated_files, *presets) if ignored(p)},
        key=str.casefold,
    )
    return (
        [p for p in project_files if not ignored(p)],
        [p for p in unrelated_files if not ignored(p)],
        [p for p in presets if not ignored(p)],
        dropped,
    )


def _find_non_cmake_markers(root: Path) -> list[str]:
    found: list[str] = []
    patterns = ("*.uvprojx", "*.uvproj", "*.uvmpw", "*.ewp", "*.eww", "*.eide")
    for pattern in patterns:
        found.extend(p.name for p in root.glob(pattern) if p.is_file())
    for name in ("Makefile", "makefile", "GNUmakefile"):
        if (root / name).is_file():
            found.append(name)
    if (root / ".eide").is_dir():
        found.append(".eide")
    return sorted(set(found))


def _skip_comment(text: str, i: int) -> int:
    j = text.find("\n", i)
    return len(text) if j < 0 else j + 1


def _skip_quote(text: str, i: int) -> int:
    quote = text[i]
    i += 1
    while i < len(text):
        if text[i] == "\\":
            i += 2
            continue
        if text[i] == quote:
            return i + 1
        i += 1
    return i


def _find_paren_end(text: str, start: int) -> int:
    depth = 0
    i = start
    while i < len(text):
        c = text[i]
        if c == "#":
            i = _skip_comment(text, i)
            continue
        if c in ('"', "'"):
            i = _skip_quote(text, i)
            continue
        if c == "(":
            depth += 1
        elif c == ")":
            depth -= 1
            if depth == 0:
                return i
        i += 1
    raise ParseUnsupported("unbalanced CMake parentheses")


def _scan_commands(text: str) -> list[dict[str, Any]]:
    commands: list[dict[str, Any]] = []
    i = 0
    while i < len(text):
        c = text[i]
        if c == "#":
            i = _skip_comment(text, i)
            continue
        if c in ('"', "'"):
            i = _skip_quote(text, i)
            continue
        if c.isalpha() or c == "_":
            j = i + 1
            while j < len(text) and (text[j].isalnum() or text[j] == "_"):
                j += 1
            name = text[i:j]
            k = j
            while k < len(text) and text[k] in " \t\r\n":
                k += 1
            if k < len(text) and text[k] == "(":
                end = _find_paren_end(text, k)
                commands.append(
                    {
                        "name": name,
                        "body": text[k + 1:end],
                        "start": i,
                        "end": end + 1,
                    }
                )
                i = end + 1
                continue
            i = j
            continue
        i += 1
    return commands


def _tokenize_args(body: str) -> list[str]:
    tokens: list[str] = []
    cur: list[str] = []
    quote: str | None = None
    i = 0
    while i < len(body):
        c = body[i]
        if quote is not None:
            if c == "\\" and i + 1 < len(body):
                cur.append(body[i + 1])
                i += 2
                continue
            if c == quote:
                quote = None
            else:
                cur.append(c)
            i += 1
            continue
        if c in ('"', "'"):
            quote = c
            i += 1
            continue
        if c == "#":
            j = body.find("\n", i)
            i = len(body) if j < 0 else j + 1
            continue
        if c.isspace():
            if cur:
                tokens.append("".join(cur))
                cur = []
            i += 1
            continue
        cur.append(c)
        i += 1
    if cur:
        tokens.append("".join(cur))
    return tokens


_VAR_RE = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}")


def _expand_token(token: str, variables: dict[str, list[str]], depth: int = 0) -> list[str]:
    if "$<" in token:
        raise ParseUnsupported("generator expression")
    if depth > 4:
        raise ParseUnsupported("variable expansion deeper than 4")
    if "${" not in token:
        return [token]
    exact = _VAR_RE.fullmatch(token)
    if exact is not None:
        name = exact.group(1)
        values = variables.get(name)
        if values is None:
            raise ParseUnsupported(f"unresolved variable {name}")
        result: list[str] = []
        for value in values:
            result.extend(_expand_token(value, variables, depth + 1))
        return result
    names = _VAR_RE.findall(token)
    if not names:
        raise ParseUnsupported("unsupported CMake variable syntax")
    values_out = [token]
    for name in names:
        values = variables.get(name)
        if values is None:
            raise ParseUnsupported(f"unresolved variable {name}")
        if len(values) != 1:
            raise ParseUnsupported(f"list variable {name} embedded in a path")
        replacement = values[0]
        values_out = [v.replace("${" + name + "}", replacement) for v in values_out]
    result: list[str] = []
    for value in values_out:
        result.extend(_expand_token(value, variables, depth + 1))
    return result


def _expand_tokens(tokens: list[str], variables: dict[str, list[str]]) -> list[str]:
    result: list[str] = []
    for token in tokens:
        result.extend(_expand_token(token, variables))
    return result


def _is_compile_token(token: str) -> bool:
    return Path(token).suffix.casefold() in COMPILE_SUFFIXES


def _normalize_source_token(token: str, cmake_dir: Path, root: Path) -> str | None:
    value = token.strip().replace("\\", "/")
    if not value or "$<" in value or "${" in value:
        return None
    path = Path(value)
    if not path.is_absolute():
        path = cmake_dir / path
    try:
        path = path.resolve()
        rel = path.relative_to(root.resolve())
    except (OSError, ValueError):
        return None
    return rel.as_posix()


def _is_startup_like(rel: str) -> bool:
    name = Path(rel).name.casefold()
    return name.startswith("startup") and Path(rel).suffix.casefold() in COMPILE_SUFFIXES


def _parse_cmake_file(path: Path, root: Path) -> dict[str, Any]:
    text = _read_text(path)
    try:
        commands = _scan_commands(text)
    except ParseUnsupported as exc:
        return {"path": path, "text": text, "targets": [], "target_sources": [], "includes": [], "unsafe": [str(exc)]}
    builtin = {
        "CMAKE_CURRENT_SOURCE_DIR": [str(path.parent.resolve())],
        "CMAKE_CURRENT_LIST_DIR": [str(path.parent.resolve())],
        "CMAKE_SOURCE_DIR": [str(root.resolve())],
        "PROJECT_SOURCE_DIR": [str(root.resolve())],
    }
    variables: dict[str, list[str]] = dict(builtin)
    unsafe: list[str] = []
    targets: list[dict[str, Any]] = []
    target_sources: list[dict[str, Any]] = []
    includes: list[dict[str, Any]] = []
    target_links: list[dict[str, Any]] = []
    add_subdirs: list[str] = []
    control_depth = 0
    for cmd in commands:
        cname = cmd["name"].casefold()
        if cname in {"if", "foreach", "function", "macro", "while"}:
            control_depth += 1
            continue
        if cname in {"endif", "endforeach", "endfunction", "endmacro", "endwhile"}:
            control_depth = max(0, control_depth - 1)
            continue
        tokens = _tokenize_args(cmd["body"])
        if not tokens:
            continue
        try:
            if cname == "project":
                values = _expand_tokens([tokens[0]], variables)
                if values:
                    variables.setdefault("PROJECT_NAME", [values[0]])
                    variables.setdefault("CMAKE_PROJECT_NAME", [values[0]])
            elif cname == "set":
                if len(tokens) < 2:
                    continue
                if any(t.upper() in {"CACHE", "PARENT_SCOPE"} for t in tokens[1:]):
                    unsafe.append("set with scope/cache")
                if control_depth:
                    unsafe.append("conditional set")
                var = tokens[0]
                if var in variables and var not in builtin:
                    raise ParseUnsupported(f"variable redefined: {var}")
                values = _expand_tokens(tokens[1:], variables)
                variables[var] = values
            elif cname in {"add_executable", "add_library"}:
                expanded = _expand_tokens(tokens, variables)
                if not expanded:
                    continue
                target_name = expanded[0]
                rest = expanded[1:]
                if any(t.upper() in {"ALIAS", "IMPORTED"} for t in rest):
                    continue
                if cname == "add_library":
                    kind = next((t for t in rest if t.upper() in LIBRARY_KINDS), "STATIC")
                    if kind.upper() == "INTERFACE":
                        continue
                else:
                    kind = "EXECUTABLE"
                if control_depth:
                    unsafe.append("target inside conditional/control flow")
                kept_raw: list[str] = [tokens[0]]
                sources: list[str] = []
                for raw in tokens[1:]:
                    upper = raw.upper()
                    if upper in {"WIN32", "MACOSX_BUNDLE", "EXCLUDE_FROM_ALL", "MANUAL_FINALIZATION", "ALIAS", "IMPORTED", "INTERFACE", "OBJECT", "STATIC", "SHARED", "MODULE", "UNKNOWN"}:
                        kept_raw.append(raw)
                        continue
                    values = _expand_token(raw, variables)
                    compile_values = [v for v in values if _is_compile_token(v)]
                    if compile_values:
                        for value in compile_values:
                            rel = _normalize_source_token(value, path.parent, root)
                            if rel is None:
                                unsafe.append("source outside project")
                                continue
                            if _is_startup_like(rel):
                                kept_raw.append(raw)
                            else:
                                sources.append(rel)
                    else:
                        kept_raw.append(raw)
                targets.append(
                    {
                        "name": target_name,
                        "kind": kind.upper(),
                        "file": path,
                        "command": cmd,
                        "raw_tokens": tokens,
                        "kept_raw": kept_raw,
                        "sources": sorted(set(sources), key=str.casefold),
                    }
                )
            elif cname == "target_sources":
                expanded = _expand_tokens(tokens, variables)
                if not expanded:
                    continue
                if control_depth:
                    unsafe.append("target_sources inside conditional/control flow")
                sources: list[str] = []
                for raw in tokens[1:]:
                    if raw.upper() in {"PRIVATE", "PUBLIC", "INTERFACE"}:
                        continue
                    for value in _expand_token(raw, variables):
                        if _is_compile_token(value):
                            rel = _normalize_source_token(value, path.parent, root)
                            if rel is not None:
                                sources.append(rel)
                target_sources.append(
                    {
                        "target": expanded[0],
                        "file": path,
                        "sources": sorted(set(sources), key=str.casefold),
                        "raw_tokens": tokens,
                        "command": cmd,
                    }
                )
            elif cname == "include":
                expanded = _expand_tokens(tokens, variables)
                arg = expanded[0] if expanded else tokens[0]
                includes.append({"arg": arg, "raw": tokens[0], "command": cmd})
            elif cname == "target_link_libraries":
                expanded = _expand_tokens(tokens, variables)
                if expanded:
                    target_links.append({"target": expanded[0], "args": expanded[1:], "command": cmd})
            elif cname == "add_subdirectory":
                expanded = _expand_tokens(tokens, variables)
                if expanded:
                    add_subdirs.append(expanded[0])
            elif cname == "list":
                if tokens and tokens[0].upper() in {"APPEND", "REMOVE", "REMOVE_ITEM", "REMOVE_AT", "INSERT", "FILTER", "SORT", "REVERSE", "TRANSFORM"}:
                    unsafe.append("list mutation")
        except ParseUnsupported as exc:
            unsafe.append(str(exc))
    return {
        "path": path,
        "text": text,
        "targets": targets,
        "target_sources": target_sources,
        "includes": includes,
        "target_links": target_links,
        "add_subdirs": add_subdirs,
        "unsafe": sorted(set(unsafe)),
        "variables": variables,
    }


def _all_targets(parsed_files: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [target for parsed in parsed_files for target in parsed["targets"]]


def _select_target(root: Path, parsed_files: list[dict[str, Any]], options: Options) -> tuple[dict[str, Any] | None, list[str]]:
    targets = _all_targets(parsed_files)
    if options.target:
        matches = [t for t in targets if t["name"] == options.target]
        if len(matches) == 1:
            return matches[0], []
        if not matches:
            return None, [f"target not found: {options.target}"]
        return None, ["multiple targets with requested name"]
    executable = [t for t in targets if t["kind"] == "EXECUTABLE"]
    preferred = [t for t in executable if t["file"].resolve() in {(root / "CMakeLists.txt").resolve(), (root / "obj" / "CMakeLists.txt").resolve()}]
    if len(preferred) == 1:
        return preferred[0], []
    if len(preferred) > 1:
        return None, ["multiple executable targets in project CMakeLists"]
    if len(executable) == 1:
        return executable[0], []
    if len(executable) > 1:
        return None, ["multiple executable targets"]
    libraries = [t for t in targets if t["kind"] in {"STATIC", "SHARED", "MODULE", "OBJECT"}]
    if len(libraries) == 1:
        return libraries[0], []
    if not targets:
        return None, ["no CMake target found"]
    return None, ["ambiguous CMake target"]


def _scan_sources(root: Path, source_roots: list[str], excludes: list[str], excluded_files: set[str]) -> list[str]:
    found: set[str] = set()
    for source_root in source_roots:
        base = root if source_root == "." else root / source_root
        if not base.is_dir():
            continue
        for dirpath, dirnames, filenames in os.walk(base):
            dirnames[:] = sorted(
                d for d in dirnames
                if d.casefold() not in SKIP_DIRS and not d.startswith(".")
            )
            for name in filenames:
                path = Path(dirpath) / name
                if path.suffix.casefold() not in COMPILE_SUFFIXES:
                    continue
                try:
                    rel = path.resolve().relative_to(root.resolve()).as_posix()
                except (OSError, ValueError):
                    continue
                if cmake_source.is_excluded(rel, excludes) or rel in excluded_files or _is_startup_like(rel):
                    continue
                found.add(rel)
    return sorted(found, key=str.casefold)


def _infer_source_roots(root: Path, sources: list[str], options: Options) -> list[str]:
    if options.source_roots:
        return [_clean_rel(value, allow_dot=True) for value in options.source_roots]
    for candidate in ("source", "src", "Usr"):
        if (root / candidate).is_dir() and all(
            s == candidate or s.startswith(candidate + "/") for s in sources
        ):
            return [candidate]
    return ["."]


def _manifest_rel_for(cmake_file: Path, root: Path, manifest: str | None = None) -> str:
    if manifest:
        return _clean_rel(manifest)
    return (cmake_file.parent / "workbench_sources.cmake").resolve().relative_to(root.resolve()).as_posix()


def _manifest_include_info(parsed: dict[str, Any], target: dict[str, Any]) -> tuple[bool, bool]:
    """Return (has_include, is_after_target)."""
    found = False
    after = False
    for include in parsed["includes"]:
        if "workbench_sources.cmake" in include["arg"]:
            found = True
            if include["command"]["start"] > target["command"]["start"]:
                after = True
    return found, after


def _manifest_action(root: Path, rel: str, content: str) -> dict[str, Any] | None:
    path = root / rel
    if not path.exists():
        return {
            "kind": "create",
            "path": rel,
            "beforeHash": None,
            "afterHash": _sha_bytes(content.encode("utf-8")),
            "content": content,
        }
    old = path.read_bytes()
    new = content.encode("utf-8")
    if old == new:
        return None
    if not old.startswith(b"# Generated by tools/cmake_source.py. Do not edit by hand."):
        raise ParseUnsupported(f"existing manifest is not generated by cmake_source.py: {rel}")
    return {
        "kind": "replace",
        "path": rel,
        "beforeHash": _sha_bytes(old),
        "afterHash": _sha_bytes(new),
        "content": content,
    }


def _existing_config(root: Path) -> dict[str, Any] | None:
    config_path = root / "cmake-source.json"
    if not config_path.is_file():
        return None
    try:
        return cmake_source.load_config(root)
    except cmake_source.CliError as exc:
        raise ParseUnsupported(f"invalid cmake-source.json: {exc}") from exc


def _config_json(config: dict[str, Any]) -> str:
    ordered = {
        "sourceRoots": config["sourceRoots"],
        "target": config["target"],
        "manifest": config["manifest"],
        "exclude": config.get("exclude", []),
        "sources": config.get("sources", []),
        "includeDirs": config.get("includeDirs", []),
        "includeVisibility": config.get("includeVisibility", "PUBLIC"),
    }
    return json.dumps(ordered, ensure_ascii=False, indent=2) + "\n"


def _add_action(actions: list[dict[str, Any]], path: Path, root: Path, content: str) -> None:
    rel = _rel(root, path)
    new = content.encode("utf-8")
    if path.exists():
        old = path.read_bytes()
        if old == new:
            return
        actions.append(
            {
                "kind": "replace",
                "path": rel,
                "beforeHash": _sha_bytes(old),
                "afterHash": _sha_bytes(new),
                "content": content,
            }
        )
    else:
        actions.append(
            {
                "kind": "create",
                "path": rel,
                "beforeHash": None,
                "afterHash": _sha_bytes(new),
                "content": content,
            }
        )


def _collect_inputs(
    root: Path,
    template_files: list[str] | None = None,
    extra_files: Iterable[str] | None = None,
) -> dict[str, Any]:
    extra = set(extra_files or [])
    files: list[dict[str, str]] = []
    for path in _walk_files(root):
        rel = _rel(root, path)
        if (
            path.name
            in {"CMakeLists.txt", "CMakePresets.json", "cmake-source.json", "workbench.json"}
            or path.suffix.casefold() == ".cmake"
            or rel == "tool/build.py"
            or path.name == "workbench_sources.cmake"
            or rel in extra
        ):
            files.append({"path": rel, "hash": _sha_file(path)})
    files.sort(key=lambda item: item["path"].casefold())
    templates: list[dict[str, str]] = []
    for rel in sorted(set(template_files or [])):
        path = TEMPLATE_ROOT / rel
        if path.is_file():
            templates.append({"path": rel, "hash": _sha_file(path)})
    return {
        "files": files,
        "options": {},
        "generator": {"name": TOOL_NAME, "version": GENERATOR_VERSION},
        "templates": templates,
    }


def _make_plan_id(plan: dict[str, Any]) -> str:
    canonical = {
        "inputs": plan["inputs"],
        "protectedPaths": sorted(plan["protectedPaths"]),
        "actions": [
            {
                "kind": action["kind"],
                "path": action["path"],
                "beforeHash": action["beforeHash"],
                "afterHash": action["afterHash"],
            }
            for action in plan["actions"]
        ],
    }
    raw = json.dumps(canonical, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return _sha_bytes(raw.encode("utf-8"))


def _base_plan(root: Path, options: Options) -> dict[str, Any]:
    return {
        "schemaVersion": 1,
        "state": "ambiguous",
        "status": "needs_manual",
        "mode": "none",
        "message": "",
        "target": options.target,
        "cmakeFiles": [],
        "cmakeTargets": [],
        "presets": [],
        "sourceRoots": [],
        "sources": [],
        "excluded": [],
        "includeDirs": [],
        "defines": [],
        "missingInputs": [],
        "protectedPaths": [],
        "allowedWrites": [],
        "warnings": [],
        "inputs": {"files": [], "options": asdict(options), "generator": {"name": TOOL_NAME, "version": GENERATOR_VERSION}, "templates": []},
        "actions": [],
        "planId": "",
    }


def _finalize_plan(root: Path, plan: dict[str, Any], template_files: list[str] | None = None) -> dict[str, Any]:
    plan["actions"].sort(key=lambda a: a["path"].casefold())
    plan["allowedWrites"] = [a["path"] for a in plan["actions"]]
    resolved_options = options_from_plan(plan)
    extra_files: list[str] = []
    if resolved_options.hardware_description:
        try:
            rel = _clean_rel(resolved_options.hardware_description)
            path = root / rel
            if path.is_file() and _is_within(root, path):
                extra_files.append(rel)
        except (cmake_source.CliError, OSError, ValueError):
            pass
    inputs = _collect_inputs(root, template_files, extra_files)
    inputs["options"] = asdict(resolved_options)
    plan["inputs"] = inputs
    plan["planId"] = _make_plan_id(plan)
    return plan


def options_from_plan(plan: dict[str, Any]) -> Options:
    raw = plan.get("inputs", {}).get("options", {})
    if not isinstance(raw, dict):
        return Options()
    return Options(
        target=raw.get("target"),
        source_roots=list(raw.get("source_roots", [])),
        include_dirs=list(raw.get("include_dirs", [])),
        excludes=list(raw.get("excludes", [])),
        mcu=raw.get("mcu"),
        cpu=raw.get("cpu"),
        fpu=raw.get("fpu"),
        float_abi=raw.get("float_abi"),
        toolchain_file=raw.get("toolchain_file"),
        startup=raw.get("startup"),
        linker_script=raw.get("linker_script"),
        libc=raw.get("libc"),
        layout=raw.get("layout"),
        defines=list(raw.get("defines", [])),
        modules_confirmed=bool(raw.get("modules_confirmed", False)),
        hardware_description=raw.get("hardware_description"),
        ignore_cmake=list(raw.get("ignore_cmake", [])),
    )


def _template_file(rel: str) -> str:
    path = TEMPLATE_ROOT / rel
    if not path.is_file():
        raise ParseUnsupported(f"template file is missing or not a regular file: {rel} (root: {TEMPLATE_ROOT})")
    try:
        return _read_text(path)
    except (OSError, UnicodeError) as exc:
        raise ParseUnsupported(f"cannot read template file: {rel}: {exc}") from exc


def _render_s1_template(rel: str, content: str, target: str) -> str:
    """Apply the selected executable target to the CMake template output."""
    if rel == "obj/CMakeLists.txt":
        return re.sub(r"(?<![A-Za-z0-9_])app(?![A-Za-z0-9_])", lambda _match: target, content)
    return content


def _add_template_files(
    root: Path,
    actions: list[dict[str, Any]],
    rels: list[str],
    warnings: list[str],
    target: str = DEFAULT_S1_TARGET,
) -> None:
    rendered: list[tuple[str, str]] = [
        (rel, _render_s1_template(rel, _template_file(rel), target))
        for rel in rels
    ]
    for rel, content in rendered:
        path = root / rel
        if path.exists() and not path.is_file():
            raise ParseUnsupported(f"existing path conflicts with template file: {rel}")
        encoded = content.encode("utf-8")
        if path.exists():
            if path.read_bytes() != encoded:
                raise ParseUnsupported(f"existing file conflicts with template: {rel}")
            continue
        actions.append(
            {
                "kind": "create",
                "path": rel,
                "beforeHash": None,
                "afterHash": _sha_bytes(encoded),
                "content": content,
            }
        )


def _plan_s1(root: Path, options: Options) -> dict[str, Any]:
    plan = _base_plan(root, options)
    plan["state"] = "no_cmake"
    plan["mode"] = "bootstrap"
    missing: list[str] = []
    if not options.target:
        missing.append("target")
    for key in ("mcu", "cpu", "fpu", "float_abi", "libc", "toolchain_file", "startup", "linker_script"):
        if not getattr(options, key):
            missing.append(key.replace("_", "-"))
    plan["missingInputs"] = missing
    if missing:
        plan["status"] = "needs_input"
        plan["message"] = "missing required S1 bootstrap inputs"
        return _finalize_plan(root, plan)
    if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_.+-]*", options.target or ""):
        plan["status"] = "needs_input"
        plan["missingInputs"].append("target")
        plan["message"] = "target must be a safe CMake target name (letters, digits, _, ., + or -)"
        return _finalize_plan(root, plan)
    if options.cpu != "cortex-m7" or options.fpu != "fpv5-d16" or options.float_abi != "hard" or options.libc != "none":
        plan["status"] = "out_of_scope"
        plan["message"] = "S1 first version supports only the Cortex-M7/fpv5-d16/hard-float/-nostdlib template profile"
        return _finalize_plan(root, plan)
    if (
        options.toolchain_file != "obj/cmake/arm-none-eabi.cmake"
        or options.startup != "obj/startup.c"
        or options.linker_script != "obj/linker.ld"
    ):
        plan["status"] = "needs_manual"
        plan["message"] = "S1 first version requires the template build paths obj/cmake/arm-none-eabi.cmake, obj/startup.c and obj/linker.ld"
        return _finalize_plan(root, plan)
    target = options.target or DEFAULT_S1_TARGET
    plan["target"] = target
    source_roots = [_clean_rel(v, allow_dot=True) for v in options.source_roots] if options.source_roots else ["source"]
    for root_rel in source_roots:
        if not (root / root_rel).is_dir():
            plan["status"] = "needs_input"
            plan["missingInputs"].append(f"source-root:{root_rel}")
            plan["message"] = f"source root does not exist: {root_rel}"
            return _finalize_plan(root, plan)
    excludes = sorted({_clean_rel(v) for v in options.excludes}, key=str.casefold)
    excluded_files = {_clean_rel(options.startup), _clean_rel(options.linker_script)}
    sources = _scan_sources(root, source_roots, excludes, excluded_files)
    if not sources:
        plan["status"] = "needs_input"
        plan["missingInputs"].append("sources")
        plan["message"] = "no .c/.S sources found under the selected source roots"
        return _finalize_plan(root, plan)
    plan["sourceRoots"] = source_roots
    plan["sources"] = sources
    plan["excluded"] = excludes
    config_path = root / "cmake-source.json"
    if config_path.exists():
        try:
            existing = _existing_config(root)
        except ParseUnsupported as exc:
            plan["status"] = "needs_manual"
            plan["message"] = str(exc)
            return _finalize_plan(root, plan)
        if existing is not None:
            if existing["target"] != target or existing["manifest"] != DEFAULT_S1_MANIFEST or existing["sourceRoots"] != source_roots:
                plan["status"] = "needs_manual"
                plan["message"] = "existing cmake-source.json conflicts with the bootstrap plan"
                return _finalize_plan(root, plan)
            config = existing
        else:
            config = None
    else:
        config = None
    if config is None:
        config = {
            "sourceRoots": source_roots,
            "target": target,
            "manifest": DEFAULT_S1_MANIFEST,
            "exclude": excludes,
            "sources": sources,
            "includeDirs": sorted({_clean_rel(v) for v in options.include_dirs}, key=str.casefold),
            "includeVisibility": "PUBLIC",
        }
    actions: list[dict[str, Any]] = []
    template_files = [
        "obj/CMakeLists.txt",
        "obj/CMakePresets.json",
        "obj/linker.ld",
        "obj/startup.c",
        "obj/cmake/arm-none-eabi.cmake",
    ]
    try:
        _add_template_files(root, actions, template_files, plan["warnings"], target)
        manifest_rel = config["manifest"]
        manifest_content = cmake_source.render_manifest(root, config)
        manifest_action = _manifest_action(root, manifest_rel, manifest_content)
        if manifest_action is not None:
            actions.append(manifest_action)
        if config_path.exists():
            # Existing config is authoritative; never rewrite it in bootstrap.
            pass
        else:
            actions.append(
                {
                    "kind": "create",
                    "path": "cmake-source.json",
                    "beforeHash": None,
                    "afterHash": _sha_bytes(_config_json(config).encode("utf-8")),
                    "content": _config_json(config),
                }
            )
        workbench_json = root / "workbench.json"
        tool_build = root / "tool" / "build.py"
        if not workbench_json.exists() and not tool_build.exists():
            template_wb = json.loads(_template_file("workbench.json"))
            template_wb["name"] = root.name
            wb_content = _json_text(template_wb)
            _add_action(actions, workbench_json, root, wb_content)
            _add_action(actions, tool_build, root, _template_file("tool/build.py"))
            template_files.extend(["workbench.json", "tool/build.py"])
        elif workbench_json.exists() != tool_build.exists():
            plan["warnings"].append("workbench.json/tool/build.py pair is incomplete; left untouched for manual review")
    except ParseUnsupported as exc:
        plan["status"] = "needs_manual"
        plan["message"] = str(exc)
        plan["actions"] = []
        return _finalize_plan(root, plan)
    plan["actions"] = actions
    plan["status"] = "ready"
    plan["mode"] = "bootstrap"
    plan["message"] = "template-compatible S1 bootstrap plan is ready"
    return _finalize_plan(root, plan, template_files)


def _flat_toolchain_text(options: Options, linker_script: str) -> str:
    fpu_flag = "" if options.fpu == "none" else f" -mfpu={options.fpu}"
    target_flags = f"-mcpu={options.cpu} -mthumb{fpu_flag} -mfloat-abi={options.float_abi}"
    lines = [
        "set(CMAKE_SYSTEM_NAME Generic)",
        "set(CMAKE_SYSTEM_PROCESSOR arm)",
        "",
        "set(CMAKE_C_COMPILER arm-none-eabi-gcc)",
        "set(CMAKE_CXX_COMPILER arm-none-eabi-g++)",
        "set(CMAKE_ASM_COMPILER arm-none-eabi-gcc)",
        "set(CMAKE_OBJCOPY arm-none-eabi-objcopy)",
        "set(CMAKE_SIZE arm-none-eabi-size)",
        "",
        'set(CMAKE_EXECUTABLE_SUFFIX_ASM ".elf")',
        'set(CMAKE_EXECUTABLE_SUFFIX_C ".elf")',
        'set(CMAKE_EXECUTABLE_SUFFIX_CXX ".elf")',
        "set(CMAKE_TRY_COMPILE_TARGET_TYPE STATIC_LIBRARY)",
        "",
        f'set(TARGET_FLAGS "{target_flags}")',
        'set(CMAKE_C_FLAGS_INIT "${TARGET_FLAGS} -ffunction-sections -fdata-sections")',
        # Pin final per-config flags as cache entries. *_INIT is appended to
        # CMake's compiler defaults, which leaves -O3 after -Os and -g after
        # -Og/-g3 in the effective command line.
        'set(CMAKE_C_FLAGS_DEBUG "-Og -g3" CACHE STRING "C flags for Debug" FORCE)',
        'set(CMAKE_C_FLAGS_RELEASE "-Os -g0 -DNDEBUG" CACHE STRING "C flags for Release" FORCE)',
        'set(CMAKE_CXX_FLAGS_INIT "${TARGET_FLAGS} -ffunction-sections -fdata-sections")',
        'set(CMAKE_CXX_FLAGS_DEBUG "-Og -g3" CACHE STRING "C++ flags for Debug" FORCE)',
        'set(CMAKE_CXX_FLAGS_RELEASE "-Os -g0 -DNDEBUG" CACHE STRING "C++ flags for Release" FORCE)',
        'set(CMAKE_ASM_FLAGS_INIT "${TARGET_FLAGS} -x assembler-with-cpp")',
        'set(CMAKE_ASM_FLAGS_DEBUG "-g3" CACHE STRING "ASM flags for Debug" FORCE)',
        'set(CMAKE_ASM_FLAGS_RELEASE "-g0" CACHE STRING "ASM flags for Release" FORCE)',
        (
            'set(CMAKE_EXE_LINKER_FLAGS_INIT "${TARGET_FLAGS} --specs=nano.specs '
            "--specs=nosys.specs "
            "-Wl,--gc-sections "
            f"-T${{CMAKE_SOURCE_DIR}}/{linker_script} "
            "-Wl,-Map=${CMAKE_BINARY_DIR}/${CMAKE_PROJECT_NAME}.map "
            '-Wl,--print-memory-usage")'
        ),
        "",
    ]
    return "\n".join(lines)


def _flat_presets_text(toolchain_file: str) -> str:
    data = {
        "version": 3,
        "configurePresets": [
            {
                "name": "default",
                "hidden": True,
                "generator": "Unix Makefiles",
                "binaryDir": "${sourceDir}/build/${presetName}",
                "toolchainFile": "${sourceDir}/" + toolchain_file,
            },
            {
                "name": "Debug",
                "inherits": "default",
                "cacheVariables": {"CMAKE_BUILD_TYPE": "Debug"},
            },
            {
                "name": "Release",
                "inherits": "default",
                "cacheVariables": {"CMAKE_BUILD_TYPE": "Release"},
            },
        ],
        "buildPresets": [
            {"name": "Debug", "configurePreset": "Debug"},
            {"name": "Release", "configurePreset": "Release"},
        ],
    }
    return json.dumps(data, ensure_ascii=False, indent=2) + "\n"


def _flat_cmake_lists_text(
    target: str,
    mcu: str,
    defines: list[str],
    startup: str,
    manifest: str,
) -> str:
    lines = [
        "cmake_minimum_required(VERSION 3.22)",
        "",
        "set(CMAKE_C_STANDARD 11)",
        "set(CMAKE_C_STANDARD_REQUIRED ON)",
        "set(CMAKE_C_EXTENSIONS ON)",
        "set(CMAKE_EXPORT_COMPILE_COMMANDS TRUE)",
        "",
        f"project({target} C ASM)",
        f"add_executable({target})",
        "",
        f"target_sources({target} PRIVATE",
        f'    "${{CMAKE_CURRENT_LIST_DIR}}/{startup}"',
        ")",
        "",
        f"target_compile_definitions({target} PRIVATE",
        f"    {mcu}",
    ]
    for define in defines:
        if define == mcu:
            continue
        if define.split("=", 1)[0] == "DEBUG":
            # DEBUG is a Debug-configuration macro; keep it out of Release
            # (Release still gets NDEBUG from the pinned flags above).
            lines.append(f'    "$<$<CONFIG:Debug>:{define}>"')
        else:
            lines.append(f"    {define}")
    lines.extend(
        [
            ")",
            "",
            f'include("${{CMAKE_CURRENT_LIST_DIR}}/{manifest}")',
            "",
            # Bare-metal newlib-nano may pull libm helpers for math calls such
            # as sqrt/pow; link libm for every flat-cubemx target. nosys specs
            # are part of the linker flags so newlib syscall stubs stay weak
            # and a project's RTT _write/_write_r can still override them.
            f"target_link_libraries({target} PRIVATE m)",
            "",
            f"add_custom_command(TARGET {target} POST_BUILD",
            (
                f"    COMMAND ${{CMAKE_OBJCOPY}} -O ihex "
                f"$<TARGET_FILE:{target}> ${{CMAKE_BINARY_DIR}}/{target}.hex"
            ),
            f'    COMMENT "Generating {target}.hex"',
            ")",
            "",
        ]
    )
    return "\n".join(lines)


def _append_flat_generated(
    actions: list[dict[str, Any]],
    path: Path,
    root: Path,
    content: str,
    label: str,
) -> None:
    encoded = content.encode("utf-8")
    rel = _rel(root, path)
    if path.exists():
        if not path.is_file() or path.read_bytes() != encoded:
            raise ParseUnsupported(
                f"existing {label} conflicts with flat-cubemx plan; refusing to overwrite: {rel}"
            )
        return
    actions.append(
        {
            "kind": "create",
            "path": rel,
            "beforeHash": None,
            "afterHash": _sha_bytes(encoded),
            "content": content,
        }
    )


def _apply_hardware_description(root: Path, options: Options) -> tuple[Options, dict[str, Any]]:
    """Fill missing flat-build parameters from confirmed target.mcu facts.

    Explicit CLI values win only when equal to a confirmed hardware fact; a
    mismatch is an error rather than a silent override. Inferred or unreviewed
    facts are reported as unresolved and never auto-fill the plan.
    """
    rel = _clean_rel(options.hardware_description or "")
    path = root / rel
    if not _is_within(root, path):
        raise ProfileInputError("hardware-description path must stay inside the project")
    if not path.is_file():
        raise ProfileInputError(f"hardware-description file not found: {rel}")
    try:
        doc = json.loads(_read_text(path))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise ProfileInputError(f"cannot read hardware-description {rel}: {exc}") from exc
    if not isinstance(doc, dict):
        raise ProfileInputError("hardware-description top-level value must be an object")
    target = doc.get("target")
    mcu = target.get("mcu") if isinstance(target, dict) else None
    if not isinstance(mcu, dict):
        raise ProfileInputError("hardware-description has no target.mcu capability block")
    issues = doc.get("issues")
    if isinstance(issues, list):
        for issue in issues:
            if (
                not isinstance(issue, dict)
                or issue.get("status") != "open"
                or issue.get("severity") != "blocking"
            ):
                continue
            fields = issue.get("affected_fields")
            if isinstance(fields, list) and any(
                isinstance(field, str)
                and (field == "target.mcu" or field.startswith("target.mcu."))
                for field in fields
            ):
                raise ProfileInputError(
                    "hardware-description has an open blocking issue affecting target.mcu: "
                    f"{issue.get('id')}"
                )
    derived: dict[str, str] = {}
    unresolved: list[str] = []
    for mcu_key, option_key in (("core", "cpu"), ("fpu", "fpu"), ("float_abi", "float_abi")):
        fact = mcu.get(mcu_key)
        value = fact.get("value") if isinstance(fact, dict) else None
        status = fact.get("status") if isinstance(fact, dict) else None
        if not isinstance(value, str) or not value.strip():
            unresolved.append(f"target.mcu.{mcu_key} (missing)")
            continue
        value = value.strip()
        if status != "confirmed":
            unresolved.append(f"target.mcu.{mcu_key}={value} ({status or 'missing status'})")
            continue
        explicit = getattr(options, option_key)
        if explicit is not None and explicit != value:
            raise ProfileInputError(
                f"--{option_key.replace('_', '-')}={explicit} conflicts with confirmed "
                f"hardware-description target.mcu.{mcu_key}={value}"
            )
        if explicit is None:
            options = replace(options, **{option_key: value})
            derived[option_key] = value
    family_fact = mcu.get("toolchain_family")
    family_value = family_fact.get("value") if isinstance(family_fact, dict) else None
    if isinstance(family_fact, dict) and family_fact.get("status") == "confirmed":
        if not isinstance(family_value, str) or family_value.strip() != FLAT_TOOLCHAIN_FAMILY:
            raise ProfileInputError(
                f"unsupported hardware-description toolchain_family {family_value!r}; "
                f"flat-cubemx supports {FLAT_TOOLCHAIN_FAMILY!r}",
                "out_of_scope",
            )
    summary = {
        "path": rel,
        "sha256": _sha_file(path),
        "documentStatus": doc.get("status"),
        "toolchainFamily": family_value if isinstance(family_value, str) else None,
        "derived": derived,
        "unresolved": unresolved,
    }
    return options, summary


def _plan_flat_cubemx(root: Path, options: Options) -> dict[str, Any]:
    if not options.libc:
        options = replace(options, libc=DEFAULT_FLAT_LIBC)
    if options.float_abi == "soft" and options.fpu == "softvfp":
        # Keil/legacy projects sometimes describe the soft-float profile as
        # "softvfp"; it is not a valid GNU -mfpu value, so canonicalize it to
        # the no-FPU sentinel and omit -mfpu from the generated toolchain.
        options = replace(options, fpu="none")
    hardware_profile: dict[str, Any] | None = None
    if options.hardware_description:
        try:
            options, hardware_profile = _apply_hardware_description(root, options)
        except ProfileInputError as exc:
            plan = _base_plan(root, options)
            plan["state"] = "no_cmake"
            plan["mode"] = "flat-cubemx"
            plan["libc"] = options.libc
            plan["modulesConfirmed"] = bool(options.modules_confirmed)
            plan["status"] = exc.status
            plan["message"] = str(exc)
            return _finalize_plan(root, plan)
    plan = _base_plan(root, options)
    plan["state"] = "no_cmake"
    plan["mode"] = "flat-cubemx"
    plan["libc"] = options.libc
    plan["modulesConfirmed"] = bool(options.modules_confirmed)
    if hardware_profile is not None:
        plan["hardwareProfile"] = hardware_profile
        if hardware_profile["unresolved"]:
            plan["warnings"].append(
                "hardware-description facts not confirmed (not auto-filled; supply explicit "
                "--cpu/--fpu/--float-abi or confirm them): "
                + ", ".join(hardware_profile["unresolved"])
            )
    missing: list[str] = []
    if not options.target:
        missing.append("target")
    for key in ("mcu", "cpu", "fpu", "float_abi", "toolchain_file", "startup", "linker_script"):
        if not getattr(options, key):
            missing.append(key.replace("_", "-"))
    if not options.source_roots:
        missing.append("source-root")
    if not options.modules_confirmed:
        missing.append("modules-confirmation")
    plan["missingInputs"] = missing
    if missing:
        plan["status"] = "needs_input"
        if "modules-confirmation" in missing:
            plan["message"] = (
                "modules to compile must be confirmed by the user; review the candidate "
                "modules/source roots with the user, then pass --confirm-modules"
            )
        else:
            plan["message"] = "missing required flat-cubemx adaptation inputs"
            if hardware_profile and hardware_profile["unresolved"]:
                plan["message"] += (
                    "; hardware-description did not auto-fill: "
                    + ", ".join(hardware_profile["unresolved"])
                )
        return _finalize_plan(root, plan)
    target = options.target or ""
    if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_.+-]*", target):
        plan["status"] = "needs_input"
        plan["missingInputs"].append("target")
        plan["message"] = "target must be a safe CMake target name (letters, digits, _, ., + or -)"
        return _finalize_plan(root, plan)
    if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", options.mcu or ""):
        plan["status"] = "needs_input"
        plan["missingInputs"].append("mcu")
        plan["message"] = "mcu must be a safe C preprocessor identifier (for example STM32H743xx)"
        return _finalize_plan(root, plan)
    profile = (options.cpu or "", options.fpu or "", options.float_abi or "")
    if profile not in FLAT_TARGET_PROFILES or options.libc != "newlib-nano":
        plan["status"] = "out_of_scope"
        supported = ", ".join(
            f"{cpu}/{fpu}/{abi}"
            for cpu, fpu, abi in sorted(FLAT_TARGET_PROFILES)
        )
        plan["message"] = (
            "flat-cubemx supports only newlib-nano with an explicit, validated "
            f"Cortex-M cpu/fpu/float-abi profile; got {profile[0]}/{profile[1]}/{profile[2]}; "
            f"supported profiles: {supported}"
        )
        return _finalize_plan(root, plan)
    defines: list[str] = []
    for raw in options.defines:
        value = str(raw).strip()
        if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*(?:=[A-Za-z0-9_.+-]+)?", value):
            plan["status"] = "needs_input"
            plan["missingInputs"].append("define")
            plan["message"] = "define must be NAME or NAME=VALUE using letters, digits, _, ., + or -"
            return _finalize_plan(root, plan)
        if value not in defines:
            defines.append(value)
    try:
        source_roots: list[str] = []
        seen_roots: set[str] = set()
        for raw in options.source_roots:
            rel = _clean_rel(raw, allow_dot=True)
            if rel.casefold() not in seen_roots:
                seen_roots.add(rel.casefold())
                source_roots.append(rel)
        excludes = sorted(
            {_clean_rel(raw) for raw in options.excludes},
            key=str.casefold,
        )
        include_dirs = sorted(
            {_clean_rel(raw) for raw in options.include_dirs},
            key=str.casefold,
        )
        ignore_cmake = sorted(
            {_clean_rel(raw) for raw in options.ignore_cmake},
            key=str.casefold,
        )
        startup = _clean_rel(options.startup or "")
        linker_script = _clean_rel(options.linker_script or "")
        toolchain_file = _clean_rel(options.toolchain_file or "")
    except cmake_source.CliError as exc:
        plan["status"] = "needs_input"
        plan["message"] = str(exc)
        return _finalize_plan(root, plan)
    for ignore_rel in ignore_cmake:
        if not (root / ignore_rel).exists():
            plan["status"] = "needs_input"
            plan["missingInputs"].append(f"ignore-cmake:{ignore_rel}")
            plan["message"] = f"ignore-cmake path does not exist: {ignore_rel}"
            return _finalize_plan(root, plan)
    for root_rel in source_roots:
        path = root if root_rel == "." else root / root_rel
        if not path.is_dir():
            plan["status"] = "needs_input"
            plan["missingInputs"].append(f"source-root:{root_rel}")
            plan["message"] = f"source root does not exist: {root_rel}"
            return _finalize_plan(root, plan)
    for include_rel in include_dirs:
        if not (root / include_rel).is_dir():
            plan["status"] = "needs_input"
            plan["missingInputs"].append(f"include-dir:{include_rel}")
            plan["message"] = f"include directory does not exist: {include_rel}"
            return _finalize_plan(root, plan)
    for option_name, rel in (("startup", startup), ("linker-script", linker_script)):
        if not (root / rel).is_file():
            plan["status"] = "needs_input"
            plan["missingInputs"].append(option_name)
            plan["message"] = f"{option_name.replace('-', ' ')} file not found: {rel}"
            return _finalize_plan(root, plan)
    if startup == linker_script:
        plan["status"] = "needs_input"
        plan["missingInputs"].append("startup")
        plan["message"] = "startup and linker-script must be different files"
        return _finalize_plan(root, plan)
    manifest = FLAT_CUBEMX_MANIFEST
    if toolchain_file in {
        startup,
        linker_script,
        manifest,
        "cmake-source.json",
        "CMakeLists.txt",
        "CMakePresets.json",
    }:
        plan["status"] = "needs_input"
        plan["missingInputs"].append("toolchain-file")
        plan["message"] = f"toolchain-file conflicts with an input or generated path: {toolchain_file}"
        return _finalize_plan(root, plan)
    if Path(toolchain_file).suffix.casefold() != ".cmake":
        plan["status"] = "needs_input"
        plan["missingInputs"].append("toolchain-file")
        plan["message"] = "toolchain-file must be a project-relative .cmake path"
        return _finalize_plan(root, plan)
    plan["target"] = target
    plan["sourceRoots"] = source_roots
    plan["excluded"] = excludes
    plan["includeDirs"] = include_dirs
    plan["defines"] = defines
    plan["protectedPaths"] = sorted({startup, linker_script})
    actions: list[dict[str, Any]] = []
    try:
        markers = _find_non_cmake_markers(root)
        if markers:
            plan["state"] = "unsupported"
            plan["status"] = "out_of_scope"
            plan["message"] = "non-CMake build markers coexist with flat adaptation: " + ", ".join(markers)
            return _finalize_plan(root, plan)
        project_files, unrelated_files, presets = _find_cmake_files(root)
        if ignore_cmake:
            project_files, unrelated_files, presets, ignored_cmake = _filter_ignored_cmake(
                root, project_files, unrelated_files, presets, ignore_cmake
            )
            plan["ignoredCmake"] = ignored_cmake
        if unrelated_files:
            raise ParseUnsupported(
                "unrelated CMake files exist; refusing flat-cubemx adaptation "
                "(pass --ignore-cmake <path> to ignore vendored third-party CMake files): "
                + ", ".join(_rel(root, p) for p in unrelated_files)
            )
        for path in project_files:
            if _rel(root, path) != "CMakeLists.txt":
                raise ParseUnsupported(
                    f"unexpected CMakeLists outside root build contract: {_rel(root, path)} "
                    "(pass --ignore-cmake <path> to ignore vendored third-party CMake files)"
                )
        for path in presets:
            if _rel(root, path) != "CMakePresets.json":
                raise ParseUnsupported(
                    f"unexpected CMakePresets outside root build contract: {_rel(root, path)} "
                    "(pass --ignore-cmake <path> to ignore vendored third-party CMake files)"
                )
        existing = _existing_config(root)
        if existing is not None:
            if (
                existing["target"] != target
                or existing["manifest"] != manifest
                or existing["sourceRoots"] != source_roots
                or existing["exclude"] != excludes
                or existing["includeDirs"] != include_dirs
            ):
                raise ParseUnsupported(
                    "existing cmake-source.json conflicts with flat-cubemx plan options"
                )
            config = existing
            if not config["sources"]:
                raise ParseUnsupported("existing cmake-source.json has no sources")
        else:
            sources = _scan_sources(
                root,
                source_roots,
                excludes,
                {startup, linker_script},
            )
            if not sources:
                plan["status"] = "needs_input"
                plan["missingInputs"].append("sources")
                plan["message"] = "no .c/.S sources found under the selected source roots"
                return _finalize_plan(root, plan)
            config = {
                "sourceRoots": source_roots,
                "target": target,
                "manifest": manifest,
                "exclude": excludes,
                "sources": sources,
                "includeDirs": include_dirs,
                "includeVisibility": "PUBLIC",
            }
        plan["sources"] = config["sources"]
        plan["includeDirs"] = config["includeDirs"]
        plan["state"] = (
            "existing_cmake"
            if (root / "CMakeLists.txt").exists() or (root / "CMakePresets.json").exists()
            else "no_cmake"
        )
        cmake_text = _flat_cmake_lists_text(
            target,
            options.mcu or "",
            defines,
            startup,
            manifest,
        )
        presets_text = _flat_presets_text(toolchain_file)
        toolchain_text = _flat_toolchain_text(options, linker_script)
        _append_flat_generated(actions, root / "CMakeLists.txt", root, cmake_text, "CMakeLists.txt")
        _append_flat_generated(actions, root / "CMakePresets.json", root, presets_text, "CMakePresets.json")
        _append_flat_generated(
            actions,
            root / toolchain_file,
            root,
            toolchain_text,
            "toolchain file",
        )
        if existing is None:
            _append_flat_generated(
                actions,
                root / "cmake-source.json",
                root,
                _config_json(config),
                "cmake-source.json",
            )
        manifest_action = _manifest_action(
            root,
            manifest,
            cmake_source.render_manifest(root, config),
        )
        if manifest_action is not None:
            actions.append(manifest_action)
    except ParseUnsupported as exc:
        plan["status"] = "needs_manual"
        plan["message"] = str(exc)
        plan["actions"] = []
        return _finalize_plan(root, plan)
    plan["actions"] = actions
    plan["status"] = "ready"
    plan["message"] = "flat-layout project CMake adaptation plan is ready"
    return _finalize_plan(root, plan)


def _append_include_after_target(text: str, target: dict[str, Any], manifest_rel: str) -> str:
    cmd = target["command"]
    kept = target["kept_raw"]
    new_call = f"{cmd['name']}({' '.join(kept)})"
    new_text = text[:cmd["start"]] + new_call + text[cmd["end"]:]
    end = cmd["start"] + len(new_call)
    insert = f"\ninclude(${{CMAKE_CURRENT_LIST_DIR}}/{manifest_rel})\n"
    return new_text[:end] + insert + new_text[end:]


def _patch_cubemx_top(text: str, project_target: str) -> str | None:
    if "add_subdirectory(cmake/Usr)" not in text:
        lines = text.splitlines(keepends=True)
        insert_at = None
        for i, line in enumerate(lines):
            if "add_subdirectory(cmake/stm32cubemx)" in line:
                insert_at = i + 1
                break
        if insert_at is None:
            for i, line in enumerate(lines):
                if "add_executable(" in line:
                    insert_at = i + 1
                    break
        if insert_at is None:
            return None
        lines.insert(insert_at, "add_subdirectory(cmake/Usr)\n")
        text = "".join(lines)
    if "usr" not in text:
        # Add usr to the first target_link_libraries command, preferably one
        # that links stm32cubemx or the firmware executable.
        try:
            commands = _scan_commands(text)
        except ParseUnsupported:
            return None
        chosen = None
        for cmd in commands:
            if cmd["name"].casefold() != "target_link_libraries":
                continue
            tokens = _tokenize_args(cmd["body"])
            if not tokens:
                continue
            if "stm32cubemx" in tokens or (tokens and tokens[0] == project_target):
                chosen = cmd
                break
        if chosen is None:
            for cmd in commands:
                if cmd["name"].casefold() == "target_link_libraries":
                    chosen = cmd
                    break
        if chosen is None:
            return None
        body = chosen["body"]
        trimmed = body.rstrip()
        if not trimmed.endswith(")"):
            # _scan_commands strips the outer parentheses from body.
            pass
        new_body = body.rstrip() + "\n    usr\n"
        text = text[:chosen["start"]] + "target_link_libraries(" + new_body + ")" + text[chosen["end"]:]
    return text


def _plan_cubemx(root: Path, options: Options, parsed_files: list[dict[str, Any]], plan: dict[str, Any]) -> dict[str, Any]:
    plan["state"] = "existing_cmake"
    plan["mode"] = "adapt"
    plan["target"] = "usr"
    plan["protectedPaths"] = sorted(
        {
            "obj/cmake/stm32cubemx",
            "source/core",
            "source/stm_hal_ll",
            "source/main.c",
        }
    )
    existing = None
    if (root / "cmake-source.json").exists():
        try:
            existing = _existing_config(root)
        except ParseUnsupported as exc:
            plan["status"] = "needs_manual"
            plan["message"] = str(exc)
            return _finalize_plan(root, plan)
    source_roots = list(existing["sourceRoots"]) if existing else (options.source_roots or ["source"])
    source_roots = [_clean_rel(v, allow_dot=True) for v in source_roots]
    excludes = sorted(
        {_clean_rel(v) for v in (existing["exclude"] if existing else (options.excludes or CUBEMX_EXCLUDES))},
        key=str.casefold,
    )
    excluded_files = {_clean_rel(v) for v in (options.startup, options.linker_script) if v}
    if existing:
        sources = existing["sources"]
        manifest = existing["manifest"]
        include_dirs = existing["includeDirs"]
        visibility = existing["includeVisibility"]
    else:
        sources = _scan_sources(root, source_roots, excludes, excluded_files)
        manifest = CUBEMX_MANIFEST
        include_dirs = sorted({_clean_rel(v) for v in options.include_dirs}, key=str.casefold)
        visibility = "PUBLIC"
    config = {
        "sourceRoots": source_roots,
        "target": "usr",
        "manifest": manifest,
        "exclude": excludes,
        "sources": sources,
        "includeDirs": include_dirs,
        "includeVisibility": visibility,
    }
    plan["sourceRoots"] = source_roots
    plan["sources"] = sources
    plan["excluded"] = excludes
    plan["includeDirs"] = include_dirs
    actions: list[dict[str, Any]] = []
    try:
        usr_cmake = root / "obj" / "cmake" / "Usr" / "CMakeLists.txt"
        if not usr_cmake.exists():
            _add_action(actions, usr_cmake, root, CUBEMX_USR_CMAKE)
        else:
            usr_text = _read_text(usr_cmake)
            if "workbench_sources.cmake" not in usr_text:
                marker = "add_library(usr OBJECT)"
                if marker not in usr_text:
                    raise ParseUnsupported("existing Usr CMakeLists has no add_library(usr OBJECT)")
                new_usr = usr_text.replace(
                    marker,
                    marker + '\ninclude("${CMAKE_CURRENT_LIST_DIR}/workbench_sources.cmake")',
                    1,
                )
                _add_action(actions, usr_cmake, root, new_usr)
        top = root / "obj" / "CMakeLists.txt"
        if not top.exists():
            raise ParseUnsupported("CubeMX project has no obj/CMakeLists.txt")
        top_text = _read_text(top)
        patched_top = _patch_cubemx_top(top_text, options.target or "")
        if patched_top is None:
            raise ParseUnsupported("cannot identify top-level CMakeLists integration point for usr")
        if patched_top != top_text:
            _add_action(actions, top, root, patched_top)
        config_path = root / "cmake-source.json"
        if existing is None:
            _add_action(actions, config_path, root, _config_json(config))
        else:
            if existing["target"] != "usr" or existing["manifest"] != manifest:
                raise ParseUnsupported("existing cmake-source.json conflicts with CubeMX Usr plan")
        manifest_content = cmake_source.render_manifest(root, config)
        manifest_action = _manifest_action(root, manifest, manifest_content)
        if manifest_action is not None:
            actions.append(manifest_action)
    except ParseUnsupported as exc:
        plan["status"] = "needs_manual"
        plan["message"] = str(exc)
        plan["actions"] = []
        return _finalize_plan(root, plan)
    plan["actions"] = actions
    plan["status"] = "ready"
    plan["message"] = "CubeMX Usr layer adaptation plan is ready"
    return _finalize_plan(root, plan)


def _plan_existing(root: Path, options: Options, parsed_files: list[dict[str, Any]], plan: dict[str, Any]) -> dict[str, Any]:
    plan["state"] = "existing_cmake"
    plan["mode"] = "adapt"
    target, errors = _select_target(root, parsed_files, options)
    if target is None:
        plan["state"] = "ambiguous"
        plan["status"] = "needs_manual"
        plan["message"] = "; ".join(errors) or "no target"
        return _finalize_plan(root, plan)
    plan["target"] = target["name"]
    parsed = next(p for p in parsed_files if p["path"] == target["file"])
    if parsed["unsafe"]:
        plan["state"] = "ambiguous"
        plan["status"] = "needs_manual"
        plan["message"] = "; ".join(parsed["unsafe"])
        return _finalize_plan(root, plan)
    existing = None
    if (root / "cmake-source.json").exists():
        try:
            existing = _existing_config(root)
        except ParseUnsupported as exc:
            plan["state"] = "ambiguous"
            plan["status"] = "needs_manual"
            plan["message"] = str(exc)
            return _finalize_plan(root, plan)
    if existing is not None and existing["target"] != target["name"]:
        plan["state"] = "ambiguous"
        plan["status"] = "needs_manual"
        plan["message"] = "existing cmake-source.json target conflicts with selected CMake target"
        return _finalize_plan(root, plan)
    has_include, after = _manifest_include_info(parsed, target)
    if has_include and not after:
        plan["state"] = "ambiguous"
        plan["status"] = "needs_manual"
        plan["message"] = "workbench_sources.cmake is included before the target is created"
        return _finalize_plan(root, plan)
    explicit_sources = list(target["sources"])
    extra_target_sources: list[str] = []
    for entry in parsed["target_sources"]:
        if entry["target"] == target["name"]:
            for source in entry["sources"]:
                if not _is_startup_like(source):
                    extra_target_sources.append(source)
    if extra_target_sources:
        plan["state"] = "ambiguous"
        plan["status"] = "needs_manual"
        plan["message"] = "target_sources() carries explicit user sources that cannot be safely migrated"
        return _finalize_plan(root, plan)
    if has_include and explicit_sources:
        plan["state"] = "ambiguous"
        plan["status"] = "needs_manual"
        plan["message"] = "explicit target sources coexist with workbench_sources.cmake (dual source truth)"
        return _finalize_plan(root, plan)
    config: dict[str, Any] | None = existing
    manifest_rel: str
    if existing is None:
        manifest_rel = _manifest_rel_for(target["file"], root)
        source_roots = _infer_source_roots(root, explicit_sources, options)
        excludes = sorted({_clean_rel(v) for v in options.excludes}, key=str.casefold)
        config = {
            "sourceRoots": source_roots,
            "target": target["name"],
            "manifest": manifest_rel,
            "exclude": excludes,
            "sources": explicit_sources,
            "includeDirs": sorted({_clean_rel(v) for v in options.include_dirs}, key=str.casefold),
            "includeVisibility": "PUBLIC",
        }
    else:
        manifest_rel = existing["manifest"]
        source_roots = existing["sourceRoots"]
        excludes = existing["exclude"]
        config = existing
    plan["sourceRoots"] = source_roots
    plan["sources"] = config["sources"]
    plan["excluded"] = excludes
    plan["includeDirs"] = config["includeDirs"]
    actions: list[dict[str, Any]] = []
    try:
        if has_include:
            # Already manifest-driven. Existing config is authoritative; only
            # create a missing manifest if a config exists.
            if existing is None:
                raise ParseUnsupported("manifest is included but cmake-source.json is missing")
            manifest_content = cmake_source.render_manifest(root, config)
            manifest_action = _manifest_action(root, manifest_rel, manifest_content)
            if manifest_action is not None:
                actions.append(manifest_action)
        else:
            if existing is not None:
                # An existing config is authoritative; do not silently replace
                # a source list that disagrees with the target enumeration.
                if sorted(config["sources"], key=str.casefold) != sorted(explicit_sources, key=str.casefold):
                    raise ParseUnsupported("existing cmake-source.json sources conflict with CMake target sources")
            # Ensure the variable model did not hide a shared variable.
            for raw in target["raw_tokens"]:
                for name in _VAR_RE.findall(raw):
                    if name in {"PROJECT_NAME", "CMAKE_PROJECT_NAME"}:
                        continue
                    if name not in parsed["variables"]:
                        raise ParseUnsupported(f"unresolved variable {name}")
                    for other in parsed["targets"]:
                        if other is target:
                            continue
                        if any(name in raw_other for raw_other in other["raw_tokens"]):
                            raise ParseUnsupported(f"source variable {name} is shared with another target")
            if not explicit_sources:
                raise ParseUnsupported("no explicit target sources to switch")
            manifest_content = cmake_source.render_manifest(root, config)
            manifest_action = _manifest_action(root, manifest_rel, manifest_content)
            if manifest_action is not None:
                actions.append(manifest_action)
            new_cmake_text = _append_include_after_target(parsed["text"], target, manifest_rel)
            _add_action(actions, target["file"], root, new_cmake_text)
            if existing is None:
                _add_action(actions, root / "cmake-source.json", root, _config_json(config))
    except ParseUnsupported as exc:
        plan["state"] = "ambiguous"
        plan["status"] = "needs_manual"
        plan["message"] = str(exc)
        plan["actions"] = []
        return _finalize_plan(root, plan)
    plan["actions"] = actions
    plan["status"] = "ready"
    plan["message"] = "existing CMake adaptation plan is ready"
    return _finalize_plan(root, plan)


def make_plan(root: Path | str, options: Options | None = None) -> dict[str, Any]:
    root = Path(root).resolve()
    if not root.is_dir():
        raise BootstrapError(f"project directory does not exist: {root}")
    options = options or Options()
    if options.hardware_description and options.layout != "flat-cubemx":
        plan = _base_plan(root, options)
        plan["state"] = "ambiguous"
        plan["status"] = "needs_input"
        plan["missingInputs"] = ["layout"]
        plan["message"] = "hardware-description is supported only with --layout flat-cubemx"
        return _finalize_plan(root, plan)
    if options.layout == "flat-cubemx":
        return _plan_flat_cubemx(root, options)
    if options.layout:
        plan = _base_plan(root, options)
        plan["state"] = "ambiguous"
        plan["status"] = "needs_input"
        plan["missingInputs"] = ["layout"]
        plan["message"] = f"unsupported layout: {options.layout}"
        return _finalize_plan(root, plan)
    project_files, unrelated_files, presets = _find_cmake_files(root)
    markers = _find_non_cmake_markers(root)
    plan = _base_plan(root, options)
    plan["presets"] = [_rel(root, p) for p in presets]
    plan["cmakeFiles"] = [_rel(root, p) for p in project_files]
    parsed_files = [_parse_cmake_file(p, root) for p in project_files]
    all_targets = _all_targets(parsed_files)
    plan["cmakeTargets"] = [{"name": t["name"], "kind": t["kind"], "file": _rel(root, t["file"])} for t in all_targets]
    cubemx = (root / "obj" / "cmake" / "stm32cubemx" / "CMakeLists.txt").is_file()
    if project_files and markers:
        plan["state"] = "ambiguous"
        plan["status"] = "needs_manual"
        plan["message"] = "CMake and non-CMake build markers coexist; cannot choose primary build"
        return _finalize_plan(root, plan)
    if not project_files:
        if markers:
            plan["state"] = "unsupported"
            plan["status"] = "out_of_scope"
            plan["message"] = "non-CMake build system is out of scope for the first version"
            return _finalize_plan(root, plan)
        if unrelated_files or presets:
            plan["state"] = "ambiguous"
            plan["status"] = "needs_manual"
            plan["message"] = "CMake files exist but no project firmware target was identified"
            return _finalize_plan(root, plan)
        return _plan_s1(root, options)
    if markers and project_files:
        plan["state"] = "ambiguous"
        plan["status"] = "needs_manual"
        plan["message"] = "CMake and non-CMake build markers coexist; cannot choose primary build"
        return _finalize_plan(root, plan)
    if cubemx:
        return _plan_cubemx(root, options, parsed_files, plan)
    if not all_targets:
        plan["state"] = "ambiguous"
        plan["status"] = "needs_manual"
        plan["message"] = "CMake files exist but no target could be identified"
        return _finalize_plan(root, plan)
    return _plan_existing(root, options, parsed_files, plan)


def detect_project(root: Path | str, options: Options | None = None) -> dict[str, Any]:
    return make_plan(root, options or Options())


def _verify_inputs(root: Path, plan: dict[str, Any]) -> None:
    action_after = {
        action["path"]: action["afterHash"] for action in plan.get("actions", [])
    }
    for entry in plan.get("inputs", {}).get("files", []):
        path = root / entry["path"]
        current = _sha_file(path) if path.is_file() else None
        if current == action_after.get(entry["path"]):
            continue
        if current != entry["hash"]:
            raise StalePlanError(f"input changed: {entry['path']}")
    for entry in plan.get("inputs", {}).get("templates", []):
        path = TEMPLATE_ROOT / entry["path"]
        if not path.is_file() or _sha_file(path) != entry["hash"]:
            raise StalePlanError(f"template changed: {entry['path']}")


def _is_protected(rel: str, protected: list[str]) -> bool:
    for item in protected:
        prefix = item.rstrip("/")
        if rel == prefix or rel.startswith(prefix + "/"):
            return True
    return False


def apply_plan(root: Path | str, plan: dict[str, Any]) -> dict[str, Any]:
    root = Path(root).resolve()
    if plan.get("status") != "ready":
        raise BlockedError(f"plan status is not ready: {plan.get('status')}")
    if _make_plan_id(plan) != plan.get("planId"):
        raise StalePlanError("planId does not match plan contents")
    _verify_inputs(root, plan)
    allowed = set(plan.get("allowedWrites", []))
    protected = list(plan.get("protectedPaths", []))
    actions = list(plan.get("actions", []))
    for action in actions:
        rel = action["path"]
        if rel not in allowed or _is_protected(rel, protected):
            raise StalePlanError(f"path is not allowed: {rel}")
        content = action.get("content", "")
        if _sha_bytes(content.encode("utf-8")) != action["afterHash"]:
            raise StalePlanError(f"action content hash mismatch: {rel}")
        path = root / rel
        if not _is_within(root, path):
            raise StalePlanError(f"path escapes project: {rel}")
        current_hash = _sha_file(path) if path.is_file() else None
        if current_hash == action["afterHash"]:
            continue
        if action["beforeHash"] is None:
            if path.exists():
                raise StalePlanError(f"target already exists: {rel}")
        elif current_hash != action["beforeHash"]:
            raise StalePlanError(f"beforeHash mismatch: {rel}")
    backups: dict[Path, bytes | None] = {}
    changed: list[Path] = []
    try:
        for action in actions:
            path = root / action["path"]
            current_hash = _sha_file(path) if path.is_file() else None
            if current_hash == action["afterHash"]:
                continue
            if path not in backups:
                backups[path] = path.read_bytes() if path.exists() else None
            content = action.get("content", "")
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp = path.with_name(path.name + ".cmake-bootstrap.tmp")
            tmp.write_text(content, encoding="utf-8", newline="\n")
            os.replace(tmp, path)
            changed.append(path)
    except OSError as exc:
        for path in reversed(changed):
            old = backups.get(path)
            try:
                if old is None:
                    path.unlink(missing_ok=True)
                else:
                    path.write_bytes(old)
            except OSError:
                pass
        for path, old in backups.items():
            if old is None and path.exists() and path not in changed:
                try:
                    path.unlink()
                except OSError:
                    pass
        raise WriteError(f"write failed and changes were rolled back: {exc}") from exc
    return {"status": "applied", "changed": [_rel(root, p) for p in changed], "actions": len(actions)}


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Bootstrap or adapt CMake build files.")
    sub = parser.add_subparsers(dest="command", required=True)
    for name in ("detect", "plan", "apply"):
        p = sub.add_parser(name)
        p.add_argument("--root", required=True)
        p.add_argument("--json", action="store_true")
        if name == "plan":
            p.add_argument("--target")
            p.add_argument("--source-root", action="append", default=[], dest="source_roots")
            p.add_argument("--include-dir", action="append", default=[], dest="include_dirs")
            p.add_argument("--exclude", action="append", default=[], dest="excludes")
            p.add_argument("--mcu")
            p.add_argument("--cpu")
            p.add_argument("--fpu")
            p.add_argument("--float-abi", dest="float_abi")
            p.add_argument("--toolchain-file", dest="toolchain_file")
            p.add_argument("--startup")
            p.add_argument("--linker-script", dest="linker_script")
            p.add_argument("--libc")
            p.add_argument("--layout")
            p.add_argument("--define", action="append", default=[], dest="defines")
            p.add_argument("--confirm-modules", action="store_true", dest="modules_confirmed")
            p.add_argument("--hardware-description", dest="hardware_description")
            p.add_argument("--ignore-cmake", action="append", default=[], dest="ignore_cmake")
        if name == "apply":
            p.add_argument("--plan", required=True)
    return parser


def _options_from_args(args: argparse.Namespace) -> Options:
    return Options(
        target=getattr(args, "target", None),
        source_roots=list(getattr(args, "source_roots", []) or []),
        include_dirs=list(getattr(args, "include_dirs", []) or []),
        excludes=list(getattr(args, "excludes", []) or []),
        mcu=getattr(args, "mcu", None),
        cpu=getattr(args, "cpu", None),
        fpu=getattr(args, "fpu", None),
        float_abi=getattr(args, "float_abi", None),
        toolchain_file=getattr(args, "toolchain_file", None),
        startup=getattr(args, "startup", None),
        linker_script=getattr(args, "linker_script", None),
        libc=getattr(args, "libc", None),
        layout=getattr(args, "layout", None),
        defines=list(getattr(args, "defines", []) or []),
        modules_confirmed=bool(getattr(args, "modules_confirmed", False)),
        hardware_description=getattr(args, "hardware_description", None),
        ignore_cmake=list(getattr(args, "ignore_cmake", []) or []),
    )


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    root = Path(args.root).resolve()
    try:
        if args.command == "apply":
            try:
                plan = json.loads(Path(args.plan).read_text(encoding="utf-8-sig"))
            except (OSError, json.JSONDecodeError) as exc:
                raise StalePlanError(f"cannot read plan: {exc}") from exc
            result = apply_plan(root, plan)
            if args.json:
                print(json.dumps(result, ensure_ascii=False, indent=2))
            else:
                print(f"applied {result['actions']} actions, changed {len(result['changed'])} files")
            return 0
        options = _options_from_args(args)
        plan = detect_project(root, options) if args.command == "detect" else make_plan(root, options)
        if args.json:
            print(json.dumps(plan, ensure_ascii=False, indent=2))
        else:
            print(f"{plan['state']} / {plan['status']}: {plan['message']}")
        if args.command == "plan" and plan["status"] != "ready":
            return 3
        return 0
    except BootstrapError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return exc.exit_code
    except ParseUnsupported as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 3


if __name__ == "__main__":
    raise SystemExit(main())
