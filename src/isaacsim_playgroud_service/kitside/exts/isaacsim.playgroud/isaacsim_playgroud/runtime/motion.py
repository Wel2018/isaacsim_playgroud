# -*- coding: utf-8 -*-
"""逐帧运动引擎：机械臂/夹爪补间、物体跟随夹持、物体补间与脚本落体推进。"""

from __future__ import annotations

from typing import Any

import numpy as np

from ..commands.constants import (
    ARM_GRASP_DISTANCE_M,
    ARM_MAX_JOINT_SPEED_RAD_S,
    ARM_MIN_MOTION_DURATION_S,
    ARM_MOTION_PEAK_FACTOR,
)
from .constants import (
    LOGGER,
    GRAVITY_MPS2,
    ARM_TOOL_DOWN_ROTATION,
)
from .usd_utils import (
    _quaternion_to_matrix,
    _gf_quat_to_array,
)
from .host import RuntimeHost


class MotionMixin(RuntimeHost):
    """运动推进 Mixin：维护并推进 ``_arm_motion`` / ``_gripper_motion`` / ``_motions`` / ``_falls``。"""

    def _clear_motions(self) -> None:
        """立即停止机械臂/夹爪/物体动画，保留当前已应用的位姿与夹持状态。"""
        self._arm_motion = None
        self._gripper_motion = None
        self._pending_gripper_close_at = None
        self._motions = []
        self._falls = []

    def _start_arm_motion(self, target_position: Any, duration: float, now: float) -> bool:
        """为工具中心目标位置生成 IK 解并启动关节空间插值动画。"""
        rig = self._arm_rig
        if rig is None or self._arm_q is None:
            return False
        target_world = np.asarray(target_position, dtype=np.float64).reshape(3)
        target_world, collision_notes = self._guard_arm_target(target_world)
        if collision_notes:
            LOGGER.warning(
                "会话 %s 机械臂目标 %s 触发碰撞保护（%s），调整后目标 %s",
                self._session_id,
                np.round(np.asarray(target_position, dtype=np.float64), 3).tolist(),
                "、".join(collision_notes),
                np.round(target_world, 3).tolist(),
            )
        target_in_base = target_world
        target_orientation = ARM_TOOL_DOWN_ROTATION
        stage = self._stage
        if stage is not None:
            try:
                from pxr import Usd, UsdGeom

                robot_prim = stage.GetPrimAtPath(rig["robot_path"])
                if robot_prim is not None and robot_prim.IsValid():
                    world = UsdGeom.Xformable(robot_prim).ComputeLocalToWorldTransform(
                        Usd.TimeCode.Default()
                    )
                    translation = world.ExtractTranslation()
                    rotation = _quaternion_to_matrix(
                        _gf_quat_to_array(world.ExtractRotationQuat())
                    )
                    offset = target_world - np.array(
                        [
                            float(translation[0]),
                            float(translation[1]),
                            float(translation[2]),
                        ],
                        dtype=np.float64,
                    )
                    target_in_base = rotation.T @ offset
                    target_orientation = rotation.T @ ARM_TOOL_DOWN_ROTATION
            except Exception:  # noqa: BLE001 - 机器人位于场景原点时直接使用世界坐标
                target_in_base = target_world
                target_orientation = ARM_TOOL_DOWN_ROTATION
        solution, position_error, orientation_error = self._solve_arm_ik(
            target_in_base, target_orientation
        )
        if solution is None:
            return False
        if position_error > 0.05 or orientation_error > 0.5:
            LOGGER.warning(
                "会话 %s 机械臂 IK 目标 %s 偏差较大：位置 %.3fm，姿态 %.2frad",
                self._session_id,
                np.round(target_world, 3).tolist(),
                position_error,
                orientation_error,
            )
        from_q = self._arm_q.copy()
        max_joint_delta = (
            float(np.max(np.abs(solution - from_q))) if solution.size else 0.0
        )
        speed_limited = (
            max_joint_delta * ARM_MOTION_PEAK_FACTOR / ARM_MAX_JOINT_SPEED_RAD_S
            if ARM_MAX_JOINT_SPEED_RAD_S > 0.0
            else 0.0
        )
        effective_duration = max(
            duration if duration > 0.0 else 1.0,
            speed_limited,
            ARM_MIN_MOTION_DURATION_S,
        )
        self._arm_motion = {
            "start": now,
            "duration": effective_duration,
            "from": from_q,
            "to": solution,
        }
        LOGGER.info(
            "会话 %s 机械臂运动至 %s（IK 位置偏差 %.3fm，姿态偏差 %.2frad，用时 %.2fs）",
            self._session_id,
            np.round(target_world, 3).tolist(),
            position_error,
            orientation_error,
            effective_duration,
        )
        return True

    def _start_arm_follow(
        self,
        object_from: Any,
        object_to: Any,
        duration: float,
        now: float,
    ) -> bool:
        """物体被夹持移动时，让工具中心保持相对偏移同步运动；未靠近物体则仅移动物体。"""
        tool_pose = self._arm_tool_pose()
        if tool_pose is None:
            return False
        source = np.asarray(object_from, dtype=np.float64).reshape(3)
        target = np.asarray(object_to, dtype=np.float64).reshape(3)
        if float(np.linalg.norm(target - source)) < 1e-4:
            return False
        offset = tool_pose[:3, 3] - source
        if float(np.linalg.norm(offset)) > ARM_GRASP_DISTANCE_M:
            return False
        return self._start_arm_motion(
            (target + offset).tolist(), duration if duration > 0.0 else 0.5, now
        )

    def _set_gripper_motion(self, value: float, duration: float, now: float) -> None:
        """按目标开合度（1=开，0=合）启动夹爪指关节动画。"""
        clamped = min(1.0, max(0.0, float(value)))
        self._gripper_motion = {
            "start": now,
            "duration": max(0.05, duration if duration > 0.0 else 0.3),
            "from": float(self._gripper_value),
            "to": clamped,
        }

    def _carry_grasped_object(self, previous_tool_pose: np.ndarray | None) -> None:
        """夹爪夹持物体移动时，让物体随工具中心位移同步移动。"""
        grasped = self._grasped_object
        if grasped is None or previous_tool_pose is None:
            return
        current_tool_pose = self._arm_tool_pose()
        if current_tool_pose is None:
            return
        delta = current_tool_pose[:3, 3] - previous_tool_pose[:3, 3]
        if float(np.linalg.norm(delta)) < 1e-9:
            return
        prim_path = str(grasped["prim_path"])
        position = self._prim_position(prim_path)
        if position is None:
            return
        moved = (np.asarray(position, dtype=np.float64) + delta).tolist()
        self._set_prim_pose(prim_path, moved, None)

    def _pin_grasped_object(self) -> None:
        """夹持期间把物体绝对定位到「当前工具中心 + 抓取时偏移」。

        与增量式的 ``_carry_grasped_object`` 不同，本方法每帧（含机械臂静止帧与
        命令间隙）执行，覆盖 PhysX 对动态刚体的重力积分，防止方块在两条命令之间
        掉回地面。释放夹持（``_grasped_object`` 被清空）后立即停止，交由落体逻辑。
        """
        grasped = self._grasped_object
        if grasped is None:
            return
        tool_pose = self._arm_tool_pose()
        if tool_pose is None:
            return
        prim_path = str(grasped["prim_path"])
        offset = np.asarray(grasped.get("offset", np.zeros(3)), dtype=np.float64).reshape(3)
        target = tool_pose[:3, 3] + offset
        self._set_prim_pose(prim_path, target.tolist(), None)

    def _advance_arm_motion(self, now: float) -> None:
        """推进机械臂关节与夹爪动画，并在有变化时刷新连杆位姿。"""
        if self._arm_rig is None or self._arm_q is None:
            return
        previous_tool_pose = (
            self._arm_tool_pose() if self._grasped_object is not None else None
        )
        changed = False
        if self._arm_motion is not None:
            motion = self._arm_motion
            start_at = float(motion["start"])
            if now >= start_at:
                duration = max(1e-3, float(motion["duration"]))
                t = min(1.0, (now - start_at) / duration)
                eased = t * t * t * (t * (t * 6.0 - 15.0) + 10.0)
                self._arm_q = motion["from"] + (motion["to"] - motion["from"]) * eased
                if t >= 1.0:
                    self._arm_q = motion["to"].copy()
                    self._arm_motion = None
                changed = True
        if self._gripper_motion is not None:
            motion = self._gripper_motion
            start_at = float(motion["start"])
            if now >= start_at:
                duration = max(1e-3, float(motion["duration"]))
                t = min(1.0, (now - start_at) / duration)
                eased = t * t * (3.0 - 2.0 * t)
                self._gripper_value = float(
                    motion["from"] + (motion["to"] - motion["from"]) * eased
                )
                if t >= 1.0:
                    self._gripper_value = float(motion["to"])
                    self._gripper_motion = None
                changed = True
        if changed:
            self._apply_arm_pose()
            self._carry_grasped_object(previous_tool_pose)

    def _advance_motions(self, now: float, dt: float) -> None:
        # 恶作剧「快速松开再闭合」的二段闭合：在预定仿真时刻启动闭合补间。
        if (
            self._pending_gripper_close_at is not None
            and now >= self._pending_gripper_close_at
            and self._gripper_motion is None
        ):
            self._pending_gripper_close_at = None
            # 打滑定时闭合只是空手动作：此时物体已脱手并交由脚本落体接管，
            # 绝不重新建立夹持；仅在闭合扫掠会穿过近邻物体时中止闭合以防穿模。
            pending_tool_pose = self._arm_tool_pose()
            pending_blocker = (
                self._find_close_blocker(pending_tool_pose, 0.0)
                if pending_tool_pose is not None
                else None
            )
            if pending_blocker is not None:
                LOGGER.warning(
                    "会话 %s 打滑后自动闭合被碰撞保护中止（close_sweep_blocked_by:%s），保持开合度 %.2f",
                    self._session_id,
                    pending_blocker.get("id") or pending_blocker["prim_path"],
                    float(self._gripper_value),
                )
            else:
                self._set_gripper_motion(0.0, 0.12, now)
        self._advance_arm_motion(now)
        # 夹持期间无条件钉住物体：即使机械臂动画已结束或处于两条命令之间的间隙，
        # 也要每帧把物体固定在工具中心 + 抓取偏移，避免动态刚体被 PhysX 重力拉回地面。
        self._pin_grasped_object()
        if self._motions:
            remaining: list[dict[str, Any]] = []
            for motion in self._motions:
                start_at = float(motion["start"])
                if now < start_at:
                    remaining.append(motion)
                    continue
                duration = max(1e-3, float(motion["duration"]))
                t = min(1.0, (now - start_at) / duration)
                eased = t * t * (3.0 - 2.0 * t)
                source = motion["from"]
                target = motion["to"]
                position = [
                    source[i] + (target[i] - source[i]) * eased for i in range(3)
                ]
                self._set_prim_pose(motion["prim_path"], position, motion.get("quat"))
                if t < 1.0:
                    remaining.append(motion)
            self._motions = remaining
        if self._falls:
            still_falling: list[dict[str, Any]] = []
            for fall in self._falls:
                position = list(fall["position"])
                velocity = fall.get("velocity")
                floor_z = float(fall["floor"])
                if isinstance(velocity, (list, tuple)):
                    # 3D 速度：滑落/随机扰动时带水平初速度，重力只作用于 Z。
                    vx = float(velocity[0]) if len(velocity) > 0 else 0.0
                    vy = float(velocity[1]) if len(velocity) > 1 else 0.0
                    vz = (float(velocity[2]) if len(velocity) > 2 else 0.0) - GRAVITY_MPS2 * dt
                    position[0] = float(position[0]) + vx * dt
                    position[1] = float(position[1]) + vy * dt
                    position[2] = float(position[2]) + vz * dt
                    if position[2] <= floor_z:
                        position[2] = floor_z
                        self._set_prim_pose(fall["prim_path"], position, fall.get("quat"))
                        restitution = float(fall.get("restitution") or 0.0)
                        if restitution > 0.0 and abs(vz) > 0.25:
                            # 可选的一次简单弹跳（挑战场景默认 restitution=0 落地即停）。
                            fall["position"] = position
                            fall["velocity"] = [vx * 0.4, vy * 0.4, -vz * restitution]
                            still_falling.append(fall)
                        continue
                    fall["position"] = position
                    fall["velocity"] = [vx, vy, vz]
                    self._set_prim_pose(fall["prim_path"], position, fall.get("quat"))
                    still_falling.append(fall)
                    continue
                # 兼容旧的标量 Z 速度落体（张开夹爪释放等路径）。
                fall["velocity"] = float(velocity) - GRAVITY_MPS2 * dt
                position[2] = float(position[2]) + float(fall["velocity"]) * dt
                if position[2] <= floor_z:
                    position[2] = floor_z
                    self._set_prim_pose(fall["prim_path"], position, fall.get("quat"))
                    continue
                fall["position"] = position
                self._set_prim_pose(fall["prim_path"], position, fall.get("quat"))
                still_falling.append(fall)
            self._falls = still_falling
