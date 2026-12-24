# -*- coding: utf-8 -*-
"""相机域命令聚合：组装 ``camera.capture``（抓帧）与
``camera.configure``（成像参数/位姿配置）两个处理器 Mixin。

实际的相机渲染与 stage 写入逻辑在 ``session_stage`` 的对应 helper 中。
"""

from __future__ import annotations

from .capture import CaptureMixin
from .configure import ConfigureMixin


class CameraCommandsMixin(CaptureMixin, ConfigureMixin):
    """相机域的命令组合 Mixin，供包级 ``AllCommandsMixin`` 多继承组装。"""
