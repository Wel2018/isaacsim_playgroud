# -*- coding: utf-8 -*-
"""机械臂与夹爪域命令聚合：组装以下 7 个处理器 Mixin。

- ``arm.move_pose``：末端到绝对世界位姿；
- ``arm.move_by`` / ``arm.approach_object``：末端相对位移 / 移动到物体上方悬停点
  （两者共用 :class:`~isaacsim_playgroud.commands.arm.move_by.MoveByMixin` 的方法体）；
- ``arm.move_joints``：关节空间目标角运动；
- ``arm.home``：回零 / 回命名位姿 / 回笛卡尔位置；
- ``arm.stop``：停止全部运动并返回停止瞬间快照；
- ``arm.set_gripper``：夹爪开合与闭合防穿模安全中止。

各命令的参数、返回与异常见对应模块的 docstring。
"""

from __future__ import annotations

from .move_pose import MovePoseMixin
from .move_by import MoveByMixin
from .approach_object import ApproachObjectMixin
from .move_joints import MoveJointsMixin
from .home import HomeMixin
from .stop import StopMixin
from .set_gripper import SetGripperMixin


class ArmCommandsMixin(MovePoseMixin, MoveByMixin, ApproachObjectMixin, MoveJointsMixin, HomeMixin, StopMixin, SetGripperMixin):
    """机械臂与夹爪域的命令组合 Mixin，供包级 ``AllCommandsMixin`` 多继承组装。"""
