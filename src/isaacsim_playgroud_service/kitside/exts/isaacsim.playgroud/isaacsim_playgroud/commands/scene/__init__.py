# -*- coding: utf-8 -*-
"""场景整体状态域命令聚合：目前仅组装 ``scene.get_state`` 处理器 Mixin。

该命令汇总机器人/物体/相机的实时位姿清单，并返回仿真暂停标志、时钟与相位。
"""

from __future__ import annotations

from .get_state import GetStateMixin


class SceneCommandsMixin(GetStateMixin):
    """场景整体状态域的命令组合 Mixin，供包级 ``AllCommandsMixin`` 多继承组装。"""
