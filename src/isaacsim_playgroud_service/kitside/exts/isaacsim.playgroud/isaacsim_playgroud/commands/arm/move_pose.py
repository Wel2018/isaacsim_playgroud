# -*- coding: utf-8 -*-
"""arm.move_pose：控制机械臂末端（工具中心点）运动到指定世界位姿。

目标位置取 ``position``（[x, y, z] 米，缺省零向量），姿态取 ``orientation``
（[w, x, y, z] 四元数，缺省单位四元数）；``duration`` 大于 0 时作为期望运动时长，
否则由规划通道自行估算。命令只启动 IK 规划与运动补间并返回 ``None``，后续由
``session_stage._advance_motions`` 逐帧推进；规划失败由 ``_execute_arm_plan``
抛出对应的 ``CommandError``。
"""

from __future__ import annotations


from typing import Any

from ..context import CommandContext
from ..host import StageHost


class MovePoseMixin(StageHost):
    """末端执行器绝对位姿运动 Mixin，提供 ``arm.move_pose`` 处理器。"""

    def _cmd_arm_move_pose(self, ctx: CommandContext) -> dict[str, Any] | None:
        """取 ctx 中的目标位姿并转交 ``_execute_arm_plan`` 执行 IK 规划与补间。

        返回 ``None`` 表示运动已启动、由主循环推进；规划失败时 helper 会抛
        :class:`CommandError`。
        """
        job = ctx.job
        target = ctx.target
        prim_path = ctx.prim_path
        position = ctx.position
        orientation = ctx.orientation
        duration = ctx.duration
        now = ctx.now
        return self._execute_arm_plan(
            target, prim_path, position, orientation, duration, now, job
        )
