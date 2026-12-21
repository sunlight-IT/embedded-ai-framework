#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
STM32H743 CMake Build Script
支持 Debug/Release 模式切换
路径配置从 build.json 读取，解决硬编码路径限制
"""

import argparse
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

# 脚本所在目录
SCRIPT_DIR = Path(__file__).parent.resolve()
DEFAULT_CONFIG_FILE = SCRIPT_DIR / "build.json"


def load_config(config_path: Path) -> dict:
    """加载 JSON 配置文件，文件不存在时报错退出。"""
    if not config_path.exists():
        print(f"[ERROR] Config file not found: {config_path}")
        print(f"  Please create {config_path.name} with project paths and settings.")
        print(f"  Refer to tool/build/build.json for the correct format.")
        sys.exit(1)

    with open(config_path, "r", encoding="utf-8") as f:
        return json.load(f)


def resolve_path(cfg: dict, key: str) -> Path:
    """从配置中解析单个路径（支持相对脚本目录的相对路径）。"""
    paths = cfg.get("paths", {})
    path_str = paths.get(key, "")
    if not path_str:
        print(f"[ERROR] Path '{key}' not found in config file")
        sys.exit(1)
    return (SCRIPT_DIR / path_str).resolve()


def resolve_paths(cfg: dict, key: str) -> list[Path]:
    """从配置中解析路径数组（支持相对脚本目录的相对路径）。"""
    paths = cfg.get("paths", {})
    path_list = paths.get(key, [])
    if not path_list:
        print(f"[ERROR] Path list '{key}' not found in config file")
        sys.exit(1)
    if isinstance(path_list, str):
        path_list = [path_list]
    return [(SCRIPT_DIR / p).resolve() for p in path_list]


def run_command(cmd: list[str], cwd: Path = None, check: bool = True, shell: bool = False) -> int:
    """运行 shell 命令并实时输出"""
    print(f"\n[CMD] {' '.join(cmd)}\n")

    # Windows 上执行 .cmd / .bat / .ps1 等脚本时需要 shell=True
    use_shell = shell
    if os.name == 'nt' and not shell:
        executable = shutil.which(cmd[0])
        if executable and executable.lower().endswith(('.cmd', '.bat', '.ps1')):
            use_shell = True

    result = subprocess.run(
        cmd,
        cwd=cwd or SCRIPT_DIR,
        check=False,
        shell=use_shell,
    )
    if check and result.returncode != 0:
        print(f"[ERROR] 命令执行失败，返回码: {result.returncode}")
        sys.exit(result.returncode)
    return result.returncode


def check_tool(tool: str) -> bool:
    """检查工具是否已安装"""
    if shutil.which(tool):
        return True
    print(f"[ERROR] 未找到工具: {tool}，请确保已安装并添加到 PATH")
    return False


def check_prerequisites():
    """检查必要的工具是否已安装"""
    tools = ["cmake", "arm-none-eabi-gcc"]
    missing = [t for t in tools if not check_tool(t)]
    if missing:
        print(f"[ERROR] 缺少必要工具: {', '.join(missing)}")
        sys.exit(1)
    print("[OK] 所有必要工具已就绪")


def configure(cfg: dict, mode: str):
    """运行 CMake 配置"""
    check_prerequisites()

    project_name = cfg.get("project_name", "STM32H743")
    project_root = resolve_path(cfg, "project_root")
    cmake_lists = resolve_path(cfg, "cmake_lists")

    if not cmake_lists.exists():
        print(f"[ERROR] CMakeLists.txt not found: {cmake_lists}")
        sys.exit(1)

    preset = mode.capitalize()
    print(f"\n{'='*60}")
    print(f"  配置项目: {project_name}")
    print(f"  项目路径: {project_root}")
    print(f"  构建模式: {preset}")
    print(f"{'='*60}")

    run_command(["cmake", "--preset", preset], cwd=project_root)
    print(f"\n[OK] 配置完成: build/{preset}/")


def build(cfg: dict, mode: str):
    """编译项目"""
    project_name = cfg.get("project_name", "STM32H743")
    project_root = resolve_path(cfg, "project_root")
    preset = mode.capitalize()

    print(f"\n{'='*60}")
    print(f"  编译项目: {project_name}")
    print(f"  构建模式: {preset}")
    print(f"{'='*60}")

    run_command(["cmake", "--build", "--preset", preset], cwd=project_root)
    print(f"\n[OK] 编译完成")


def clean(cfg: dict, mode: str = None):
    """清空构建目录"""
    build_dir = resolve_path(cfg, "build_dir")

    if mode:
        target_dir = build_dir / mode.capitalize()
        if target_dir.exists():
            print(f"\n[CMD] 删除目录: {target_dir}")
            shutil.rmtree(target_dir)
            print(f"[OK] 已清空: {target_dir}")
        else:
            print(f"[WARN] 目录不存在: {target_dir}")
    else:
        # 清空整个 build 目录
        if build_dir.exists():
            print(f"\n[CMD] 删除目录: {build_dir}")
            shutil.rmtree(build_dir)
            print(f"[OK] 已清空整个 build 目录")
        else:
            print(f"[WARN] build 目录不存在")


def rebuild(cfg: dict, mode: str):
    """完整重建：clean + configure + build"""
    clean(cfg, mode)
    configure(cfg, mode)
    build(cfg, mode)


def all_in_one(cfg: dict, mode: str):
    """一键配置并编译"""
    configure(cfg, mode)
    build(cfg, mode)


def print_help(cfg: dict = None):
    """打印自定义帮助信息"""
    project_name = cfg.get("project_name", "STM32H743") if cfg else "STM32H743"

    help_text = f"""
{'='*70}
  {project_name} 构建脚本
{'='*70}

