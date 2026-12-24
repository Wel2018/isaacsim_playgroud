# -*- coding: utf-8 -*-
"""传感器域命令聚合：目前仅组装 ``sensor.read`` 处理器 Mixin。

传感器类型与读数格式由会话配置及 ``session_stage._read_sensor`` 决定。
"""

from __future__ import annotations

from .read import ReadMixin


class SensorCommandsMixin(ReadMixin):
    """传感器域的命令组合 Mixin，供包级 ``AllCommandsMixin`` 多继承组装。"""
