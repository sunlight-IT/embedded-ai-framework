#!/usr/bin/env python3
"""Resolve which parser hardware-intake should call, from a declarative config.

The skill never hardcodes a PDF/image tool. This script reads
``config/parsers.json`` (or an override), finds the executable, probes it, and
prints the exact command template for each capability. If a capability has no
working provider it is reported as MISSING instead of being guessed.

Usage:
    python parser_route.py [--config <file>] [--root <intake-root>]
                           [--provider <name>] [--capability <name>]
                           [--json] [--check]

Config resolution order (first wins):
    1. --config <file>
    2. <root>/.hardware-intake.json      (per-project override)
    3. <skill_dir>/config/parsers.json   (shipped default)

Override semantics: same-name provider blocks are merged key by key, other
providers are kept, and ``active`` is taken from the override when present.

Exit codes:
    0  every requested capability resolved
    1  a required capability has no working provider
    2  usage error / config unreadable
"""

import argparse
import json
import os
import shlex
import shutil
import subprocess
import sys

SKILL_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DEFAULT_CONFIG = os.path.join(SKILL_DIR, "config", "parsers.json")
OVERRIDE_NAME = ".hardware-intake.json"
CAPABILITIES = ["text", "text_tables", "structure", "vector_geometry",
                "render_pages", "tables_json", "ocr"]


def load_json(path, required):
    try:
        with open(path, "r", encoding="utf-8-sig") as handle:
            return json.load(handle)
    except FileNotFoundError:
        if required:
            print("error: config not found: %s" % path, file=sys.stderr)
            sys.exit(2)
        return None
    except ValueError as exc:
        print("error: %s is not valid JSON: %s" % (path, exc), file=sys.stderr)
        sys.exit(2)


def merge(base, override):
    """Shallow-merge providers, take scalar keys from the override."""
    out = dict(base)
    for key in ("active", "capabilities_required"):
        if key in override:
            out[key] = override[key]
    providers = dict(base.get("providers") or {})
    for name, block in (override.get("providers") or {}).items():
        if name in providers and isinstance(providers[name], dict) and isinstance(block, dict):
            merged = dict(providers[name])
            merged.update(block)
            providers[name] = merged
        else:
            providers[name] = block
    out["providers"] = providers
    return out


def pick_config(args):
    if args.config:
        return load_json(args.config, required=True), args.config
    if args.root:
        candidate = os.path.join(args.root, OVERRIDE_NAME)
        override = load_json(candidate, required=False)
        if override is not None:
            return merge(load_json(DEFAULT_CONFIG, True), override), candidate
    return load_json(DEFAULT_CONFIG, True), DEFAULT_CONFIG


def expand(token):
    """Expand $VAR, <skill_dir>, <HOME>, ~ and any glob in one locate entry."""
    if not isinstance(token, str) or not token.strip():
        return []
    text = token.strip()
    text = text.replace("<skill_dir>", SKILL_DIR)
    text = text.replace("<HOME>", os.path.expanduser("~"))
    text = os.path.expandvars(os.path.expanduser(text))
    text = os.path.normpath(text) if os.sep in text or "/" in text else text
    if any(ch in text for ch in "*?["):
        import glob
        return sorted(glob.glob(text))
    return [text]


def locate_provider(block):
    """Return the first locate entry that actually exists / is on PATH."""
    entries = block.get("locate") or []
    for entry in entries:
        if not isinstance(entry, str):
            continue
        head = entry.split()[0] if entry.split() else ""
        # env-var style entry: a bare "$NAME" expands to a path
        if head.startswith("$") or head.startswith("<") or head.startswith("~"):
            for candidate in expand(entry):
                if os.path.isfile(candidate):
                    return candidate
            continue
        # command string such as "python -m docling" or "workbuddy-pdf"
        if " " in entry and not os.path.exists(head):
            exe = shutil.which(head)
            if exe:
                return entry
            continue
        if os.path.isfile(head):
            return head
        for candidate in expand(entry):
            if os.path.isfile(candidate):
                return candidate
        on_path = shutil.which(head)
        if on_path:
            return on_path
    return None


