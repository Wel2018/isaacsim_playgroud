# -*- coding: utf-8 -*-
"""camera.configure：配置目标相机的成像参数与/或世界位姿。

支持的字段（如分辨率、FOV、裁剪、prim 位姿等）由
``session_stage._configure_camera_target(target, params)`` 解释并写入 stage，
本 Mixin 仅做分发委托，透传其配置结果字典。
"""

from __future__ import annotations


from typing import Any

from ..context import CommandContext
from ..host import StageHost


class ConfigureMixin(StageHost):
    """相机参数/位姿配置 Mixin，提供 ``camera.configure`` 处理器。"""

    def _cmd_camera_configure(self, ctx: CommandContext) -> dict[str, Any] | None:
        """以 target 与 params 调用 ``_configure_camera_target`` 并透传配置结果。"""
        target = ctx.target
        params = ctx.params
        return self._configure_camera_target(target, params)
