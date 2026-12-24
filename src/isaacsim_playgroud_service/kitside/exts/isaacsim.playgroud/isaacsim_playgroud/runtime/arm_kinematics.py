# -*- coding: utf-8 -*-
"""机械臂运动学：rig 绑定、FK/IK、关节限位保护、抓取位姿表与运动计划执行。"""

from __future__ import annotations

import math
from typing import Any

import numpy as np

from .constants import (
    LOGGER,
    ARM_IK_ORIENTATION_WEIGHT,
    ARM_IK_MAX_ITERATIONS,
    ARM_IK_STEP_LIMIT,
    ARM_IK_DAMPING,
    ARM_FINGER_TIP_BELOW_TOOL_M,
    ARM_FINGER_TOP_ABOVE_TOOL_M,
    ARM_FINGER_THICKNESS_Y_M,
    ARM_HAND_HALF_X_M,
    ARM_HAND_HALF_Y_M,
    ARM_HAND_BOTTOM_ABOVE_TOOL_M,
    ARM_FINGER_OPEN_HALF_GAP_M,
    ARM_FINGER_HALF_X_M,
    ARM_COLLISION_MARGIN_M,
)
from .usd_utils import (
    _joint_transform,
    _matrix_to_quaternion,
    _gf_quat_to_array,
    _gf_vec3_to_array,
    _prim_attr_value,
    _read_local_pose,
)
from .host import RuntimeHost


