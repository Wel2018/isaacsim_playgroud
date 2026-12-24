# -*- coding: utf-8 -*-
"""机器人本体状态域命令聚合：目前仅组装 ``robot.get_state`` 处理器 Mixin。

该命令返回关节角、夹爪开度、当前夹持物与 TCP 世界位姿的实时快照。
"""

from __future__ import annotations

from .get_state import GetStateMixin


class RobotCommandsMixin(GetStateMixin):
    """机器人本体状态域的命令组合 Mixin，供包级 ``AllCommandsMixin`` 多继承组装。"""
