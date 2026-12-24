# -*- coding: utf-8 -*-
"""命令参数解析的无状态小工具（向量定长归一化等）。

纯函数不依赖舞台控制器，命令 Mixin 直接 import 使用，避免处理器模块反向依赖
庞大的 ``SessionStageController``。
"""

from __future__ import annotations

from typing import Any


def vector_values(values: Any, length: int, default: tuple[float, ...]) -> list[float]:
    """把配置里的向量转成固定长度 float 列表；非法输入回退默认值。"""
    try:
        items = [float(value) for value in values]
    except (TypeError, ValueError):
        return list(default)
    if len(items) != length:
        return list(default)
    return items