用法: python build.py <命令> [选项]

命令:
  configure      运行 CMake 配置
  build          编译项目
  clean          清空构建目录
  rebuild        完整重建 (clean + configure + build)
  all            一键配置并编译 (configure + build)

选项:
  --mode MODE              构建模式: Debug 或 Release (默认: Debug)
  --config CONFIG          JSON 配置文件路径 (默认: tool/build/build.json)
  --help                   显示此帮助信息

示例:
  python build.py configure --mode Debug
  python build.py build --mode Release
  python build.py rebuild
  python build.py all --mode Release
  python build.py clean --mode Debug
  python build.py clean                    # 清空整个 build 目录

Debug vs Release 区别:
  - Debug:  -O0 (无优化), -g3 (完整调试信息), 适合开发调试
  - Release: -Os (按大小优化), -g0 (无调试信息), 适合生产烧录
{'='*70}
"""
    print(help_text)


def main():
    parser = argparse.ArgumentParser(
        description="STM32H743 CMake Build Script",
        add_help=False,
    )
    parser.add_argument(
        "command",
        choices=["configure", "build", "clean", "rebuild", "all", "help"],
        nargs="?",
        default="help",
        help="要执行的命令",
    )
    parser.add_argument(
        "--mode",
        choices=["Debug", "Release", "debug", "release"],
        default="Debug",
        help="构建模式 (默认: Debug)",
    )
    parser.add_argument(
        "--config",
        default=str(DEFAULT_CONFIG_FILE),
        help=f"JSON 配置文件路径 (默认: {DEFAULT_CONFIG_FILE.name})",
    )

    args = parser.parse_args()
    mode = args.mode.capitalize()

    # 加载配置文件
    cfg = load_config(Path(args.config))

    if args.command == "help":
        print_help(cfg)
        return

    command_map = {
        "configure": lambda: configure(cfg, mode),
        "build": lambda: build(cfg, mode),
        "clean": lambda: clean(cfg, mode if args.mode else None),
        "rebuild": lambda: rebuild(cfg, mode),
        "all": lambda: all_in_one(cfg, mode),
    }

    command_map[args.command]()


if __name__ == "__main__":
    main()