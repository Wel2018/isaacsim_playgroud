# -*- coding: utf-8 -*-
"""object.drop：释放/掉落物体，支持打滑、随机落点偏移与脚本落体等挑战场景。

常规释放：以命令 ``position``（全零时回退物体当前位置）为落点 base，把物体先放到
``base.z + height`` 的释放高度；若物体正被夹持则清空夹持登记并张开夹爪，夹爪在
``ARM_GRASP_DISTANCE_M`` 内贴近物体时也会张爪；``duration > 0`` 且非夹持状态下
机械臂跟随下落轨迹。

可选参数（``params``）：

- ``slip=true``：在当前位置直接脱手，夹爪 0.10s 快开、0.22s 后再闭合，并按
  ``slip_speed_xy`` / ``slip_speed_min`` 生成随机水平初速度（``slip_vz`` 为垂直
  分量），强制走脚本落体；
- ``random_offset_xy``：给数值 r 时在落点叠加 [0, r) 的随机极坐标偏移，也可直接
  给 [dx, dy]；
- ``scripted_fall=true``：即使 prim 带 RigidBodyAPI 也使用确定性脚本自由落体；
- ``restitution``：脚本落体落地弹性系数。

无 RigidBodyAPI、slip 或 scripted_fall 时登记到 ``self._falls`` 由帧循环推进；
否则交给 PhysX 刚体仿真。``result_extra`` 记录 released/slip/slip_velocity/
random_offset/floor_z。
"""

from __future__ import annotations

import logging
import math
import random
import numpy as np
from ..constants import ARM_GRASP_DISTANCE_M
from typing import Any

from ..context import CommandContext
from ..host import StageHost

LOGGER = logging.getLogger("pplx_tool.session_stage")


class DropMixin(StageHost):
    """物体释放/掉落 Mixin，提供 ``object.drop`` 处理器（打滑、随机偏移、脚本落体）。"""

    def _cmd_object_drop(self, ctx: CommandContext) -> dict[str, Any] | None:
        """按 slip/offset/刚体情况布置释放高度、张爪并决定脚本落体或 PhysX 掉落。

        prim 不存在时由 ``_require_prim`` 抛错；掉落状态登记到 ``self._falls``
        或交由物理引擎，处理器本身返回 ``None``，详情写入 ``job["result_extra"]``。
        """
        job = ctx.job
        target = ctx.target
        params = ctx.params
        prim_path = ctx.prim_path
        position = ctx.position
        orientation = ctx.orientation
        duration = ctx.duration
        height = ctx.height
        now = ctx.now
        self._require_prim(prim_path, target)
        current = self._prim_position(prim_path) or [0.0, 0.0, 0.0]
        # 挑战场景参数：
        #   slip=true            运输途中夹爪快速松开再闭合，物体带随机水平速度滑落
        #   random_offset_xy=r   落点在 XY 上叠加 [0,r) 随机极坐标偏移（故意没对齐）
        #   scripted_fall=true   即使 prim 带 RigidBodyAPI 也走确定性脚本落体
        slip = bool(params.get("slip"))
        random_offset = [0.0, 0.0]
        raw_offset = params.get("random_offset_xy", params.get("random_xy"))
        if raw_offset is not None:
            if isinstance(raw_offset, (list, tuple)) and len(raw_offset) >= 2:
                random_offset = [float(raw_offset[0]), float(raw_offset[1])]
            else:
                radius = max(0.0, float(raw_offset))
                angle = random.uniform(0.0, math.tau)
                distance = random.uniform(0.0, radius)
                random_offset = [
                    math.cos(angle) * distance,
                    math.sin(angle) * distance,
                ]
        slip_velocity: list[float] | None = None
        if slip:
            # 打滑发生在物体当前被夹持位置：直接脱手，不做目标位姿插值。
            base = list(current)
            drop_start = list(current)
            grasped_for_half = self._grasped_object
            half = (
                float(grasped_for_half.get("half") or 0.025)
                if grasped_for_half is not None
                else 0.025
            )
            floor_z = self._support_floor(prim_path, current, half)
        else:
            base = position if any(abs(v) > 1e-9 for v in position) else current
            base = [
                float(base[0]) + random_offset[0],
                float(base[1]) + random_offset[1],
                float(base[2]),
            ]
            drop_start = [base[0], base[1], base[2] + height]
            floor_z = float(base[2])
        grasped = self._grasped_object
        holding = grasped is not None and str(grasped.get("prim_path")) == prim_path
        if holding:
            self._grasped_object = None
        self._set_prim_pose(prim_path, drop_start, orientation)
        tool_pose = self._arm_tool_pose()
        near = (
            tool_pose is not None
            and self._arm_rig is not None
            and self._arm_rig.get("gripper_joints")
            and float(np.linalg.norm(tool_pose[:3, 3] - np.asarray(current)))
            <= ARM_GRASP_DISTANCE_M
        )
        if slip:
            # 快速张开（0.10s），0.22s 后再快速闭合（0.12s），模拟运输途中意外打滑。
            self._set_gripper_motion(1.0, 0.1, now)
            self._pending_gripper_close_at = now + 0.22
            speed_max = max(0.0, float(params.get("slip_speed_xy", 0.12)))
            speed_min = max(0.0, float(params.get("slip_speed_min", min(0.04, speed_max))))
            speed = random.uniform(speed_min, max(speed_min, speed_max))
            angle = random.uniform(0.0, math.tau)
            slip_velocity = [
                math.cos(angle) * speed,
                math.sin(angle) * speed,
                float(params.get("slip_vz", 0.0)),
            ]
        elif holding or near:
            self._set_gripper_motion(1.0, duration if duration > 0.0 else 0.3, now)
            if duration > 0.0 and not holding:
                self._start_arm_follow(current, base, duration, now)
        has_rigid = False
        try:
            from pxr import UsdPhysics

            rigid_prim = (
                self._stage.GetPrimAtPath(prim_path) if self._stage is not None else None
            )
            has_rigid = bool(
                rigid_prim is not None
                and rigid_prim.IsValid()
                and rigid_prim.HasAPI(UsdPhysics.RigidBodyAPI)
            )
        except Exception as rigid_exc:  # noqa: BLE001 - 非物理场景走脚本自由落体
            LOGGER.warning(
                "会话 %s 检测 %s RigidBodyAPI 失败，按非刚体处理：%s",
                self._session_id,
                prim_path,
                rigid_exc,
            )
            has_rigid = False
        scripted_fall = bool(params.get("scripted_fall"))
        if slip or scripted_fall or not has_rigid:
            self._falls.append(
                {
                    "prim_path": prim_path,
                    "position": drop_start,
                    "velocity": slip_velocity if slip_velocity is not None else 0.0,
                    "floor": floor_z,
                    "quat": orientation,
                    "restitution": float(params.get("restitution", 0.0) or 0.0),
                }
            )
        if job is not None:
            job["result_extra"].update(
                {
                    "target": target,
                    "prim_path": prim_path,
                    "requested_position": position,
                    "orientation": orientation,
                    "released": bool(slip or holding or near),
                    "slip": slip,
                    "slip_velocity": slip_velocity,
                    "random_offset": random_offset if raw_offset is not None else None,
                    "floor_z": floor_z,
                }
            )
        LOGGER.info(
            "会话 %s 执行物体掉落：%s 起点 %s 高度 %.3fm（物理=%s, slip=%s, offset=%s）",
            self._session_id,
            prim_path,
            drop_start,
            height,
            has_rigid,
            slip,
            random_offset if raw_offset is not None else [0.0, 0.0],
        )
        return None
