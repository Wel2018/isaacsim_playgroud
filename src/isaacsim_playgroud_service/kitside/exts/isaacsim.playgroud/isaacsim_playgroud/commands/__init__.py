# -*- coding: utf-8 -*-
"""命令处理器包。

结构：``commands/<域>/<动作>.py`` 每个命令一个 Mixin 文件 → 域 ``__init__.py``
聚合为域 Mixin → 本模块的 :class:`AllCommandsMixin` 组合全部域 Mixin 与分发器。
``SessionStageController(AllCommandsMixin)`` 即获得拆分后的完整命令执行能力。
"""

from __future__ import annotations

from .dispatcher import CommandDispatcherMixin
from .arm import ArmCommandsMixin
from .camera import CameraCommandsMixin
from .object import ObjectCommandsMixin
from .robot import RobotCommandsMixin
from .scene import SceneCommandsMixin
from .sensor import SensorCommandsMixin
from .world import WorldCommandsMixin
from .registry import COMMAND_HANDLERS


class AllCommandsMixin(CommandDispatcherMixin, ArmCommandsMixin, CameraCommandsMixin, ObjectCommandsMixin, RobotCommandsMixin, SceneCommandsMixin, SensorCommandsMixin, WorldCommandsMixin):
    """全部命令 Mixin 的组合根（含薄分发器）。"""


__all__ = ["AllCommandsMixin", "COMMAND_HANDLERS", "CommandDispatcherMixin"]
