# -*- coding: utf-8 -*-
"""sensor.read：读取指定传感器的当前数据。

传感器类型、数据格式与采样逻辑由 ``session_stage._read_sensor(target, params)``
按会话配置中的传感器定义决定（如距离、碰撞或自定义脚本传感器），本 Mixin 仅做
分发委托并透传读数结果字典。
"""

from __future__ import annotations


from typing import Any

from ..context import CommandContext
from ..host import StageHost


class ReadMixin(StageHost):
    """传感器读数 Mixin，提供 ``sensor.read`` 处理器。"""

    def _cmd_sensor_read(self, ctx: CommandContext) -> dict[str, Any] | None:
        """以 target 与 params 调用 ``_read_sensor`` 并透传传感器读数。"""
        target = ctx.target
        params = ctx.params
        return self._read_sensor(target, params)
