# -*- coding: utf-8 -*-
"""camera.capture：驱动目标相机抓帧并返回采集结果。

相机选择、分辨率/裁剪与图像编码等逻辑均由
``session_stage._capture_camera(command)`` 实现，本 Mixin 只做分发委托，并透传
该 helper 产出的结果字典（通常含图像数据/访问地址与相机实际位姿）。
"""

from __future__ import annotations


from typing import Any

from ..context import CommandContext
from ..host import StageHost


class CaptureMixin(StageHost):
    """相机抓帧 Mixin，提供 ``camera.capture`` 处理器。"""

    def _cmd_camera_capture(self, ctx: CommandContext) -> dict[str, Any] | None:
        """把完整 command 透传给 ``_capture_camera`` 执行实际抓帧并返回结果。"""
        command = ctx.command
        return self._capture_camera(command)
