#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Standalone CodeGraph index tool, decoupled from build/build.py.

Paths come from a rendered <project>/.embedded-tool/codegraph.json, so this
script can live anywhere (SCRIPT_DIR / absolute_path == absolute_path).

Usage:
    python codegraph.py init   --config <render>/codegraph.json
    python codegraph.py sync   --config <render>/codegraph.json
    python codegraph.py help   --config <render>/codegraph.json
"""

import argparse
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

SCRIPT_DIR = Path(__file__).parent.resolve()
DEFAULT_CONFIG_FILE = SCRIPT_DIR / "codegraph.json"


def load_config(config_path: Path) -> dict:
    if not config_path.exists():
        print(f"[ERROR] Config file not found: {config_path}")
        print(f"  Run init_project.py to render the codegraph config.")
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


def run_command(cmd: list, cwd: Path) -> int:
    print(f"\n[CMD] {' '.join(cmd)}\n")
    use_shell = False
    if os.name == "nt":
        executable = shutil.which(cmd[0])
        if executable and executable.lower().endswith((".cmd", ".bat", ".ps1")):
            use_shell = True
    result = subprocess.run(cmd, cwd=cwd, check=False, shell=use_shell)
    return result.returncode


def codegraph(cfg: dict, action: str):
    project_root = resolve_path(cfg, "workspace_root")
    project_name = cfg.get("project_name", "unnamed")
    index_dir = project_root / ".codegraph"

    if not shutil.which("codegraph"):
        print("[ERROR] 未找到 codegraph 工具，请确保已安装")
        print("  安装方法: npm install -g codegraph")
        sys.exit(2)

    commands = {
        "init": ["codegraph", "init", "-y", str(project_root)],
        "status": ["codegraph", "status"],
        "files": ["codegraph", "files"],
        "sync": ["codegraph", "sync"],
    }
    if action not in commands:
        print(f"[ERROR] 未知的 CodeGraph 操作: {action}")
        print(f"  支持的操作: init, status, files, sync")
        sys.exit(2)

    print(f"\n{'=' * 60}")
    print(f"  CodeGraph {action}: {project_name}")
    print(f"  工程路径: {project_root}")
    print(f"{'=' * 60}")

    if action == "init" and index_dir.exists():
        print(f"[INFO] CodeGraph 已初始化: {index_dir}")
        print(f"  如需重新初始化，请删除该目录后重试")
        return
    if action != "init" and not index_dir.exists():
        print(f"[WARN] CodeGraph 未初始化，请先运行 init")
        sys.exit(2)

    try:
        rc = run_command(commands[action], cwd=project_root)
    except FileNotFoundError:
        print("[ERROR] 无法执行 codegraph 命令")
        sys.exit(2)
    if rc != 0:
        print(f"[ERROR] codegraph {action} 失败，返回码: {rc}")
        sys.exit(rc)

    print(f"\n[OK] CodeGraph {action} 完成")
    if action == "init":
        print(f"  配置目录: {index_dir}")
        print(f"  使用: codegraph query <symbol> 查询代码")


def print_help():
    print("""
======================================================================
  CodeGraph 独立工具（与构建脚本解耦）
======================================================================

用法: python codegraph.py <命令> [选项]

命令:
  init     初始化 .codegraph 索引
  status   查看索引状态
  files    列出文件结构
  sync     同步索引
  help     显示此帮助信息

选项:
  --config CONFIG  渲染后的 codegraph.json 路径
  --action ACTION  兼容旧调用方式；省略 <命令> 时生效

示例:
  python codegraph.py init --config <render>/codegraph.json
  python codegraph.py sync --config <render>/codegraph.json
======================================================================
""")


def main():
    parser = argparse.ArgumentParser(description="Standalone codegraph tool", add_help=False)
    parser.add_argument("command", nargs="?", default=None,
                        choices=["init", "status", "files", "sync", "help"])
    parser.add_argument("--config", default=str(DEFAULT_CONFIG_FILE))
    parser.add_argument("--action", default="init",
                        choices=["init", "status", "files", "sync"])
    args = parser.parse_args()

    command = args.command or args.action
    if command == "help":
        print_help()
        return

    cfg = load_config(Path(args.config))
    codegraph(cfg, command)


if __name__ == "__main__":
    main()
