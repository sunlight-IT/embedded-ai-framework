#!/usr/bin/env python3
"""Resolve the embedded toolchain profile for a target firmware project.

No project, chip, tool path or toolchain name is baked into this module.
All such values live in a JSON profile outside the skill's logic.

Configuration precedence (later layers override earlier ones):
    config/defaults.json  <  <root>/.embedded-tool.json  <  --profile  <  --config

Usage:
    python toolchain_route.py --root <project> --check
    python toolchain_route.py --root <project> --check --config-only
    python toolchain_route.py --root <project> --profile stm32h743-example --check
    python toolchain_route.py --root <project> --json
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import re
import shutil
import subprocess
import sys
from pathlib import Path

SKILL_DIR = Path(__file__).resolve().parent.parent
DEFAULTS_PATH = SKILL_DIR / "config" / "defaults.json"
PROFILES_DIR = SKILL_DIR / "config" / "profiles"
ASSET_TOOL_DIR = SKILL_DIR / "assets" / "tool"
LOCAL_CONFIG_NAME = ".embedded-tool/toolchain.json"
TOKEN_PATTERN = re.compile(r"\{([^{}]+)\}")


class ConfigError(RuntimeError):
    """Configuration is missing, malformed or internally inconsistent."""


class _MissingToken(Exception):
    """A placeholder had no value in this invocation."""


def configure_stdout():
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, ValueError):
        pass


def load_json(path):
    if not path.is_file():
        raise ConfigError("Config file not found: %s" % path)
    try:
        with path.open("r", encoding="utf-8-sig") as handle:
            return json.load(handle)
    except json.JSONDecodeError as error:
        raise ConfigError("Invalid JSON in %s: %s" % (path, error)) from error


def deep_merge(base, override):
    result = dict(base)
    for key, value in override.items():
        if isinstance(value, dict) and isinstance(result.get(key), dict):
            result[key] = deep_merge(result[key], value)
        else:
            result[key] = value
    return result


def resolve_config(cli_root, config_path=None, profile=None):
    """Merge capability defaults with the generated project layer.

    Precedence (later wins): defaults -> <root>/.embedded-tool/toolchain.json
    -> --profile -> --config. When no project layer exists, a synthetic layer
    disables every capability so a bare --check reports zero errors and one
    clear warning instead of a wall of missing-script errors.
    """
    layers = []
    cfg = load_json(DEFAULTS_PATH)
    layers.append({"kind": "defaults", "path": str(DEFAULTS_PATH)})

    local = cli_root / LOCAL_CONFIG_NAME
    if local.is_file():
        cfg = deep_merge(cfg, load_json(local))
        layers.append({"kind": "project", "path": str(local)})
    else:
        disabled = {name: {"enabled": False} for name in (cfg.get("capabilities") or {})}
        cfg = deep_merge(cfg, {"capabilities": disabled})
        layers.append({"kind": "unbound", "path": "(no %s; run init_project.py)" % LOCAL_CONFIG_NAME})

    if profile:
        candidate = Path(profile)
        if not candidate.is_absolute() and not candidate.is_file():
            name = profile if profile.endswith(".json") else profile + ".json"
            candidate = PROFILES_DIR / name
        cfg = deep_merge(cfg, load_json(candidate))
        layers.append({"kind": "profile", "path": str(candidate)})

    if config_path:
        override = Path(config_path)
        if not override.is_absolute():
            override = (Path.cwd() / override).resolve()
        cfg = deep_merge(cfg, load_json(override))
        layers.append({"kind": "config", "path": str(override)})

    if not cfg.get("toolRoot"):
        cfg["toolRoot"] = ASSET_TOOL_DIR.as_posix()
    return cfg, layers


def effective_root(cli_root, cfg):
    root = cli_root.resolve()
    relative = cfg.get("projectRoot") or "."
    if relative not in (".", "", None):
        root = (root / relative).resolve()
    return root


def validate_config(cfg):
    errors, warnings = [], []
    if cfg.get("schemaVersion") != 1:
        errors.append("schemaVersion must be 1")
    modes = cfg.get("modes") or {}
    allowed = modes.get("allowed") or []
    if modes.get("default") not in allowed:
        errors.append("modes.default is not in modes.allowed")
    caps = cfg.get("capabilities")
    if not isinstance(caps, dict):
        errors.append("capabilities must be an object")
        return errors, warnings
    active = []
    for name, cap in caps.items():
        if not isinstance(cap, dict):
            errors.append("capability %s must be an object" % name)
            continue
        if "requiresBuildDefinitions" in cap and not isinstance(cap["requiresBuildDefinitions"], bool):
            errors.append("capability %s requiresBuildDefinitions must be a boolean" % name)
        required_artifacts = cap.get("requiredArtifacts")
        if required_artifacts is not None and (
                not isinstance(required_artifacts, list)
                or any(item not in ("elf", "map", "hex") for item in required_artifacts)):
            errors.append("capability %s requiredArtifacts must be a list drawn from elf, map, hex" % name)
        if cap.get("enabled"):
            active.append(name)
            if not cap.get("script"):
                errors.append("capability %s is enabled but has no script" % name)
            if not isinstance(cap.get("args", []), list):
                errors.append("capability %s has non-list args" % name)
    if not active:
        warnings.append("No capability is enabled; run init_project.py --root <project> --profile <name> to bind this project")
    return errors, warnings


def set_value(table, key, value):
    parts = key.split(".")
    current = table
    for part in parts[:-1]:
        if not isinstance(current.get(part), dict):
            current[part] = {}
        current = current[part]
    current[parts[-1]] = value


def parse_overrides(items):
    overrides = {}
    for item in items or []:
        if "=" not in item:
            raise ConfigError("--set expects KEY=VALUE, got %r" % item)
        key, value = item.split("=", 1)
        overrides[key.strip()] = value
    return overrides


def _lookup(values, token):
    current = values
    for part in token.split("."):
        if not isinstance(current, dict):
            return None
        current = current.get(part)
        if current is None:
            return None
    return current


def substitute(text, values):
    def replace(match):
        resolved = _lookup(values, match.group(1))
        if resolved is None:
            raise _MissingToken(match.group(1))
        return str(resolved)

    try:
        return TOKEN_PATTERN.sub(replace, str(text))
    except _MissingToken:
        return None


def build_values(cfg, root, overrides=None, cap=None):
    modes = cfg.get("modes") or {}
    probe = cfg.get("probe") or {}
    values = {
        "projectRoot": str(root),
        "python": cfg.get("python") or sys.executable,
        "mode": modes.get("default"),
        "backend": probe.get("backend"),
        "adapter": probe.get("adapter"),
        "config": dict(cfg.get("configs") or {}),
        "artifacts": dict(cfg.get("artifacts") or {}),
        "port": None,
        "channel": None,
        "log": None,
    }
    if cap:
        values.update(cap.get("defaults") or {})
    for key, value in (overrides or {}).items():
        set_value(values, key, value)

    mode = values.get("mode")
    allowed = modes.get("allowed") or []
    if mode is not None and mode not in allowed:
        match = next((a for a in allowed if str(a).lower() == str(mode).lower()), None)
        if match:
            values["mode"] = match

    for key, value in list(values["artifacts"].items()):
        if isinstance(value, str):
            values["artifacts"][key] = substitute(value, values) or value
    return values


def expand_args(args, values):
    out = []
    for item in args or []:
        if isinstance(item, str):
            resolved = substitute(item, values)
            if resolved is not None:
                out.append(resolved)
        elif isinstance(item, (list, tuple)) and 0 < len(item) <= 2:
            parts = [substitute(str(part), values) for part in item]
            if all(part is not None for part in parts):
                out.extend(parts)
        else:
            raise ConfigError("args item must be a string or [flag, value]: %r" % (item,))
    return out


def command_for(cap, values):
    script = cap["script"]
    head = [values["python"], script] if script.endswith(".py") else [script]
    return head + expand_args(cap.get("args", []), values)


def cwd_for(root, cap, tool_root=None):
    """Resolve a capability working directory.

    cwd starting with @toolRoot is anchored to the bundled assets/tool/, so
    relative script paths such as build/build.py resolve against the skill's
    own tools rather than the target project.
    """
    cwd = cap.get("cwd") or "."
    if cwd.startswith("@toolRoot"):
        suffix = cwd[len("@toolRoot"):].lstrip("/")
        base = Path(tool_root) if tool_root else ASSET_TOOL_DIR
        return (base / suffix).resolve() if suffix else base.resolve()
    return (root / cwd).resolve()


def _config_path(base, value):
    """Resolve a project/config path; return None for missing or non-string values."""
    if not isinstance(value, str) or not value.strip():
        return None
    path = Path(value)
    if not path.is_absolute():
        path = base / path
    return path.resolve()


def _preset_index(data, key, issues):
    entries = data.get(key, [])
    if entries is None:
        entries = []
    if not isinstance(entries, list):
        issues.append("build: CMakePresets.json field %r must be a list" % key)
        return {}
    result = {}
    for index, entry in enumerate(entries):
        if not isinstance(entry, dict) or not isinstance(entry.get("name"), str) \
                or not entry["name"].strip():
            issues.append("build: CMakePresets.json %s[%d] has no string name" % (key, index))
            continue
        result[entry["name"]] = entry
    return result


def _effective_configure_preset(name, by_name, stack=None):
    """Merge inherited configure-preset fields; raise ValueError on malformed links."""
    stack = [] if stack is None else stack
    if name in stack:
        raise ValueError("configure preset inheritance cycle: %s" % " -> ".join(stack + [name]))
    preset = by_name.get(name)
    if preset is None:
        raise ValueError("configure preset %r is not defined" % name)
    inherits = preset.get("inherits")
    if inherits is None:
        parents = []
    elif isinstance(inherits, str):
        parents = [inherits]
    elif isinstance(inherits, list):
        parents = inherits
    else:
        raise ValueError("configure preset %r has invalid inherits" % name)
    merged = {}
    for parent in parents:
        if not isinstance(parent, str) or parent not in by_name:
            raise ValueError("configure preset %r inherits missing preset %r" % (name, parent))
        merged = deep_merge(merged, _effective_configure_preset(parent, by_name, stack + [name]))
    return deep_merge(merged, preset)


def _expand_preset_path(value, project_root, preset_name):
    """Return (path, unresolved) for a CMake preset path value.

    Only macro values that can be resolved without running CMake are expanded.
    Environment-dependent or unknown macros are reported as unresolved rather
    than guessed, so callers can surface an explicit warning instead of a
    false error or false success.
    """
    if not isinstance(value, str) or not value.strip():
        return None, False
    variables = {
        "sourceDir": project_root.as_posix(),
        "sourceParentDir": project_root.parent.as_posix(),
        "sourceDirName": project_root.name,
        "presetName": preset_name,
        "fileDir": project_root.as_posix(),
    }
    text = value
    for key, replacement in variables.items():
        text = text.replace("${%s}" % key, replacement)
    if re.search(r"\$\{[^{}]+\}|\$(?:penv|env)\{[^{}]+\}", text):
        return None, True
    path = Path(text)
    if not path.is_absolute():
        path = project_root / path
    return path.resolve(), False


def _inspect_build_definitions(cfg, root):
    """Check build prerequisites without treating absent build outputs as errors.

    A binaryDir normally does not exist before the first configure, so its
    absence is only a warning. Missing source-side definitions and missing
    concrete files referenced by a preset are blocking.
    """
    issues, warnings = [], []
    build_cfg_path = _config_path(root, (cfg.get("configs") or {}).get("build"))
    if build_cfg_path is None:
        return ["build: configs.build path is missing from rendered toolchain.json"], warnings
    if not build_cfg_path.is_file():
        return ["build: rendered build config not found: %s" % build_cfg_path], warnings
    try:
        build_cfg = json.loads(build_cfg_path.read_text(encoding="utf-8-sig"))
    except (OSError, UnicodeError, json.JSONDecodeError) as error:
        return ["build: rendered build config is invalid: %s (%s)" % (build_cfg_path, error)], warnings
    if not isinstance(build_cfg, dict):
        return ["build: rendered build config must be a JSON object: %s" % build_cfg_path], warnings

    paths = build_cfg.get("paths") if isinstance(build_cfg.get("paths"), dict) else {}
    project_root = _config_path(build_cfg_path.parent, paths.get("project_root")) or root
    if not project_root.is_dir():
        issues.append("build: project_root is not a directory: %s" % project_root)

    cmake_lists = _config_path(project_root, paths.get("cmake_lists"))
    if cmake_lists is None:
        issues.append("build: paths.cmake_lists is missing in rendered build config: %s" % build_cfg_path)
    elif not cmake_lists.is_file():
        issues.append("build: CMakeLists.txt not found: %s" % cmake_lists)

    presets_path = project_root / "CMakePresets.json"
    presets = None
    if not presets_path.is_file():
        issues.append("build: CMakePresets.json not found: %s" % presets_path)
    else:
        try:
            presets = json.loads(presets_path.read_text(encoding="utf-8-sig"))
        except (OSError, UnicodeError, json.JSONDecodeError) as error:
            issues.append("build: CMakePresets.json is invalid: %s (%s)" % (presets_path, error))
        else:
            if not isinstance(presets, dict):
                issues.append("build: CMakePresets.json must contain a JSON object: %s" % presets_path)
                presets = None

    modes = cfg.get("modes") or {}
    allowed = modes.get("allowed")
    if not isinstance(allowed, list) or not allowed:
        default_mode = modes.get("default")
        allowed = [default_mode] if isinstance(default_mode, str) and default_mode else []
    mappings = (build_cfg.get("cmake") or {}).get("presets")
    if not isinstance(mappings, dict):
        issues.append("build: cmake.presets mapping is missing in rendered build config: %s" % build_cfg_path)
        mappings = {}
    build_dir_root = _config_path(project_root, paths.get("build_dir"))

    if presets is not None:
        configure_by_name = _preset_index(presets, "configurePresets", issues)
        build_by_name = _preset_index(presets, "buildPresets", issues)
        for mode in allowed:
            preset_name = mappings.get(mode)
            if not isinstance(preset_name, str) or not preset_name.strip():
                issues.append("build: no CMake preset mapping for mode %s" % mode)
                continue
            configure_preset = configure_by_name.get(preset_name)
            if configure_preset is None:
                issues.append("build: configure preset %r missing in CMakePresets.json for mode %s" % (
                    preset_name, mode))
            else:
                if configure_preset.get("hidden") is True:
                    issues.append("build: configure preset %r is hidden and cannot be selected for mode %s" % (
                        preset_name, mode))
                try:
                    effective = _effective_configure_preset(preset_name, configure_by_name)
                except ValueError as error:
                    issues.append("build: configure preset %r is invalid: %s" % (preset_name, error))
                else:
                    toolchain = effective.get("toolchainFile")
                    cache_vars = effective.get("cacheVariables")
                    if toolchain is None and isinstance(cache_vars, dict):
                        toolchain = cache_vars.get("CMAKE_TOOLCHAIN_FILE")
                    if isinstance(toolchain, str) and toolchain.strip():
                        toolchain_path, unresolved = _expand_preset_path(
                            toolchain, project_root, preset_name)
                        if unresolved:
                            warnings.append(
                                "build: cannot statically verify toolchain file for preset %r: %s" % (
                                    preset_name, toolchain))
                        elif not toolchain_path.is_file():
                            issues.append("build: toolchain file not found for preset %r: %s" % (
                                preset_name, toolchain_path))
                    elif toolchain is not None and not isinstance(toolchain, str):
                        issues.append("build: toolchain file for preset %r is not a string" % preset_name)
                    else:
                        warnings.append(
                            "build: configure preset %r declares no toolchainFile/CMAKE_TOOLCHAIN_FILE; "
                            "toolchain is not verified statically" % preset_name)

                    binary_dir = effective.get("binaryDir")
                    if binary_dir is not None and not isinstance(binary_dir, str):
                        issues.append("build: binaryDir for preset %r is not a string" % preset_name)
                    elif isinstance(binary_dir, str) and binary_dir.strip():
                        binary_path, unresolved = _expand_preset_path(binary_dir, project_root, preset_name)
                        if unresolved:
                            warnings.append(
                                "build: cannot statically verify binaryDir for preset %r: %s" % (
                                    preset_name, binary_dir))
                        else:
                            if binary_path.exists() and not binary_path.is_dir():
                                issues.append("build: binaryDir for preset %r exists but is not a directory: %s" % (
                                    preset_name, binary_path))
                            elif not binary_path.exists():
                                warnings.append(
                                    "build: binaryDir for preset %r does not exist yet (configure creates it): %s" % (
                                        preset_name, binary_path))
                            expected = (build_dir_root / mode).resolve() if build_dir_root else None
                            if expected is not None and binary_path != expected:
                                warnings.append(
                                    "build: binaryDir for preset %r is %s, while build_dir/%s is %s" % (
                                        preset_name, binary_path, mode, expected))
                    else:
                        warnings.append(
                            "build: configure preset %r declares no binaryDir; build output location "
                            "is not verified" % preset_name)

            build_preset = build_by_name.get(preset_name)
            if build_preset is None:
                issues.append("build: build preset %r missing in CMakePresets.json for mode %s" % (
                    preset_name, mode))
            elif build_preset.get("hidden") is True:
                issues.append("build: build preset %r is hidden and cannot be selected for mode %s" % (
                    preset_name, mode))

    return issues, warnings


def assess_build_readiness(cfg, root, names=None):
    """Return build-readiness blockers for enabled build-dependent capabilities."""
    caps = cfg.get("capabilities") or {}
    relevant = [
        name for name, cap in caps.items()
        if isinstance(cap, dict) and cap.get("enabled")
        and cap.get("requiresBuildDefinitions")
        and (names is None or name in names)
    ]
    if not relevant:
        return {"applicable": False, "capabilities": [], "blocking": [], "warnings": []}
    blocking, warnings = _inspect_build_definitions(cfg, root)
    return {
        "applicable": True,
        "capabilities": relevant,
        "blocking": blocking,
        "warnings": warnings,
    }


def probe_dependency(item, root, python_exe=None):
    name = item.get("name", "")
    kind = item.get("kind", "executable")
    ok, detail = False, ""
    if kind == "executable":
        found = shutil.which(name)
        ok = found is not None
        detail = found or "not found in PATH"
    elif kind == "python-module":
        try:
            if python_exe and Path(python_exe).resolve() != Path(sys.executable).resolve():
                code = "import importlib.util,sys; sys.exit(0 if importlib.util.find_spec(%r) is not None else 1)" % name
                result = subprocess.run(
                    [str(python_exe), "-c", code],
                    capture_output=True, text=True, timeout=15,
                )
                ok = result.returncode == 0
                detail = ("importable in %s" if ok else "not importable in %s") % python_exe
            else:
                ok = importlib.util.find_spec(name) is not None
                detail = "importable" if ok else "not importable in this interpreter"
        except Exception as error:
            detail = "lookup failed: %s" % error
    elif kind == "path":
        target = root / name
        ok = target.exists()
        detail = str(target)
    elif kind == "command":
        try:
            result = subprocess.run(
                item.get("probe") or name, shell=True,
                capture_output=True, text=True, timeout=15,
            )
            ok = result.returncode == 0
            detail = "exit %d" % result.returncode
        except Exception as error:
            detail = "probe failed: %s" % error
    else:
        detail = "unknown kind %s" % kind
    return {
        "name": name, "kind": kind, "ok": ok,
        "detail": detail, "hint": item.get("hint", ""),
    }


def collect_report(cfg, layers, root, overrides=None, config_only=False):
    errors, warnings = validate_config(cfg)
    caps = cfg.get("capabilities") or {}
    capabilities = []
    for name, cap in caps.items():
        if not isinstance(cap, dict):
            continue
        if not cap.get("enabled"):
            capabilities.append({"name": name, "state": "disabled"})
            continue
        values = build_values(cfg, root, overrides, cap)
        try:
            command = command_for(cap, values)
        except ConfigError as error:
            errors.append("%s: %s" % (name, error))
            command = []
        workdir = cwd_for(root, cap, cfg.get("toolRoot"))
        script_path = workdir / cap["script"]
        state = "ok" if script_path.is_file() else "missing-script"
        if state == "missing-script":
            errors.append("%s: script not found: %s" % (name, script_path))
        capabilities.append({
            "name": name,
            "state": state,
            "command": command,
            "cwd": str(workdir),
            "longRunning": bool(cap.get("longRunning")),
            "optional": bool(cap.get("optional")),
            "successMarkers": cap.get("successMarkers") or [],
            "knownIssues": cap.get("knownIssues") or [],
        })

    dependencies = []
    deps = cfg.get("dependencies") or {}
    enabled_names = {name for name, item in caps.items() if isinstance(item, dict) and item.get("enabled")}
    python_exe = (overrides or {}).get("python") or cfg.get("python") or sys.executable
    for level in ("required", "optional"):
        for item in deps.get(level) or []:
            result = probe_dependency(item, root, python_exe)
            applies = item.get("appliesTo") or []
            relevant = not applies or any(name in enabled_names for name in applies)
            result["level"] = level
            result["appliesTo"] = applies
            result["relevant"] = relevant
            dependencies.append(result)
            if not relevant or result["ok"]:
                continue
            if level == "required":
                errors.append("required dependency missing for %s: %s (%s)" % (
                    ",".join(applies) or "all capabilities", result["name"], result["detail"]))
            else:
                warnings.append("optional dependency absent: %s -> %s" % (result["name"], result["hint"]))

    artifacts = []
    values = build_values(cfg, root, overrides)
    stamps = {}
    for key in ("elf", "map", "hex"):
        rel = values["artifacts"].get(key)
        if not rel:
            continue
        path = (root / rel).resolve()
        exists = path.is_file()
        mtime = path.stat().st_mtime if exists else None
        if exists:
            stamps[key] = mtime
        artifacts.append({"name": key, "path": str(path), "exists": exists})
        if not exists:
            warnings.append("artifact %s not present yet: %s (build first)" % (key, path))
    if "elf" in stamps and "map" in stamps and abs(stamps["elf"] - stamps["map"]) > 120:
        warnings.append("ELF and MAP timestamps differ by more than 120s; they may come from different builds")

    readiness = assess_build_readiness(cfg, root)
    warnings.extend(readiness["warnings"])
    blocking = readiness["blocking"]
    if not config_only:
        errors.extend(blocking)
    configured = any(
        isinstance(cap, dict) and bool(cap.get("enabled")) for cap in caps.values())
    return {
        "root": str(root),
        "toolRoot": cfg.get("toolRoot"),
        "layers": layers,
        "capabilities": capabilities,
        "dependencies": dependencies,
        "artifacts": artifacts,
        "configured": configured,
        "configOnly": bool(config_only),
        "buildReady": (not blocking) if readiness["applicable"] else None,
        "buildCapabilities": readiness["capabilities"],
        "blocking": blocking,
        "errors": errors,
        "warnings": warnings,
    }


def format_command(command):
    shown = list(command)
    if shown and Path(shown[0]).resolve() == Path(sys.executable).resolve():
        shown[0] = "python"
    return " ".join(shown)


def print_report(report, verbose=False):
    print("[route] root    : %s" % report["root"])
    print("[route] toolRoot: %s" % report.get("toolRoot"))
    for layer in report["layers"]:
        print("[route] config %-8s %s" % (layer["kind"], layer["path"]))
    print("")
    for cap in report["capabilities"]:
        if cap["state"] == "disabled":
            print("[cap ] %-12s disabled" % cap["name"])
            continue
        tag = "LONG" if cap["longRunning"] else "once"
        print("[cap ] %-12s %-16s %s" % (cap["name"], cap["state"] + "/" + tag, format_command(cap["command"])))
        if verbose:
            for issue in cap["knownIssues"]:
                print("       note: %s" % issue)
    print("")
    for dep in report["dependencies"]:
        mark = "OK  " if dep["ok"] else "MISS"
        print("[dep ] %-5s %-22s %s" % (mark, dep["name"], dep["detail"]))
        if not dep["ok"] and dep["hint"]:
            print("       hint: %s" % dep["hint"])
    print("")
    for artifact in report["artifacts"]:
        print("[art ] %-5s %s" % ("OK" if artifact["exists"] else "MISS", artifact["path"]))
    print("")
    for warning in report["warnings"]:
        print("[warn] %s" % warning)
    if report.get("configOnly"):
        for blocker in report.get("blocking") or []:
            print("[block] %s" % blocker)
    for error in report["errors"]:
        print("[err ] %s" % error)
    if report.get("buildReady") is not None:
        if report["buildReady"]:
            print("[build] ready: yes")
        else:
            print("[build] ready: no (%d blocking prerequisite(s))" % len(report.get("blocking") or []))
    print("[route] %d error(s), %d warning(s)" % (len(report["errors"]), len(report["warnings"])))


def main():
    configure_stdout()
    parser = argparse.ArgumentParser(add_help=True)
    parser.add_argument("--root", default=str(Path.cwd()), help="Target firmware project root")
    parser.add_argument("--config", default=None, help="Highest-priority config override")
    parser.add_argument("--profile", default=None, help="Name in config/profiles/ or a path to a JSON profile")
    parser.add_argument("--check", action="store_true", help="Print resolved commands and known caveats")
    parser.add_argument(
        "--config-only", action="store_true", dest="config_only",
        help="Validate capability configuration, command expansion, dependencies and artifact hints "
             "without enforcing build-definition readiness",
    )
    parser.add_argument("--json", action="store_true", help="Emit machine-readable report")
    parser.add_argument("--set", action="append", default=[], dest="overrides", metavar="KEY=VALUE")
    args = parser.parse_args()

    try:
        overrides = parse_overrides(args.overrides)
        cli_root = Path(args.root)
        cfg, layers = resolve_config(cli_root, args.config, args.profile)
        root = effective_root(cli_root, cfg)
        report = collect_report(cfg, layers, root, overrides, config_only=args.config_only)
    except ConfigError as error:
        print("[route] FAILED: %s" % error)
        return 1

    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        print_report(report, verbose=args.check)
    return 1 if report["errors"] else 0


if __name__ == "__main__":
    sys.exit(main())
