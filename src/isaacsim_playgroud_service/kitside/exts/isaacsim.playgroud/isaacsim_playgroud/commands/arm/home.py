# -*- coding: utf-8 -*-
"""arm.home：机械臂回零位、回命名位姿或回指定笛卡尔位置。

目标来源按优先级：

1. 命令带 ``position``：笛卡尔目标，经 ``_start_arm_motion`` 做 IK 与动画，
   IK 失败抛 ``ik_failed``；
2. ``pose="home"``（默认）：关节角全部归零，按时长/关节最大速度估算补间时长并
   写入 ``self._arm_motion``；
3. 其他 ``pose`` 名称：从机器人配置的命名/抓取位姿表查找
   （``_find_robot_grasp_pose``），未知名抛 ``unknown_pose``，其位置走笛卡尔
   IK，失败抛 ``ik_failed``。

``result_extra`` 记录 ``pose`` 名称，笛卡尔模式另记 ``target_position``。
"""

from __future__ import annotations

import logging
import numpy as np
from ..constants import ARM_MAX_JOINT_SPEED_RAD_S
from ..constants import ARM_MIN_MOTION_DURATION_S
from ..constants import ARM_MOTION_PEAK_FACTOR
from ..errors import CommandError
from ..parsing import vector_values as _vector
from typing import Any

from ..context import CommandContext
from ..host import StageHost

LOGGER = logging.getLogger("pplx_tool.session_stage")


class HomeMixin(StageHost):
    """回零 / 回命名位姿 / 回笛卡尔位置 Mixin，提供 ``arm.home`` 处理器。"""

    def _cmd_arm_home(self, ctx: CommandContext) -> dict[str, Any] | None:
        """按 position → 命名 pose → 默认零位的优先级选择回位路径并启动运动。

        机械臂未绑定抛 ``arm_not_available``，命名位姿不存在抛 ``unknown_pose``，
        IK 求解失败抛 ``ik_failed``；运动启动后返回 ``None``。
        """
        command = ctx.command
        job = ctx.job
        target = ctx.target
        params = ctx.params
        duration = ctx.duration
        now = ctx.now
        rig = self._arm_rig
        if rig is None or self._arm_q is None:
            raise CommandError(
                "arm_not_available", "机械臂运动学尚未绑定，无法执行 arm.home"
            )
        pose_name = (
            str(command.get("pose") or params.get("pose") or "home").strip() or "home"
        )
        position_override = command.get("position")
        if position_override is None:
            position_override = params.get("position")
        target_position: list[float] | None = None
        if position_override is not None:
            target_position = _vector(position_override, 3, (0.0, 0.0, 0.0))
            if not self._start_arm_motion(target_position, duration, now):
                raise CommandError(
                    "ik_failed", f"机械臂回位 IK 求解失败：{target_position}"
                )
        elif pose_name == "home":
            target_q = np.zeros(int(self._arm_q.size), dtype=np.float64)
            max_delta = float(np.max(np.abs(target_q - self._arm_q)))
            effective_duration = max(
                duration if duration > 0.0 else 0.0,
                max_delta * ARM_MOTION_PEAK_FACTOR / ARM_MAX_JOINT_SPEED_RAD_S,
                ARM_MIN_MOTION_DURATION_S,
            )
            self._arm_motion = {
                "start": now,
                "duration": effective_duration,
                "from": self._arm_q.copy(),
                "to": target_q,
            }
            LOGGER.info(
                "会话 %s 机械臂回零（用时 %.2fs）",
                self._session_id,
                effective_duration,
            )
        else:
            config_pose = self._find_robot_grasp_pose(target, pose_name)
            if config_pose is None:
                raise CommandError("unknown_pose", f"未知命名位姿：{pose_name}")
            target_position = [
                float(v)
                for v in _vector(config_pose.get("position"), 3, (0.0, 0.0, 0.0))
            ]
            if not self._start_arm_motion(target_position, duration, now):
                raise CommandError(
                    "ik_failed", f"机械臂回位 IK 求解失败：{pose_name}"
                )
        if job is not None:
            job["result_extra"]["pose"] = pose_name
            if target_position is not None:
                job["result_extra"]["target_position"] = target_position
        return None
