# -*- coding: utf-8 -*-
"""arm.move_joints：直接在关节空间把机械臂运动到给定关节角数组。

``joints`` 可放在 command 顶层或 ``params`` 中，必须是非空数组且长度与机械臂关节数
一致，目标角会按运动学模型中每个关节的 lower/upper 限位裁剪。未显式给出正的
``duration`` 时，按「最大关节角差 × 峰值系数 / max_speed_rad_s」估算时长
（速度缺省 ``ARM_MAX_JOINT_SPEED_RAD_S``、下限 0.05 rad/s），且不短于
``ARM_MIN_MOTION_DURATION_S``。处理器只写入 ``self._arm_motion`` 补间状态即返回
``None``，由主循环逐帧插值；``result_extra`` 回写裁剪后的关节角与实际时长。
"""

from __future__ import annotations

import logging
import numpy as np
from ..constants import ARM_MAX_JOINT_SPEED_RAD_S
from ..constants import ARM_MIN_MOTION_DURATION_S
from ..constants import ARM_MOTION_PEAK_FACTOR
from ..errors import CommandError
from typing import Any

from ..context import CommandContext
from ..host import StageHost

LOGGER = logging.getLogger("pplx_tool.session_stage")


class MoveJointsMixin(StageHost):
    """关节空间目标角运动 Mixin，提供 ``arm.move_joints`` 处理器。"""

    def _cmd_arm_move_joints(self, ctx: CommandContext) -> dict[str, Any] | None:
        """校验并裁剪目标关节角、估算时长后写入 ``self._arm_motion`` 补间。

        机械臂未绑定、joints 非法或长度不匹配时分别抛 ``arm_not_available`` /
        ``invalid_joints`` / ``joints_length_mismatch``；运动启动后返回 ``None``。
        """
        command = ctx.command
        job = ctx.job
        params = ctx.params
        duration = ctx.duration
        now = ctx.now
        rig = self._arm_rig
        if rig is None or self._arm_q is None:
            raise CommandError(
                "arm_not_available", "机械臂运动学尚未绑定，无法执行 arm.move_joints"
            )
        joints_raw = command.get("joints")
        if joints_raw is None:
            joints_raw = params.get("joints")
        if not isinstance(joints_raw, (list, tuple)) or not joints_raw:
            raise CommandError(
                "invalid_joints", "arm.move_joints 需要非空 joints 数组"
            )
        if len(joints_raw) != int(self._arm_q.size):
            raise CommandError(
                "joints_length_mismatch",
                f"joints 长度 {len(joints_raw)} 与机械臂关节数 {int(self._arm_q.size)} 不一致",
            )
        chain = rig["chain_joints"]
        lower = np.array(
            [min(float(j["lower"]), float(j["upper"])) for j in chain],
            dtype=np.float64,
        )
        upper = np.array(
            [max(float(j["lower"]), float(j["upper"])) for j in chain],
            dtype=np.float64,
        )
        target_q = np.clip(
            np.asarray([float(item) for item in joints_raw], dtype=np.float64),
            lower,
            upper,
        )
        raw_speed = command.get("max_speed_rad_s")
        if raw_speed is None:
            raw_speed = params.get("max_speed_rad_s")
        max_speed = self._number(
            raw_speed, ARM_MAX_JOINT_SPEED_RAD_S, minimum=0.05
        )
        max_delta = (
            float(np.max(np.abs(target_q - self._arm_q))) if target_q.size else 0.0
        )
        effective_duration = max(
            duration if duration > 0.0 else 0.0,
            max_delta * ARM_MOTION_PEAK_FACTOR / max_speed,
            ARM_MIN_MOTION_DURATION_S,
        )
        self._arm_motion = {
            "start": now,
            "duration": effective_duration,
            "from": self._arm_q.copy(),
            "to": target_q,
        }
        if job is not None:
            job["result_extra"]["joints"] = [float(v) for v in target_q]
            job["result_extra"]["duration"] = effective_duration
        LOGGER.info(
            "会话 %s 关节空间运动至 %s（用时 %.2fs）",
            self._session_id,
            np.round(target_q, 3).tolist(),
            effective_duration,
        )
        return None
