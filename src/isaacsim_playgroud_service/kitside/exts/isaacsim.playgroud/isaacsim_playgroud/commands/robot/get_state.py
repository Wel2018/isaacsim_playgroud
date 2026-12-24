# -*- coding: utf-8 -*-
"""robot.get_state：查询机器人本体的实时状态快照。

返回字段：``joints`` 当前关节角列表（运动学未绑定时为空数组）、``gripper`` 夹爪
开合度、``grasped`` 当前夹持物体 id（无夹持为 None）、``tool_pose`` 工具坐标系
（TCP）的世界位姿字典。纯读取命令，不产生运动或仿真状态变更。
"""

from __future__ import annotations


from typing import Any

from ..context import CommandContext
from ..host import StageHost


class GetStateMixin(StageHost):
    """机器人本体状态查询 Mixin，提供 ``robot.get_state`` 处理器。"""

    def _cmd_robot_get_state(self, ctx: CommandContext) -> dict[str, Any] | None:
        """组装关节角、夹爪开度、夹持物与 TCP 世界位姿的实时快照并返回。"""
        target = ctx.target
        return {
            "target": target,
            "joints": [float(v) for v in self._arm_q.tolist()]
            if self._arm_q is not None
            else [],
            "gripper": float(self._gripper_value),
            "grasped": self._grasped_id(),
            "tool_pose": self._tool_world_pose_dict(),
        }
