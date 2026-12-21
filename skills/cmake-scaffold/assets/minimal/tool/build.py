#!/usr/bin/env python3
"""Configure and build this template project with CMake presets."""

from __future__ import annotations

import argparse
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
OBJ = ROOT / "obj"


def main() -> int:
    parser = argparse.ArgumentParser(description="Build the template firmware")
    parser.add_argument("--mode", default="Debug", choices=["Debug", "Release"])
    args = parser.parse_args()

    configure = subprocess.run(["cmake", "--preset", args.mode], cwd=OBJ)
    if configure.returncode != 0:
        return configure.returncode
    build = subprocess.run(["cmake", "--build", "--preset", args.mode], cwd=OBJ)
    return build.returncode


if __name__ == "__main__":
    sys.exit(main())
