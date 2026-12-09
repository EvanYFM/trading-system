# -*- coding: utf-8 -*-
"""测试用的环境变量上下文管理器。

为什么不用 unittest.mock.patch.dict(os.environ, ...)：
它会快照整份环境并在退出时写回，而宿主注入的 CODEBUDDY_MCP_CONFIG
在连接器较多时会超过 Windows 单值 32767 字符上限，恢复阶段直接抛
ValueError。这里只保存/恢复本用例真正改动的键。
"""
import os
from contextlib import contextmanager


@contextmanager
def env_vars(**values):
    saved = {key: os.environ.get(key) for key in values}
    os.environ.update({key: str(value) for key, value in values.items()})
    try:
        yield
    finally:
        for key, original in saved.items():
            if original is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = original
