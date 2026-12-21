#!/usr/bin/env python3
"""Build, flash and run the RTT validation workflow.

工作流的阶段清单、脚本名、参数与默认值全部来自 verify.json；程序本身只是
按配置展开命令行，进程在工具目录（paths.tool_root）中启动，因此命令行里
只出现配置中的相对路径，不依赖本机绝对路径，换机器或换目录都不会失效。
"""

import argparse
import json
import re
import subprocess
import sys
from pathlib import Path


SCRIPT_DIR = Path(__file__).resolve().parent
DEFAULT_CONFIG_FILE = SCRIPT_DIR / "verify.json"
TOKEN_PATTERN = re.compile(r"\{([^{}]+)\}")


class ConfigError(RuntimeError):
    """verify.json 内容缺失或格式错误。"""


class _MissingToken(Exception):
    """占位符在本次运行中没有取值。"""


def load_config(config_path: Path) -> dict:
    """加载工作流配置。"""
    if not config_path.exists():
        raise ConfigError(f"Config file not found: {config_path}")
    with open(config_path, "r", encoding="utf-8-sig") as config_file:
        try:
            return json.load(config_file)
        except json.JSONDecodeError as error:
            raise ConfigError(f"Invalid JSON in {config_path}: {error}") from error


def resolve_tool_root(config: dict, config_dir: Path) -> Path:
    """按 paths.tool_root 定位工具目录，相对 verify.json 所在目录解析。"""
    relative_root = config.get("paths", {}).get("tool_root")
    if not relative_root:
        raise ConfigError("Config missing paths.tool_root")
    return (config_dir / relative_root).resolve()


def _lookup(values: dict, token: str):
    """按 a.b.c 的形式取值，缺失时返回 None。"""
    current = values
    for part in token.split("."):
        if not isinstance(current, dict):
            return None
        current = current.get(part)
        if current is None:
            return None
    return current


def _substitute(argument: str, values: dict) -> str | None:
    """替换 {token} 占位符；任一占位符没有取值时返回 None。"""

    def replace(match: re.Match) -> str:
        resolved = _lookup(values, match.group(1))
        if resolved is None:
            raise _MissingToken(match.group(1))
        return str(resolved)

    try:
        return TOKEN_PATTERN.sub(replace, argument)
    except _MissingToken:
        return None


def expand_argument(argument, values: dict) -> list[str]:
    """展开 args 中的一项：字符串，或 [flag, value] 组成的可选参数。"""
    if isinstance(argument, str):
        resolved = _substitute(argument, values)
        return [] if resolved is None else [resolved]

    if isinstance(argument, (list, tuple)) and 0 < len(argument) <= 2:
        resolved = [_substitute(str(item), values) for item in argument]
        if any(item is None for item in resolved):
            return []
        return resolved

    raise ConfigError(f"stages[].args accepts only a string or [flag, value]: {argument!r}")


def build_stage_commands(
    config: dict,
    mode: str | None,
    adapter: str | None,
    port: int | None,
    channel: int | None,
    log_path: str | None,
    include_optional: bool = False,
) -> list[tuple[str, list[str]]]:
    """按配置生成阶段命令；命令行内只使用相对路径。

    stages 中 ``optional`` 为 true 的阶段默认跳过，只有 include_optional
    为 True（命令行 --dma-layout）时才加入。目前唯一的可选阶段是
    build/check_dma_layout.py。
    """
    stages_config = config.get("stages")
    if not stages_config:
        raise ConfigError("Config missing stages list")

    python_exe = config.get("python") or sys.executable
    values = {
        "project_name": config.get("project_name", ""),
        "mode": mode,
        "adapter": adapter,
        "port": None if port is None else str(port),
        "channel": None if channel is None else str(channel),
        "log": log_path,
        "config": config.get("configs", {}),
    }

    stages = []
    for index, stage in enumerate(stages_config, start=1):
        if stage.get("optional") and not include_optional:
            continue
        script = stage.get("script")
        if not script:
            raise ConfigError(f"stages[{index}] missing script")
        command = [python_exe, script]
        for argument in stage.get("args", []):
            command.extend(expand_argument(argument, values))
        stages.append((stage.get("name") or Path(script).stem, command))
    return stages


def missing_stage_files(config: dict, tool_root: Path) -> list[str]:
    """返回配置引用但不存在的脚本或配置文件。"""
    referenced = [stage.get("script", "") for stage in config.get("stages", [])]
    referenced += [str(path) for path in config.get("configs", {}).values()]
    return [name for name in referenced if not (tool_root / name).exists()]


