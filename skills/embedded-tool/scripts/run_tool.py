#!/usr/bin/env python3
"""Run one capability of the resolved embedded toolchain profile.

The script never reimplements a tool. It expands the configured command,
runs it with the configured working directory, judges the result against
the configured markers and passes the process exit code through.

Usage:
    python run_tool.py build --root <project> --profile <name> --dry-run
    python run_tool.py flash --root <project> --set mode=Release
    python run_tool.py rtt   --root <project> --timeout 10
    python run_tool.py memory --root <project> --set subcommand=symbols
"""

from __future__ import annotations

import argparse
import json
import os
import signal
import subprocess
import sys
import time
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import toolchain_route as route


def parse_args():
    parser = argparse.ArgumentParser(add_help=True)
    parser.add_argument("capability", help="Capability name from the active profile")
    parser.add_argument("--root", default=str(Path.cwd()))
    parser.add_argument("--config", default=None)
    parser.add_argument("--profile", default=None)
    parser.add_argument("--set", action="append", default=[], dest="overrides", metavar="KEY=VALUE")
    parser.add_argument("--dry-run", action="store_true", dest="dry_run")
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--timeout", type=float, default=None, help="Seconds; also authorises a long-running stage")
    parser.add_argument("--yes-long-running", action="store_true", dest="yes_long_running")
    return parser.parse_args()


def emit(result, as_json):
    if as_json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        print("[run ] capability : %s" % result["capability"])
        print("[run ] command    : %s" % result["command"])
        print("[run ] cwd        : %s" % result["cwd"])
        print("[run ] exit code  : %s" % result["exitCode"])
        print("[run ] success    : %s" % result["success"])
        if result["markerMisses"]:
            print("[run ] missing markers: %s" % ", ".join(result["markerMisses"]))
        if result["failureHits"]:
            print("[run ] failure markers: %s" % ", ".join(result["failureHits"]))
        if result["reason"]:
            print("[run ] reason     : %s" % result["reason"])
        for blocker in result.get("blocking") or []:
            print("[run ] blocked by : %s" % blocker)
        print("[run ] output tail:")
        for line in result["outputTail"]:
            print("       %s" % line)


def terminate_tree(process):
    """Stop a timed-out command together with the helpers it spawned."""
    if process.poll() is not None:
        return
    if os.name == "nt":
        subprocess.run(["taskkill", "/PID", str(process.pid), "/T", "/F"],
                       capture_output=True)
        return
    try:
        os.killpg(os.getpgid(process.pid), signal.SIGKILL)
    except (ProcessLookupError, PermissionError):
        process.kill()


def preflight_blocking(route, cfg, root, values, capability, cap):
    """Check the selected capability before invoking its underlying script."""
    readiness = route.assess_build_readiness(cfg, root, [capability])
    blocking = list(readiness["blocking"])
    artifacts = values.get("artifacts") or {}
    for key in cap.get("requiredArtifacts") or []:
        relative = artifacts.get(key)
        if not isinstance(relative, str) or not relative.strip():
            blocking.append("%s: required %s artifact path is not configured" % (capability, key))
            continue
        artifact_path = (root / relative).resolve() if not Path(relative).is_absolute() else Path(relative).resolve()
        if not artifact_path.is_file():
            blocking.append("%s: required %s artifact is missing: %s" % (
                capability, key, artifact_path))
    return blocking


