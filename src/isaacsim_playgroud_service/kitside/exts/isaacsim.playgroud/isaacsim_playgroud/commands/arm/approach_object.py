# -*- coding: utf-8 -*-
"""arm.approach_object：控制机械臂移动到目标物体上方的悬停接近位置。

当前与 ``arm.move_by`` 共用同一套实现（``MoveByMixin._cmd_arm_move_by`` 内部按
``ctx.kind == "arm.approach_object"`` 分流到物体上方悬停逻辑）。这里用类属性直接
引用函数而非继承 ``MoveByMixin``，避免域聚合多继承时产生 C3 MRO 冲突；保留独立
文件，便于后续该命令行为分化时直接替换为自己的方法体。
"""

from __future__ import annotations

from ..host import StageHost
from .move_by import MoveByMixin


class ApproachObjectMixin(StageHost):
    """arm.approach_object 复用 arm.move_by 的实现（组合式函数引用）。"""

    _cmd_arm_approach_object = MoveByMixin._cmd_arm_move_by