def run_probe(command, cli):
    """Run the provider's probe. Returns (first line, ok).

    `probe` may be a string or an argv array. Arrays are preferred: quoting a
    one-liner like `python -c "import fitz"` does not survive shlex splitting
    the same way on every platform.
    """
    if not command:
        return None, None
    if isinstance(command, list):
        argv = [str(part).replace("{cli}", cli or "") for part in command]
    else:
        rendered = command.replace("{cli}", cli or "")
        if not rendered.strip():
            return None, None
        argv = shlex.split(rendered, posix=(os.name != "nt"))
    try:
        done = subprocess.run(argv, capture_output=True, text=True, timeout=25)
    except (OSError, subprocess.SubprocessError) as exc:
        return "probe failed: %s" % exc, False
    blob = (done.stdout or "").strip() or (done.stderr or "").strip()
    lines = [line.replace("\r", " ").strip() for line in blob.splitlines() if line.strip()]
    first = lines[0] if lines else "exit %d" % done.returncode
    if done.returncode != 0:
        return "probe failed (exit %d): %s" % (done.returncode, first), False
    return first, True


def resolve_routes(config, provider_name=None):
    providers = config.get("providers") or {}
    active = provider_name or config.get("active")
    if active not in providers:
        print("error: active provider %r is not defined" % active, file=sys.stderr)
        sys.exit(2)
    block = providers[active] or {}
    cli = locate_provider(block)
    commands = block.get("commands") or {}
    routes = {}
    for capability in CAPABILITIES:
        template = commands.get(capability)
        if template:
            routes[capability] = {"template": template, "status": "ok"}
        elif capability in (block.get("capabilities") or []):
            routes[capability] = {
                "template": None, "status": "agent",
                "note": "由 agent 调用 skill %r，不走命令行" % block.get("skill_name"),
            }
        else:
            routes[capability] = {"template": None, "status": "missing"}
    return active, block, cli, routes


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--config", help="explicit config file")
    parser.add_argument("--root", help="intake root that may hold %s" % OVERRIDE_NAME)
    parser.add_argument("--provider", help="override the active provider")
    parser.add_argument("--capability", choices=CAPABILITIES, help="print one capability")
    parser.add_argument("--json", action="store_true", help="machine-readable output")
    parser.add_argument("--check", action="store_true",
                        help="exit 1 when a required capability is unresolved")
    args = parser.parse_args(argv)

    config, source = pick_config(args)
    active, block, cli, routes = resolve_routes(config, args.provider)
    probe, probe_ok = run_probe(block.get("probe"), cli)

    if args.capability:
        routes = {args.capability: routes[args.capability]}

    if args.json:
        print(json.dumps({
            "config": source,
            "active": active,
            "kind": block.get("kind"),
            "cli": cli,
            "probe": probe,
            "routes": routes,
            "quirks": block.get("quirks") or [],
        }, ensure_ascii=False, indent=2))
    else:
        print("config    : %s" % source)
        print("provider  : %s (%s)" % (active, block.get("kind")))
        if block.get("description"):
            print("about     : %s" % block["description"])
        print("cli       : %s" % (cli or "NOT FOUND"))
        print("probe     : %s" % (probe or "skipped"))
        print("routes    :")
        print("%-18s %-8s %s" % ("capability", "status", "command"))
        for name, route in routes.items():
            if route["status"] == "ok":
                detail = route["template"]
            elif route["status"] == "agent":
                detail = route["note"]
            else:
                detail = "no provider implements this capability"
            print("%-18s %-8s %s" % (name, route["status"], detail))
        quirks = block.get("quirks") or []
        if quirks:
            print("quirks    :")
            for item in quirks:
                print("  - %s" % item)

    required = config.get("capabilities_required") or []
    unresolved = [c for c in required
                  if c in routes and routes[c]["status"] == "missing"]
    if cli is None:
        print("\nERROR: active provider %r is not installed on this machine" % active,
              file=sys.stderr)
        return 1
    if probe_ok is False:
        print("\nERROR: active provider %r is present but its probe failed: %s"
              % (active, probe), file=sys.stderr)
        return 1
    if unresolved:
        print("\nERROR: required capabilities unresolved: %s" % ", ".join(unresolved),
              file=sys.stderr)
        return 1
    if args.check and probe is None:
        print("\nERROR: provider has no probe command and cannot be verified",
              file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
