#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Standalone clangd configuration and compilation-database checker.

Decoupled from build/build.py: building firmware never touches .clangd anymore.
Paths come from a rendered <project>/.embedded-tool/clangd.json, so this script
can live anywhere (SCRIPT_DIR / absolute_path == absolute_path in pathlib).

Usage:
    python clangd.py setup  --config <render>/clangd.json --mode Debug
    python clangd.py check  --config <render>/clangd.json
    python clangd.py help   --config <render>/clangd.json
"""

import argparse
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

SCRIPT_DIR = Path(__file__).parent.resolve()
DEFAULT_CONFIG_FILE = SCRIPT_DIR / "clangd.json"


def load_config(config_path: Path) -> dict:
    if not config_path.exists():
        print(f"[ERROR] Config file not found: {config_path}")
        print(f"  Run init_project.py to render the clangd config.")
        sys.exit(2)
    with open(config_path, "r", encoding="utf-8-sig") as f:
        try:
            return json.load(f)
        except json.JSONDecodeError as error:
            print(f"[ERROR] Invalid JSON in {config_path}: {error}")
            sys.exit(2)


def resolve_path(cfg: dict, key: str) -> Path:
    paths = cfg.get("paths", {})
    path_str = paths.get(key, "")
    if not path_str:
        print(f"[ERROR] Path '{key}' not found in config file")
        sys.exit(2)
    return (SCRIPT_DIR / path_str).resolve()


def check_tool(tool: str) -> bool:
    if shutil.which(tool):
        return True
    print(f"[ERROR] 未找到工具: {tool}，请确保已安装并添加到 PATH")
    return False


def compile_db_path(cfg: dict, mode: str) -> Path:
    """Locate compile_commands.json using only manifest data (no preset loop)."""
    build_dir = resolve_path(cfg, "build_dir")
    db_path = build_dir / mode.capitalize() / "compile_commands.json"
    if not db_path.is_file():
        print(f"[WARN] 未找到编译数据库: {db_path}")
        print(f"  请先运行 cmake --preset {mode.capitalize()} 生成 compile_commands.json")
        return None
    return db_path


def setup(cfg: dict, mode: str):
    """Write .clangd with a CompilationDatabase path derived from the manifest."""
    clangd_path = resolve_path(cfg, "clangd_file")
    db_path = compile_db_path(cfg, mode)
    if db_path is None:
        print("[WARN] 仍按清单推导路径写出 .clangd，但 compile_commands.json 尚不存在")

    clangd_cfg = cfg.get("clangd", {})
    compile_flags = clangd_cfg.get("compile_flags", {})
    index_cfg = clangd_cfg.get("index", {})
    diagnostics_cfg = clangd_cfg.get("diagnostics", {})

    remove_list = compile_flags.get("remove", [])
    add_list = compile_flags.get("add", [])
    background = index_cfg.get("background", "Build")
    unused_includes = diagnostics_cfg.get("unused_includes", "Strict")
    missing_includes = diagnostics_cfg.get("missing_includes", "Strict")

    # .clangd resolves CompilationDatabase relative to its own directory.
    try:
        db_rel = os.path.relpath(db_path.parent, clangd_path.parent).replace(os.sep, "/")
    except (ValueError, AttributeError):
        print("[ERROR] 无法计算编译数据库相对路径")
        sys.exit(2)

    remove_yaml = "\n".join(f"    - {item}" for item in remove_list)
    add_yaml = "\n".join(f"    - {item}" for item in add_list)

    content = f"""CompileFlags:
  CompilationDatabase: {db_rel}
  Remove:
{remove_yaml}
  Add:
{add_yaml}
Index:
  Background: {background}
Diagnostics:
  UnusedIncludes: {unused_includes}
  MissingIncludes: {missing_includes}
"""

    clangd_path.parent.mkdir(parents=True, exist_ok=True)
    if clangd_path.is_file() and clangd_path.read_text(encoding="utf-8-sig") == content:
        print(f"[OK] .clangd 已是最新，无需覆盖")
        print(f"       路径: {clangd_path}")
        print(f"       指向: {db_rel}/compile_commands.json")
        return
    with open(clangd_path, "w", encoding="utf-8", newline="\n") as f:
        f.write(content)

    print(f"\n[OK] 已创建/更新 .clangd 配置文件")
    print(f"       路径: {clangd_path}")
    print(f"       指向: {db_rel}/compile_commands.json")


def check(cfg: dict, mode: str):
    """Validate clangd parsing; ignore clangd's own return code by design."""
    if not check_tool("clangd"):
        sys.exit(2)

    main_file = resolve_path(cfg, "main_file")
    if not main_file.is_file():
        print(f"[ERROR] 未找到文件: {main_file}")
        sys.exit(2)

    print(f"\n{'=' * 60}")
    print(f"  验证 clangd 配置")
    print(f"{'=' * 60}")

    cmd = ["clangd", "--check", str(main_file)]
    db_path = compile_db_path(cfg, mode)
    if db_path:
        cmd.extend(["--compile-commands-dir", str(db_path.parent)])
        print(f"  使用编译数据库: {db_path.parent}")
    else:
        print(f"[WARN] 继续检查，但 clangd 可能找不到编译参数")

    result = subprocess.run(
        cmd,
        cwd=resolve_path(cfg, "workspace_root"),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    output = result.stdout + result.stderr

    if "All checks completed 0 errors" in output:
        print("\n[OK] clangd 验证通过，0 错误")
    elif "error" in output.lower():
        print("\n[WARN] clangd 检测到错误，请检查输出")
    else:
        print("\n[INFO] clangd 检查完成")

    for line in output.splitlines():
        if any(k in line for k in ["error", "warning", "All checks", "Failed"]):
            print(f"  {line.strip()}")

    print("\n[INFO] clangd 返回码仅供参考，不作为构建门禁")


def print_help():
    print("""
======================================================================
  clangd 独立工具（与构建脚本解耦）
======================================================================

用法: python clangd.py <命令> [选项]

命令:
  setup   按清单生成/更新 .clangd（CompilationDatabase 由路径推导）
  check   验证 clangd 能否解析 main.c（返回码仅供参考）
  help    显示此帮助信息

选项:
  --config CONFIG  渲染后的 clangd.json 路径
  --mode MODE      Debug 或 Release（默认 Debug）

示例:
  python clangd.py setup --config <render>/clangd.json --mode Debug
  python clangd.py check --config <render>/clangd.json
======================================================================
""")


def main():
    parser = argparse.ArgumentParser(description="Standalone clangd tool", add_help=False)
    parser.add_argument("command", nargs="?", default="help",
                        choices=["setup", "check", "help"])
    parser.add_argument("--config", default=str(DEFAULT_CONFIG_FILE))
    parser.add_argument("--mode", choices=["Debug", "Release", "debug", "release"],
                        default="Debug")
    args = parser.parse_args()
    mode = args.mode.capitalize()

    if args.command == "help":
        print_help()
        return

    cfg = load_config(Path(args.config))
    {"setup": lambda: setup(cfg, mode), "check": lambda: check(cfg, mode)}[args.command]()


if __name__ == "__main__":
    main()
