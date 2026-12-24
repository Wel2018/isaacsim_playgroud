# -*- coding: utf-8 -*-
"""场景物体域命令聚合：组装以下 5 个处理器 Mixin。

- ``object.move_by``：相对位移（预处理后显式委托 ``object.move``）；
- ``object.move``：绝对位姿移动，支持夹持搬运、补间跟随与瞬时写位姿；
- ``object.drop``：释放/掉落，支持打滑、随机落点偏移与脚本落体；
- ``object.reset_pose``：恢复会话初始位姿并清除关联运动状态；
- ``object.get_pose``：查询物体当前世界位姿。

各命令的参数、返回与异常见对应模块的 docstring。
"""

from __future__ import annotations

from .move_by import MoveByMixin
from .move import MoveMixin
from .drop import DropMixin
from .reset_pose import ResetPoseMixin
from .get_pose import GetPoseMixin


class ObjectCommandsMixin(MoveByMixin, MoveMixin, DropMixin, ResetPoseMixin, GetPoseMixin):
    """场景物体域的命令组合 Mixin，供包级 ``AllCommandsMixin`` 多继承组装。"""