class ArmKinematicsMixin(RuntimeHost):
    """机械臂运动学 Mixin：USD 关节绑定、正逆解、碰撞/可达保护与计划下发。"""

    def _bind_arm_rig(self, stage: Any, robot_path: str) -> None:
        """解析机器人 USD 的 PhysicsJoint 运动学树，供无物理步进时的关节动画使用。"""
        if self._arm_rig is not None:
            return
        try:
            from pxr import Usd

            root_prim = stage.GetPrimAtPath(robot_path)
            if not root_prim.IsValid():
                return
            prefix = robot_path.rstrip("/") + "/"
            joint_type_map = {
                "PhysicsRevoluteJoint": "revolute",
                "PhysicsPrismaticJoint": "prismatic",
                "PhysicsFixedJoint": "fixed",
            }
            axis_map = {
                "X": np.array([1.0, 0.0, 0.0], dtype=np.float64),
                "Y": np.array([0.0, 1.0, 0.0], dtype=np.float64),
                "Z": np.array([0.0, 0.0, 1.0], dtype=np.float64),
            }
            children_by_parent: dict[str, list[dict[str, Any]]] = {}
            child_paths: set[str] = set()
            parent_paths: set[str] = set()
            for prim in Usd.PrimRange(root_prim):
                kind = joint_type_map.get(prim.GetTypeName())
                if kind is None:
                    continue
                body0_rel = prim.GetRelationship("physics:body0")
                body1_rel = prim.GetRelationship("physics:body1")
                if not body0_rel or not body1_rel:
                    continue
                targets0 = body0_rel.GetTargets()
                targets1 = body1_rel.GetTargets()
                if not targets0 or not targets1:
                    continue
                parent_path = str(targets0[0])
                child_path = str(targets1[0])
                if not parent_path.startswith(prefix) or not child_path.startswith(prefix):
                    continue
                if kind == "revolute":
                    lower_raw = _prim_attr_value(prim, "physics:lowerLimit")
                    upper_raw = _prim_attr_value(prim, "physics:upperLimit")
                    lower = math.radians(float(lower_raw)) if lower_raw is not None else -math.pi
                    upper = math.radians(float(upper_raw)) if upper_raw is not None else math.pi
                    if lower > upper:
                        lower, upper = upper, lower
                elif kind == "prismatic":
                    lower_raw = _prim_attr_value(prim, "physics:lowerLimit")
                    upper_raw = _prim_attr_value(prim, "physics:upperLimit")
                    lower = float(lower_raw) if lower_raw is not None else 0.0
                    upper = float(upper_raw) if upper_raw is not None else 0.04
                    if lower > upper:
                        lower, upper = upper, lower
                else:
                    lower = upper = 0.0
                axis_token = str(_prim_attr_value(prim, "physics:axis") or "X").upper()
                joint = {
                    "name": prim.GetName(),
                    "kind": kind,
                    "parent": parent_path,
                    "child": child_path,
                    "pos0": _gf_vec3_to_array(
                        _prim_attr_value(prim, "physics:localPos0"), (0.0, 0.0, 0.0)
                    ),
                    "rot0": _gf_quat_to_array(
                        _prim_attr_value(prim, "physics:localRot0")
                    ),
                    "pos1": _gf_vec3_to_array(
                        _prim_attr_value(prim, "physics:localPos1"), (0.0, 0.0, 0.0)
                    ),
                    "rot1": _gf_quat_to_array(
                        _prim_attr_value(prim, "physics:localRot1")
                    ),
                    "axis": axis_map.get(axis_token, axis_map["X"]),
                    "lower": lower,
                    "upper": upper,
                    "chain_index": -1,
                    "gripper_index": -1,
                }
                children_by_parent.setdefault(parent_path, []).append(joint)
                child_paths.add(child_path)
                parent_paths.add(parent_path)

            roots = sorted((child_paths - parent_paths) | (parent_paths - child_paths))
            if not roots:
                return
            root_link = next(
                (path for path in roots if path.endswith("panda_link0")), roots[0]
            )
            links = set(child_paths) | set(parent_paths) | {root_link}
            ordered_joints: list[dict[str, Any]] = []
            queue = list(children_by_parent.get(root_link, []))
            visited = {root_link}
            while queue:
                joint = queue.pop(0)
                if joint["child"] in visited:
                    continue
                visited.add(joint["child"])
                ordered_joints.append(joint)
                queue.extend(children_by_parent.get(joint["child"], []))
            if not ordered_joints:
                return

            tool_prim = None
            for prim in Usd.PrimRange(root_prim):
                if prim.GetName() in ("tool_center", "gripper_tip", "ee_link", "panda_hand_tcp"):
                    tool_prim = prim
                    break
            parent_joint_by_child = {joint["child"]: joint for joint in ordered_joints}
            tool_parent = ""
            tool_local = np.eye(4, dtype=np.float64)
            if tool_prim is not None:
                candidate_parent = str(tool_prim.GetParent().GetPath())
                if candidate_parent in links:
                    tool_parent = candidate_parent
                    tool_local = _read_local_pose(tool_prim)
            if not tool_parent:
                leaf_links = [path for path in visited if path not in children_by_parent]
                tool_parent = next(
                    (path for path in leaf_links if path.endswith("panda_hand")),
                    leaf_links[0] if leaf_links else root_link,
                )
            chain_children: set[str] = set()
            cursor = tool_parent
            guard = 0
            while (
                cursor != root_link
                and cursor in parent_joint_by_child
                and guard < 64
            ):
                chain_children.add(cursor)
                cursor = parent_joint_by_child[cursor]["parent"]
                guard += 1
            chain_joints: list[dict[str, Any]] = []
            gripper_joints: list[dict[str, Any]] = []
            for joint in ordered_joints:
                if joint["kind"] == "prismatic":
                    joint["gripper_index"] = len(gripper_joints)
                    gripper_joints.append(joint)
                elif joint["kind"] == "revolute" and joint["child"] in chain_children:
                    joint["chain_index"] = len(chain_joints)
                    chain_joints.append(joint)
            if not chain_joints:
                return

            usd_parent: dict[str, str] = {}
            for link_path in links:
                link_prim = stage.GetPrimAtPath(link_path)
                if link_prim.IsValid():
                    usd_parent[link_path] = str(link_prim.GetParent().GetPath())
            self._arm_rig = {
                "robot_path": robot_path,
                "root_link": root_link,
                "root_pose": _read_local_pose(stage.GetPrimAtPath(root_link)),
                "joints": ordered_joints,
                "links": sorted(links),
                "usd_parent": usd_parent,
                "tool_parent": tool_parent,
                "tool_local": tool_local,
                "chain_joints": chain_joints,
                "gripper_joints": gripper_joints,
            }
            self._arm_q = np.zeros(len(chain_joints), dtype=np.float64)
            self._arm_motion = None
            self._gripper_value = 0.0
            self._gripper_motion = None
            LOGGER.info(
                "会话 %s 机械臂运动学已绑定：%d 连杆，%d 旋转关节，%d 夹爪关节，工具父级 %s",
                self._session_id,
                len(links),
                len(chain_joints),
                len(gripper_joints),
                tool_parent,
            )
        except Exception as exc:  # noqa: BLE001 - 运动学解析失败时回退脚本位姿动画
            LOGGER.warning("会话 %s 机械臂运动学绑定失败：%s", self._session_id, exc)

    def _arm_fk_poses(
        self, rig: dict[str, Any], q: np.ndarray, gripper_value: float
    ) -> dict[str, np.ndarray]:
        """正运动学：由 7 轴角度与夹爪开合度计算全部连杆相对机器人根部的位姿。"""
        poses: dict[str, np.ndarray] = {rig["root_link"]: rig["root_pose"]}
        for joint in rig["joints"]:
            parent_pose = poses.get(joint["parent"])
            if parent_pose is None:
                continue
            displacement = 0.0
            if joint["kind"] == "revolute":
                index = int(joint["chain_index"])
                if 0 <= index < q.size:
                    displacement = float(q[index])
            elif joint["kind"] == "prismatic":
                lower = float(joint["lower"])
                upper = float(joint["upper"])
                displacement = lower + gripper_value * (upper - lower)
            poses[joint["child"]] = parent_pose @ _joint_transform(joint, displacement)
        return poses

    def _arm_tool_pose(self, q: np.ndarray | None = None) -> np.ndarray | None:
        """返回当前（或给定关节角）夹爪工具中心的相对机器人根部 4x4 位姿。"""
        rig = self._arm_rig
        if rig is None or self._arm_q is None:
            return None
        angles = self._arm_q if q is None else q
        poses = self._arm_fk_poses(rig, angles, self._gripper_value)
        tool_parent_pose = poses.get(rig["tool_parent"])
        if tool_parent_pose is None:
            return None
        return tool_parent_pose @ rig["tool_local"]

    def _tool_world_pose_dict(self) -> dict[str, Any] | None:
        tool_pose = self._arm_tool_pose()
        if tool_pose is None:
            return None
        rig = self._arm_rig
        world = (
            self._usd_world_matrix(str(rig.get("robot_path") or ""))
            if rig is not None
            else None
        )
        pose = world @ tool_pose if world is not None else tool_pose
        return {
            "position": [float(v) for v in pose[:3, 3]],
            "orientation": [float(v) for v in _matrix_to_quaternion(pose[:3, :3])],
        }

    def _apply_arm_pose(self) -> None:
        """把当前关节角通过正运动学写回各连杆的 USD 局部位姿。"""
        rig = self._arm_rig
        stage = self._stage
        if rig is None or stage is None or self._arm_q is None:
            return
        poses = self._arm_fk_poses(rig, self._arm_q, self._gripper_value)
        for link_path in rig["links"]:
            pose = poses.get(link_path)
            if pose is None:
                continue
            usd_parent = rig["usd_parent"].get(link_path, rig["robot_path"])
            local = pose
            if usd_parent != rig["robot_path"] and usd_parent in poses:
                parent_pose = poses[usd_parent]
                inverse_rotation = parent_pose[:3, :3].T
                inverse_translation = -inverse_rotation @ parent_pose[:3, 3]
                local = np.eye(4, dtype=np.float64)
                local[:3, :3] = inverse_rotation @ pose[:3, :3]
                local[:3, 3] = inverse_rotation @ pose[:3, 3] + inverse_translation
            self._set_prim_pose(
                link_path,
                local[:3, 3].tolist(),
                _matrix_to_quaternion(local[:3, :3]).tolist(),
            )

    def _solve_arm_ik(
        self, target_position: Any, target_orientation: np.ndarray
    ) -> tuple[np.ndarray | None, float, float]:
        """阻尼最小二乘 IK：求解使工具中心到达目标位置并保持朝下姿态的关节角。"""
        rig = self._arm_rig
        if rig is None or self._arm_q is None or not rig["chain_joints"]:
            return None, 0.0, 0.0
        chain = rig["chain_joints"]
        lower = np.array([float(j["lower"]) for j in chain], dtype=np.float64)
        upper = np.array([float(j["upper"]) for j in chain], dtype=np.float64)
        low = np.minimum(lower, upper) + 1e-3
        high = np.maximum(lower, upper) - 1e-3
        valid = high > low
        if not np.any(valid):
            return None, 0.0, 0.0
        low = np.where(valid, low, lower)
        high = np.where(valid, high, upper)
        q_current = np.clip(self._arm_q.copy(), low, high)
        target_position = np.asarray(target_position, dtype=np.float64).reshape(3)
        target_orientation = np.asarray(target_orientation, dtype=np.float64).reshape(3, 3)

        def residual(q: np.ndarray) -> np.ndarray:
            poses = self._arm_fk_poses(rig, q, self._gripper_value)
            tool_parent_pose = poses.get(rig["tool_parent"])
            if tool_parent_pose is None:
                return np.zeros(6, dtype=np.float64)
            pose = tool_parent_pose @ rig["tool_local"]
            position_error = target_position - pose[:3, 3]
            relative = target_orientation @ pose[:3, :3].T
            trace = float(np.clip((np.trace(relative) - 1.0) * 0.5, -1.0, 1.0))
            angle = math.acos(trace)
            if angle < 1e-8:
                orientation_error = np.zeros(3, dtype=np.float64)
            else:
                orientation_error = (
                    np.array(
                        [
                            relative[2, 1] - relative[1, 2],
                            relative[0, 2] - relative[2, 0],
                            relative[1, 0] - relative[0, 1],
                        ],
                        dtype=np.float64,
                    )
                    * (angle / (2.0 * math.sin(angle)))
                )
            return np.concatenate(
                [position_error, ARM_IK_ORIENTATION_WEIGHT * orientation_error]
            )

        def solve(seed: np.ndarray) -> tuple[np.ndarray, float, float]:
            q = np.clip(np.asarray(seed, dtype=np.float64).reshape(q_current.size), low, high)
            for _ in range(ARM_IK_MAX_ITERATIONS):
                error = residual(q)
                if (
                    float(np.linalg.norm(error[:3])) < 0.004
                    and float(np.linalg.norm(error[3:])) < 0.05
                ):
                    break
                jacobian = np.zeros((6, q.size), dtype=np.float64)
                for index in range(q.size):
                    step = 1e-5
                    probe = q.copy()
                    if probe[index] + step <= high[index]:
                        probe[index] += step
                        delta = step
                    else:
                        probe[index] -= step
                        delta = -step
                    jacobian[:, index] = (residual(probe) - error) / delta
                matrix = jacobian.T @ jacobian + (ARM_IK_DAMPING**2) * np.eye(q.size)
                try:
                    delta_q = -np.linalg.solve(matrix, jacobian.T @ error)
                except np.linalg.LinAlgError:
                    break
                max_step = float(np.max(np.abs(delta_q)))
                if max_step > ARM_IK_STEP_LIMIT:
                    delta_q *= ARM_IK_STEP_LIMIT / max_step
                q = np.clip(q + delta_q, low, high)
            final_error = residual(q)
            return (
                q,
                float(np.linalg.norm(final_error[:3])),
                float(np.linalg.norm(final_error[3:]) / ARM_IK_ORIENTATION_WEIGHT),
            )

        seeds: list[np.ndarray] = [q_current]
        if q_current.size == 7:
            seeds.extend(
                [
                    np.array([0.0, -0.5, 0.0, -2.0, 0.0, 1.8, 0.8]),
                    np.array([0.5, -0.3, 0.0, -2.2, 0.0, 1.9, 0.8]),
                    np.array(
                        [0.0, -math.pi / 4, 0.0, -3 * math.pi / 4, 0.0, math.pi / 2, math.pi / 4]
                    ),
                ]
            )
        else:
            seeds.append((low + high) * 0.5)
        best: tuple[float, np.ndarray, float, float] | None = None
        for index, seed in enumerate(seeds):
            solution, position_error, orientation_error = solve(seed)
            distance = float(np.linalg.norm(solution - q_current))
            score = position_error + 0.05 * orientation_error + 0.01 * distance
            if best is None or score < best[0]:
                best = (score, solution, position_error, orientation_error)
            if index == 0 and position_error < 0.006 and orientation_error < 0.04:
                break
        if best is None:
            return None, 0.0, 0.0
        return best[1], best[2], best[3]

    def _guard_arm_target(self, target: np.ndarray) -> tuple[np.ndarray, list[str]]:
        """目标位姿的简化碰撞检查：限制爪尖/手掌穿入地面或场景物体。"""
        adjusted = np.asarray(target, dtype=np.float64).reshape(3).copy()
        notes: list[str] = []
        min_z = ARM_FINGER_TIP_BELOW_TOOL_M + ARM_COLLISION_MARGIN_M
        if adjusted[2] < min_z:
            adjusted[2] = min_z
            notes.append("爪尖触地限制")
        grasped_path = (
            str(self._grasped_object["prim_path"]) if self._grasped_object else ""
        )
        gap_half = (
            max(0.0, min(1.0, float(self._gripper_value)))
            * ARM_FINGER_OPEN_HALF_GAP_M
        )
        for box in self._object_boxes():
            if box["prim_path"] == grasped_path:
                continue
            center = box["center"]
            half = float(box["half"])
            block_top = float(center[2]) + half
            block_bottom = float(center[2]) - half
            dx = abs(float(adjusted[0] - center[0]))
            dy = abs(float(adjusted[1] - center[1]))
            hand_clearance = (
                block_top + ARM_COLLISION_MARGIN_M - ARM_HAND_BOTTOM_ABOVE_TOOL_M
            )
            if (
                dx <= half + ARM_HAND_HALF_X_M
                and dy <= half + ARM_HAND_HALF_Y_M
                and adjusted[2] < hand_clearance
            ):
                adjusted[2] = hand_clearance
                notes.append(f"手掌接近 {box['id']}")
            in_x = dx <= half + ARM_FINGER_HALF_X_M
            block_y_low = float(center[1] - half) - float(adjusted[1])
            block_y_high = float(center[1] + half) - float(adjusted[1])
            left_overlap = min(-gap_half, block_y_high) > max(
                -gap_half - ARM_FINGER_THICKNESS_Y_M, block_y_low
            )
            right_overlap = min(
                gap_half + ARM_FINGER_THICKNESS_Y_M, block_y_high
            ) > max(gap_half, block_y_low)
            finger_top = float(adjusted[2]) + ARM_FINGER_TOP_ABOVE_TOOL_M
            finger_bottom = float(adjusted[2]) - ARM_FINGER_TIP_BELOW_TOOL_M
            vertical_overlap = min(finger_top, block_top) > max(
                finger_bottom, block_bottom
            )
            if in_x and (left_overlap or right_overlap) and vertical_overlap:
                finger_clearance = (
                    block_top + ARM_FINGER_TIP_BELOW_TOOL_M + ARM_COLLISION_MARGIN_M
                )
                if adjusted[2] < finger_clearance:
                    adjusted[2] = finger_clearance
                    notes.append(f"手指接近 {box['id']}")
        return adjusted, notes

    def _find_robot_grasp_pose(self, target: str, pose_name: str) -> dict[str, Any] | None:
        robots = [
            item for item in (self._config or {}).get("robots") or [] if isinstance(item, dict)
        ]
        selected: dict[str, Any] | None = None
        if target:
            for item in robots:
                if str(item.get("id") or "") == target or str(item.get("prim_path") or "") == target:
                    selected = item
                    break
        if selected is None and robots:
            selected = robots[0]
        if selected is None:
            return None
        poses = selected.get("grasp_poses")
        if isinstance(poses, dict):
            pose = poses.get(pose_name)
            if isinstance(pose, dict):
                return pose
        return None

    def _execute_arm_plan(
        self,
        target: str,
        prim_path: str,
        position: Any,
        orientation: Any,
        duration: float,
        now: float,
        job: dict[str, Any] | None,
    ) -> dict[str, Any] | None:
        """执行 plan_arm 路径：优先 IK 关节动画，无运动学绑定则回退两段 Prim 动画。"""
        if self._start_arm_motion(position, duration, now):
            return None
        self._require_prim(prim_path, target)
        start = self._prim_position(prim_path) or [0.0, 0.0, 0.0]
        total = duration if duration > 0.0 else 1.0
        mid = [
            (start[0] + position[0]) * 0.5,
            (start[1] + position[1]) * 0.5,
            max(start[2], position[2]) + 0.15,
        ]
        self._motions.append(
            {
                "prim_path": prim_path,
                "start": now,
                "duration": total * 0.5,
                "from": start,
                "to": mid,
                "quat": orientation,
            }
        )
        self._motions.append(
            {
                "prim_path": prim_path,
                "start": now + total * 0.5,
                "duration": total * 0.5,
                "from": mid,
                "to": position,
                "quat": orientation,
            }
        )
        if job is not None:
            job["result_extra"]["prim_path"] = prim_path
        LOGGER.info(
            "会话 %s 执行机械臂路径规划：%s -> %s（%d 段）",
            self._session_id,
            prim_path,
            position,
            2,
        )
        return None
