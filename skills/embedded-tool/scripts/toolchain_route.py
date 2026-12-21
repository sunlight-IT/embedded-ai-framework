#!/usr/bin/env python3
"""Resolve the embedded toolchain profile for a target firmware project.

No project, chip, tool path or toolchain name is baked into this module.
All such values live in a JSON profile outside the skill's logic.

Configuration precedence (later layers override earlier ones):
    config/defaults.json  <  <root>/.embedded-tool.json  <  --profile  <  --config

Usage:
    python toolchain_route.py --root <project> --check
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


def collect_report(cfg, layers, root, overrides=None):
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

    return {
        "root": str(root),
        "toolRoot": cfg.get("toolRoot"),
        "layers": layers,
        "capabilities": capabilities,
        "dependencies": dependencies,
        "artifacts": artifacts,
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
    for error in report["errors"]:
        print("[err ] %s" % error)
    print("[route] %d error(s), %d warning(s)" % (len(report["errors"]), len(report["warnings"])))


def main():
    configure_stdout()
    parser = argparse.ArgumentParser(add_help=True)
    parser.add_argument("--root", default=str(Path.cwd()), help="Target firmware project root")
    parser.add_argument("--config", default=None, help="Highest-priority config override")
    parser.add_argument("--profile", default=None, help="Name in config/profiles/ or a path to a JSON profile")
    parser.add_argument("--check", action="store_true", help="Print resolved commands and known caveats")
    parser.add_argument("--json", action="store_true", help="Emit machine-readable report")
    parser.add_argument("--set", action="append", default=[], dest="overrides", metavar="KEY=VALUE")
    args = parser.parse_args()

    try:
        overrides = parse_overrides(args.overrides)
        cli_root = Path(args.root)
        cfg, layers = resolve_config(cli_root, args.config, args.profile)
        root = effective_root(cli_root, cfg)
        report = collect_report(cfg, layers, root, overrides)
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
