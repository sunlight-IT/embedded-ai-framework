#!/usr/bin/env python3
"""pyOCD worker 兼容入口：实现已合并到 ``memory.py``。

本文件必须能被 ``backends.pyocd.pythonExecutable`` 选中的解释器直接运行，
因此只依赖标准库；memory.py 顶层对 pyelftools/pygdbmi 采用 try/except
惰性导入，缺包时仍可加载并进入 worker 主循环。
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import memory

if __name__ == "__main__":
    # 由 backends.pyocd.pythonExecutable 作为独立进程启动：进入 JSON Lines RPC 主循环
    raise SystemExit(memory.pyocdWorkerMain())
else:
    # 被 import 时（例如单元测试调用 memory_pyocd._dispatch）不能阻塞读 stdin，
    # 指向同一实现模块，保持与合并前一致的模块级接口。
    sys.modules[__name__] = memory
