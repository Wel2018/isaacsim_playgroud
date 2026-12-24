# -*- coding: utf-8 -*-
"""object.move：把场景物体移动到指定世界位姿（支持夹持搬运与独立补间）。

目标位置/姿态来自 ``position`` 与 ``orientation``。若该 prim 正是当前夹持物且
``duration > 0``，把目标位置减去夹持偏移（grasp offset）换算为工具目标，调用
``_start_arm_motion`` 驱动机械臂完成搬运（结果中 ``carried=True``）；否则
``duration > 0`` 时登记物体位姿补间 ``self._motions`` 并让机械臂末端跟随
（``_start_arm_follow``），``duration == 0`` 时立即调用 ``_set_prim_pose`` 写位姿。
``job["result_extra"]`` 记录 target、prim_path、目标位姿与 carried 标志。
"""

from __future__ import annotations

import logging
import numpy as np
from typing import Any

from ..context import CommandContext
from ..host import StageHost

LOGGER = logging.getLogger("pplx_tool.session_stage")


class MoveMixin(StageHost):
    """物体绝对位姿运动 Mixin，提供 ``object.move`` 处理器（夹持搬运/补间/瞬置三路径）。"""

    def _cmd_object_move(self, ctx: CommandContext) -> dict[str, Any] | None:
        """按是否被夹持与 duration 选择机械臂搬运、物体补间或立即写位姿。

        prim 不存在时由 ``_require_prim`` 抛错；运动/写位姿完成后返回 ``None``，
        细节（carried、目标位姿等）写入 ``job["result_extra"]``。
        """
        job = ctx.job
        target = ctx.target
        prim_path = ctx.prim_path
        position = ctx.position
        orientation = ctx.orientation
        duration = ctx.duration
        now = ctx.now
        self._require_prim(prim_path, target)
        start = self._prim_position(prim_path) or [0.0, 0.0, 0.0]
        grasped = self._grasped_object
        carried = False
        if (
            duration > 0.0
            and grasped is not None
            and str(grasped.get("prim_path")) == prim_path
        ):
            tool_target = np.asarray(position, dtype=np.float64) - np.asarray(
                grasped.get("offset", np.zeros(3, dtype=np.float64)),
                dtype=np.float64,
            )
            carried = self._start_arm_motion(tool_target.tolist(), duration, now)
        if carried:
            LOGGER.info(
                "会话 %s 夹持移动物体：%s -> %s",
                self._session_id,
                prim_path,
                position,
            )
        else:
            if duration > 0.0:
                self._motions.append(
                    {
                        "prim_path": prim_path,
                        "start": now,
                        "duration": duration,
                        "from": start,
                        "to": position,
                        "quat": orientation,
                    }
                )
                self._start_arm_follow(start, position, duration, now)
            else:
                self._set_prim_pose(prim_path, position, orientation)
            LOGGER.info(
                "会话 %s 执行物体移动：%s -> %s",
                self._session_id,
                prim_path,
                position,
            )
        if job is not None:
            job["result_extra"].update(
                {
                    "target": target,
                    "prim_path": prim_path,
                    "requested_position": position,
                    "orientation": orientation,
                    "carried": carried,
                }
            )
        return None
