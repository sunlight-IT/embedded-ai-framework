#!/usr/bin/env python3
"""Render the bundled tool/ configuration for one target firmware project.

The skill owns a portable copy of the host tools in assets/tool/. Each target
project owns a single adaptation manifest (.embedded-tool/project.json). This
script expands config/templates/*.json.tpl into absolute-path JSON files inside
the target project, so tools that resolve paths against their own __file__ or
against a config directory still reach the target project.

Usage:
    python init_project.py --root <project> --profile stm32h743-example
    python init_project.py --root <project> --check
    python init_project.py --root <project> --force
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

SKILL_DIR = Path(__file__).resolve().parent.parent
ASSET_TOOL_DIR = SKILL_DIR / "assets" / "tool"
TEMPLATE_DIR = SKILL_DIR / "config" / "templates"
PROFILE_DIR = SKILL_DIR / "config" / "profiles"
DEFAULT_PROJECT_FILE = ".embedded-tool/project.json"

TEMPLATE_OUTPUTS = {
    "build.json.tpl": "build.json",
    "flash.json.tpl": "flash.json",
    "rtt.json.tpl": "rtt.json",
    "memory.json.tpl": "memory.json",
    "verify.json.tpl": "verify.json",
    "clangd.json.tpl": "clangd.json",
    "codegraph.json.tpl": "codegraph.json",
}


class RenderError(RuntimeError):
    """The adaptation manifest is missing, malformed or incomplete."""


def configure_stdout():
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, ValueError):
        pass


def load_json(path):
    if not path.is_file():
        raise RenderError("File not found: %s" % path)
    try:
        with path.open("r", encoding="utf-8-sig") as handle:
            return json.load(handle)
    except json.JSONDecodeError as error:
        raise RenderError("Invalid JSON in %s: %s" % (path, error)) from error


def as_posix(path):
    return path.resolve().as_posix()


def include_path(spec, root, render_dir, project_file):
    path_part = spec.split("#", 1)[0]
    prefixes = {
        "@asset/": ASSET_TOOL_DIR,
        "@skill/": SKILL_DIR,
        "@project/": root,
        "@render/": render_dir,
    }
    for prefix, base in prefixes.items():
        if path_part.startswith(prefix):
            return (base / path_part[len(prefix):]).resolve()
    return (project_file.parent / path_part).resolve()


def resolve_includes(value, root, render_dir, project_file):
    if isinstance(value, dict):
        if set(value.keys()) == {"$include"}:
            spec = value["$include"]
            if not isinstance(spec, str):
                raise RenderError("$include must be a string, got %r" % (spec,))
            source = include_path(spec, root, render_dir, project_file)
            data = load_json(source)
            dotted = spec.split("#", 1)[1] if "#" in spec else ""
            for key in (part for part in dotted.split(".") if part):
                if not isinstance(data, dict) or key not in data:
                    raise RenderError("Include path %r has no key %r" % (spec, key))
                data = data[key]
            return resolve_includes(data, root, render_dir, project_file)
        return {key: resolve_includes(item, root, render_dir, project_file)
                for key, item in value.items()}
    if isinstance(value, list):
        return [resolve_includes(item, root, render_dir, project_file) for item in value]
    return value


def absolute(root, value):
    if not value:
        return ""
    candidate = Path(value)
    return as_posix(candidate if candidate.is_absolute() else root / candidate)


def normalise_rtt_channels(channels):
    """Render channels with the keys rtt.py actually reads.

    rtt.py resolves each channel through ``tcp_port`` / ``log_file``, while the
    project schema historically spelled them ``tcpPort`` / ``logFile``.  The
    template passes the list through verbatim, so a camelCase manifest used to
    render an rtt.json that rtt.py rejected with "channel 0 has invalid TCP port
    None".  Accept both spellings here so old manifests keep working.
    """
    normalised = []
    for channel in channels or []:
        if not isinstance(channel, dict):
            normalised.append(channel)
            continue
        entry = dict(channel)
        if "tcpPort" in entry and "tcp_port" not in entry:
            entry["tcp_port"] = entry.pop("tcpPort")
        if "logFile" in entry and "log_file" not in entry:
            entry["log_file"] = entry.pop("logFile")
        normalised.append(entry)
    return normalised


def build_tokens(cfg, root, tool_root, render_dir):
    modes = cfg.get("modes") or {}
    allowed = modes.get("allowed") or []
    default_mode = modes.get("default") or (allowed[0] if allowed else "Debug")
    paths = cfg.get("paths") or {}
    artifacts = cfg.get("artifacts") or {}
    probe = cfg.get("probe") or {}
    rtt = cfg.get("rtt") or {}
    memory = cfg.get("memory") or {}
    clangd = cfg.get("clangd") or {}
    adapters = probe.get("adapters") or {}

    def artifact(mode, key):
        entry = artifacts.get(mode) or {}
        return absolute(root, entry.get(key))

    modes_flash, modes_rtt, modes_memory = {}, {}, {}
    for mode in allowed:
        modes_flash[mode] = {"firmware": artifact(mode, "hex"), "elf": artifact(mode, "elf")}
        modes_rtt[mode] = {"elf": artifact(mode, "elf")}
        modes_memory[mode] = {"elf": artifact(mode, "elf"), "map": artifact(mode, "map")}

    adapters_flash = {
        name: {
            "interface": item.get("interface", name),
            "target": probe.get("target"),
            "speed_khz": item.get("speedKhz", 1000),
            "extra_args": item.get("extraArgs", []),
        }
        for name, item in adapters.items()
    }
    adapters_rtt = {
        name: {
            "interface": item.get("interface", name),
            "target": probe.get("target"),
            "speed_khz": item.get("speedKhz", 1000),
            "extra_args": [],
        }
        for name, item in adapters.items()
    }
    probes = {
        name: {"uid": None, "speedHz": probe.get("speedHz", 1000000), "transport": "swd"}
        for name in adapters
    }

    tokens = {
        "projectName": cfg.get("projectName") or "unnamed",
        "projectRootAbs": as_posix(root),
        "workspaceRootAbs": as_posix(cfg.get("_workspaceRoot") or root),
        "clangdFileAbs": absolute(cfg.get("_workspaceRoot") or root, clangd.get("clangdFile") or ".clangd"),
        "toolRootAbs": as_posix(tool_root),
        "buildDirAbs": absolute(root, paths.get("buildDir")),
        "cmakeListsAbs": absolute(root, paths.get("cmakeLists")),
        "mainFileAbs": absolute(root, paths.get("mainFile")),
        "linkerScriptAbs": absolute(root, paths.get("linkerScript")),
        "modeDefault": default_mode,
        "cmakePresets": modes.get("presets") or {m: m for m in allowed},
        "clangd": clangd.get("config") or {},
        "adaptersFlash": adapters_flash,
        "adaptersRtt": adapters_rtt,
        "defaultAdapter": probe.get("defaultAdapter") or (next(iter(adapters), None) or "stlink"),
        "modesFlash": modes_flash,
        "modesRtt": modes_rtt,
        "modesMemory": modes_memory,
        "backend": probe.get("backend") or "openocd",
        "openocdExecutable": probe.get("openocdExecutable") or "openocd",
        "openocdSearchPaths": probe.get("openocdSearchPaths") or [],
        "targetConfig": probe.get("targetConfig") or "",
        "interfaceConfigs": probe.get("interfaceConfigs") or {},
        "tclPort": probe.get("tclPort", 6666),
        "telnetPort": probe.get("telnetPort", 4444),
        "gdbPort": probe.get("gdbPort", 3333),
        "gdbExecutable": probe.get("gdbExecutable") or "arm-none-eabi-gdb",
        "pyocdTarget": probe.get("pyocdTarget") or "",
        "probeTypes": probe.get("probeTypes") or {},
        "probes": probes,
        "pythonExe": cfg.get("python"),
        "rttAddressMode": rtt.get("addressMode") or "elf-symbol",
        "rttSymbol": rtt.get("symbol") or "_SEGGER_RTT",
        "rttSymbolTool": rtt.get("symbolTool") or "arm-none-eabi-nm",
        "rttSearchId": rtt.get("searchId") or "SEGGER RTT",
        "rttSearchBase": rtt.get("searchBase") or "0x0",
        "rttSearchSize": rtt.get("searchSize") or "0x0",
        "rttPollingIntervalMs": rtt.get("pollingIntervalMs", 10),
        "rttStartupDelayMs": rtt.get("startupDelayMs", 500),
        "rttChannel": rtt.get("channel", 0),
        "rttHost": rtt.get("host") or "127.0.0.1",
        "rttTcpPort": rtt.get("tcpPort", 9091),
        "rttResumeAfterStart": rtt.get("resumeAfterStart", True),
        "rttConnectTimeoutMs": rtt.get("connectTimeoutMs", 10000),
        "rttLogFile": rtt.get("logFile") or "rtt_log.txt",
        "rttChannels": normalise_rtt_channels(rtt.get("channels")),
        "rttCapture": rtt.get("capture") or {"enabled": False, "keywords": [], "captureFile": "rtt_match.txt"},
        "memoryRegions": memory.get("regions") or [],
        "memoryDefaultProfiles": memory.get("defaultProfiles") or {},
        "memoryProfiles": memory.get("profiles") or {},
        "configBuildAbs": as_posix(render_dir / "build.json"),
        "configFlashAbs": as_posix(render_dir / "flash.json"),
        "configRttAbs": as_posix(render_dir / "rtt.json"),
        "configClangdAbs": as_posix(render_dir / "clangd.json"),
        "configCodegraphAbs": as_posix(render_dir / "codegraph.json"),
    }
    return tokens, default_mode, allowed


def render_template(text, tokens):
    unresolved = []
    for name, value in tokens.items():
        marker = "{@%s}" % name
        if isinstance(value, str):
            replacement = json.dumps(value, ensure_ascii=False)[1:-1]
            text = text.replace(marker, replacement)
        else:
            quoted = '"%s"' % marker
            if quoted in text:
                text = text.replace(quoted, json.dumps(value, ensure_ascii=False))
            else:
                text = text.replace(marker, json.dumps(value, ensure_ascii=False))
    for line in text.splitlines():
        if "{@" in line:
            unresolved.append(line.strip())
    if unresolved:
        raise RenderError("Unresolved template tokens: %s" % "; ".join(unresolved[:5]))
    return text


def write_json(path, text, check=False):
    try:
        data = json.loads(text)
    except json.JSONDecodeError as error:
        raise RenderError("Rendered %s is not valid JSON: %s" % (path.name, error)) from error
    if not check:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return data


def toolchain_document(cfg, tokens, root, tool_root, render_dir, default_mode, allowed):
    probe = cfg.get("probe") or {}
    rtt = cfg.get("rtt") or {}
    artifacts = cfg.get("artifacts") or {}
    default_artifacts = artifacts.get(default_mode) or {}
    return {
        "schemaVersion": 1,
        "_comment": "Generated by embedded-tool init_project.py; project-layer overrides merged on top of config/defaults.json.",
        "projectRoot": tokens["projectRootAbs"],
        "toolRoot": tokens["toolRootAbs"],
        "renderDir": as_posix(render_dir),
        "python": cfg.get("python"),
        "modes": {"default": default_mode, "allowed": allowed, "caseSensitive": True},
        "probe": {"backend": tokens["backend"], "adapter": tokens["defaultAdapter"]},
        "configs": {
            "build": tokens["configBuildAbs"],
            "flash": tokens["configFlashAbs"],
            "rtt": tokens["configRttAbs"],
            "verify": as_posix(render_dir / "verify.json"),
            "memory": as_posix(render_dir / "memory.json"),
            "clangd": tokens["configClangdAbs"],
            "codegraph": tokens["configCodegraphAbs"],
        },
        "artifacts": {
            "elf": absolute(root, default_artifacts.get("elf")),
            "map": absolute(root, default_artifacts.get("map")),
            "hex": absolute(root, default_artifacts.get("hex")),
        },
        "memory": {"defaultProfile": (cfg.get("memory") or {}).get("defaultProfile")},
    }


def main():
    configure_stdout()
    parser = argparse.ArgumentParser(add_help=True)
    parser.add_argument("--root", default=str(Path.cwd()), help="Target firmware project root")
    parser.add_argument("--project", default=None, help="Path to project.json adaptation manifest")
    parser.add_argument("--profile", default=None, help="Copy a bundled example manifest first")
    parser.add_argument("--check", action="store_true", help="Print the plan without writing files")
    parser.add_argument("--force", action="store_true", help="Overwrite an existing project.json when --profile is used")
    args = parser.parse_args()

    try:
        root = Path(args.root).resolve()
        if not root.is_dir():
            raise RenderError("Project root is not a directory: %s" % root)
        if not ASSET_TOOL_DIR.is_dir():
            raise RenderError("Bundled tool assets are missing: %s" % ASSET_TOOL_DIR)

        raw = None
        project_file = Path(args.project).resolve() if args.project else root / DEFAULT_PROJECT_FILE
        if args.profile:
            source = Path(args.profile)
            if not source.is_absolute() and not source.is_file():
                name = args.profile if args.profile.endswith(".json") else args.profile + ".project.json"
                source = PROFILE_DIR / name
            project_file = root / DEFAULT_PROJECT_FILE
            if project_file.is_file() and not args.force:
                print("[init] keeping existing %s (use --force to replace)" % project_file)
            elif args.check:
                # Preview the copy in memory: a fresh project has no on-disk
                # manifest for the renderer to load, and --check must stay
                # byte-for-byte read-only.
                raw = load_json(source)
                print("[init] would copy manifest from %s -> %s" % (source.name, project_file))
            else:
                project_file.parent.mkdir(parents=True, exist_ok=True)
                project_file.write_text(source.read_text(encoding="utf-8"), encoding="utf-8")
                print("[init] copied manifest from %s -> %s" % (source.name, project_file))

        if raw is None:
            if not project_file.is_file():
                raise RenderError("Adaptation manifest not found: %s (pass --profile to create one)" % project_file)
            raw = load_json(project_file)
        if raw.get("schemaVersion") != 1:
            raise RenderError("project.json schemaVersion must be 1")

        relative_root = raw.get("projectRoot") or "."
        project_root = (root / relative_root).resolve() if not Path(relative_root).is_absolute() else Path(relative_root).resolve()
        render_dir = (root / (raw.get("renderDir") or ".embedded-tool")).resolve()
        cfg = resolve_includes(raw, project_root, render_dir, project_file)
        # The workspace root (where .clangd / .codegraph live) is the CLI root,
        # which may differ from projectRoot (e.g. projectRoot="obj").
        cfg["_workspaceRoot"] = root
        tokens, default_mode, allowed = build_tokens(cfg, project_root, ASSET_TOOL_DIR, render_dir)

        outputs = []
        for template_name, output_name in TEMPLATE_OUTPUTS.items():
            template_path = TEMPLATE_DIR / template_name
            rendered = render_template(template_path.read_text(encoding="utf-8"), tokens)
            write_json(render_dir / output_name, rendered, check=args.check)
            outputs.append(output_name)

        document = toolchain_document(cfg, tokens, project_root, ASSET_TOOL_DIR, render_dir, default_mode, allowed)
        write_json(render_dir / "toolchain.json", json.dumps(document, ensure_ascii=False), check=args.check)
        outputs.append("toolchain.json")

        print("[init] project root : %s" % project_root)
        print("[init] bundled tools: %s" % ASSET_TOOL_DIR)
        print("[init] render dir   : %s" % render_dir)
        print("[init] %s %d config file(s): %s" % (
            "would write" if args.check else "wrote", len(outputs), ", ".join(outputs)))
        print("[init] next: python %s --root %s --check" % (
            (SKILL_DIR / "scripts" / "toolchain_route.py").as_posix(), root))
        return 0
    except RenderError as error:
        print("[init] FAILED: %s" % error)
        return 1


if __name__ == "__main__":
    sys.exit(main())
