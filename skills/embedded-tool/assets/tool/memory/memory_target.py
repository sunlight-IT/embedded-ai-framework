"""兼容入口：实现已合并到 ``memory.py``，本模块名指向同一模块对象。

保留此文件是为了不破坏既有的 ``import`` 与 ``mock.patch.object`` 调用；
它不是第二份实现。
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import memory as _impl

sys.modules[__name__] = _impl