def format_command(command: list[str]) -> str:
    """输出命令时把当前解释器显示为 python，避免打印本机绝对路径。"""
    displayed = list(command)
    if not displayed:
        return ""
    executable = sys.executable
    if executable and Path(displayed[0]).resolve() == Path(executable).resolve():
        displayed[0] = "python"
    return " ".join(displayed)


def plan_stages(stages: list[tuple[str, list[str]]]) -> None:
    """打印将要执行的阶段命令，不做任何调用。"""
    for stage_name, command in stages:
        print(f"[VERIFY] {stage_name}: {format_command(command)}")


def run_workflow(stages: list[tuple[str, list[str]]], tool_root: Path) -> int:
    """在工具目录依次运行各阶段，遇到第一个失败阶段即停止。"""
    for stage_name, command in stages:
        print(f"\n[VERIFY] {stage_name.upper()} stage")
        print(f"[VERIFY] CMD: {format_command(command)}\n")
        result = subprocess.run(command, check=False, cwd=str(tool_root))
        if result.returncode != 0:
            print(f"[VERIFY] FAILED: {stage_name} (exit code {result.returncode})")
            return result.returncode

        print(f"[VERIFY] {stage_name.upper()} stage finished")

    print(f"\n[VERIFY] Workflow finished: {', '.join(name for name, _ in stages)}")
    print("[VERIFY] RTT output is the RM3100 runtime validation evidence.")
    return 0


def enable_line_buffering() -> None:
    """输出被重定向到日志时也逐行刷新，阶段标题不会攒到流程结束才出现。"""
    try:
        sys.stdout.reconfigure(line_buffering=True)
    except (AttributeError, ValueError):
        pass


def print_help() -> None:
    print("STM32H743 build/flash/RTT validation workflow")
    print("")
    print("Usage:")
    print("  python tool/verify.py [--mode Debug] [--adapter stlink]")
    print("                         [--port PORT] [--channel CHANNEL] [--log PATH]")
    print("                         [--dma-layout] [--config tool/verify.json] [--dry-run]")
    print("")
    print("Stages, scripts, arguments and defaults come from verify.json.")
    print("Port and channel keep the rtt.json values unless overridden here.")
    print("--dry-run prints the resolved stage commands without running them.")
    print("The workflow runs build, flash and RTT in that order.")
    print("--dma-layout adds the optional DMA layout check between build and flash.")
    print("Press Ctrl+C during RTT to stop capture after the hardware check.")


def main() -> int:
    enable_line_buffering()

    parser = argparse.ArgumentParser(add_help=False)
    parser.add_argument("--mode", default=None)
    parser.add_argument("--adapter", default=None)
    parser.add_argument("--port", type=int, default=None)
    parser.add_argument("--channel", type=int, default=None)
    parser.add_argument("--log", default=None)
    parser.add_argument("--config", default=str(DEFAULT_CONFIG_FILE))
    parser.add_argument("--dma-layout", action="store_true", dest="dma_layout")
    parser.add_argument("--dry-run", action="store_true", dest="dry_run")
    parser.add_argument("-h", "--help", action="store_true", dest="show_help")
    args = parser.parse_args()

    if args.show_help:
        print_help()
        return 0

    try:
        config_path = Path(args.config).resolve()
        config = load_config(config_path)
        tool_root = resolve_tool_root(config, config_path.parent)

        defaults = config.get("defaults", {})
        mode = args.mode or defaults.get("mode")
        if not mode:
            raise ConfigError("No build mode: set defaults.mode in verify.json or pass --mode")
        adapter = args.adapter or defaults.get("adapter")
        port = args.port if args.port is not None else defaults.get("port")
        channel = args.channel if args.channel is not None else defaults.get("channel")

        stages = build_stage_commands(
            config, mode, adapter, port, channel, args.log, args.dma_layout
        )

        missing = missing_stage_files(config, tool_root)
        if missing:
            raise ConfigError(
                "Missing scripts or configs (relative to " + str(tool_root) + "): " + ", ".join(missing)
            )
    except ConfigError as error:
        print(f"[VERIFY] FAILED: {error}")
        return 1

    print(f"[VERIFY] Config: {config_path} | Tool root: {tool_root}")
    if args.dry_run:
        plan_stages(stages)
        return 0

    return run_workflow(stages, tool_root)


if __name__ == "__main__":
    sys.exit(main())