def main():
    route.configure_stdout()
    args = parse_args()
    try:
        overrides = route.parse_overrides(args.overrides)
        cli_root = Path(args.root)
        cfg, layers = route.resolve_config(cli_root, args.config, args.profile)
        root = route.effective_root(cli_root, cfg)
        errors, warnings = route.validate_config(cfg)
        if errors:
            for error in errors:
                print("[run ] config error: %s" % error)
            return 1
        caps = cfg.get("capabilities") or {}
        cap = caps.get(args.capability)
        if not isinstance(cap, dict) or not cap.get("enabled"):
            available = [name for name, item in caps.items() if isinstance(item, dict) and item.get("enabled")]
            print("[run ] capability %r is not enabled. Available: %s" % (args.capability, ", ".join(available) or "none"))
            return 1
    except route.ConfigError as error:
        print("[run ] FAILED: %s" % error)
        return 1

    values = route.build_values(cfg, root, overrides, cap)
    try:
        command = route.command_for(cap, values)
    except route.ConfigError as error:
        print("[run ] FAILED: %s" % error)
        return 1
    workdir = route.cwd_for(root, cap, cfg.get("toolRoot"))
    blocking = preflight_blocking(route, cfg, root, values, args.capability, cap)

    base = {
        "capability": args.capability,
        "command": route.format_command(command),
        "cwd": str(workdir),
        "longRunning": bool(cap.get("longRunning")),
        "exitCode": None,
        "success": None,
        "markerMisses": [],
        "failureHits": [],
        "reason": "",
        "outputTail": [],
        "warnings": warnings,
        "blocking": blocking,
    }

    if args.dry_run:
        base["success"] = None
        base["reason"] = "dry-run: command not executed" + (
            "; prerequisites not ready (see blocking)" if blocking else "")
        emit(base, args.json)
        return 0

    if blocking:
        base["success"] = False
        base["reason"] = "preflight blocked: " + "; ".join(blocking)
        emit(base, args.json)
        return 1

    if cap.get("longRunning") and not (args.timeout or args.yes_long_running):
        base["success"] = False
        base["reason"] = "long-running stage refused; pass --timeout SECONDS or --yes-long-running"
        emit(base, args.json)
        return 1

    started = time.monotonic()
    timed_out = False
    output = ""
    returncode = None
    try:
        process = subprocess.Popen(
            command, cwd=str(workdir), stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT, text=True, errors="replace",
            start_new_session=(os.name != "nt"),
        )
    except OSError as error:
        base["success"] = False
        base["exitCode"] = 127
        base["reason"] = "failed to start: %s" % error
        emit(base, args.json)
        return 127

    try:
        output = process.communicate(timeout=args.timeout)[0] or ""
        returncode = process.returncode
    except subprocess.TimeoutExpired:
        timed_out = True
        # Kill the whole process tree while the parent is still alive.  Going
        # through subprocess.run() would terminate only the parent, leaving
        # helpers such as OpenOCD bound to the RTT ports; the next capture then
        # aborts with "port is occupied" and needs a manual taskkill.
        terminate_tree(process)
        try:
            output = process.communicate(timeout=10)[0] or ""
        except subprocess.TimeoutExpired:
            output = ""
        returncode = 124

    duration = int((time.monotonic() - started) * 1000)
    markers = cap.get("successMarkers") or []
    failures = cap.get("failureMarkers") or []
    misses = [marker for marker in markers if marker not in output]
    hits = [marker for marker in failures if marker in output]
    allowed_codes = cap.get("successExitCodes") or [0]
    rc_ok = returncode in allowed_codes
    # A long-running capture (rtt, verify) is meant to be stopped by a timeout;
    # that is its normal termination, so a 124 with the readiness marker seen is
    # a success.  Everything else still requires an allowed exit code.
    if timed_out and cap.get("longRunning"):
        rc_ok = True
    success = rc_ok and not misses and not hits

    reasons = []
    if timed_out and rc_ok:
        reasons.append("long-running stage stopped by timeout (expected)")
    elif not rc_ok:
        reasons.append("exit code %d not in %s" % (returncode, allowed_codes))
    if misses:
        reasons.append("success markers absent: %s" % ", ".join(misses))
    if hits:
        reasons.append("failure markers present: %s" % ", ".join(hits))
    if not reasons:
        reasons.append("exit code and markers satisfied")

    lines = [line.rstrip() for line in output.splitlines() if line.strip()]
    base.update({
        "exitCode": returncode,
        "success": success,
        "markerMisses": misses,
        "failureHits": hits,
        "reason": "; ".join(reasons),
        "outputTail": lines[-40:],
        "durationMs": duration,
        "exitCodeMeanings": cap.get("exitCodeMeanings") or {},
    })
    emit(base, args.json)

    if returncode != 0:
        return returncode
    return 0 if success else 2


if __name__ == "__main__":
    sys.exit(main())
