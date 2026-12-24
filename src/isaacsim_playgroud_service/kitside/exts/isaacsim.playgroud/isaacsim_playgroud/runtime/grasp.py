# -*- coding: utf-8 -*-
"""抓取几何与夹爪闭合：包围盒/支撑面、抓取候选、闭合遮挡检测与夹持登记。"""

from __future__ import annotations

from typing import Any

import numpy as np

from .constants import (
    LOGGER,
    ARM_FINGER_TIP_BELOW_TOOL_M,
    ARM_FINGER_TOP_ABOVE_TOOL_M,
    ARM_FINGER_THICKNESS_Y_M,
    ARM_FINGER_OPEN_HALF_GAP_M,
    ARM_FINGER_HALF_X_M,
    ARM_COLLISION_MARGIN_M,
)
from .host import RuntimeHost


class GraspMixin(RuntimeHost):
    """抓取规划 Mixin：物体盒体、支撑高度、抓取候选、安全闭合并维护 ``_grasped_object``。"""

    def _object_boxes(self) -> list[dict[str, Any]]:
        """场景中可抓取物体的中心与半边长，用于抓取接触检测与碰撞保护。"""
        stage = self._stage
        if stage is None:
            return []
        boxes: list[dict[str, Any]] = []
        seen: set[str] = set()
        for item in (self._config or {}).get("objects") or []:
            if not isinstance(item, dict):
                continue
            object_id = str(item.get("id") or "")
            prim_path = str(
                item.get("prim_path") or self._prim_paths.get(object_id) or ""
            ).strip()
            if not prim_path or prim_path in seen:
                continue
            center = self._prim_position(prim_path)
            if center is None:
                continue
            half = 0.025
            try:
                half = max(0.001, float(item.get("size") or 0.05) * 0.5)
            except (TypeError, ValueError):
                half = 0.025
            prim = stage.GetPrimAtPath(prim_path)
            if prim is not None and prim.IsValid():
                size_attr = prim.GetAttribute("size")
                if size_attr and size_attr.IsValid():
                    try:
                        half = max(0.001, float(size_attr.Get()) * 0.5)
                    except (TypeError, ValueError):
                        pass
            seen.add(prim_path)
            boxes.append(
                {
                    "prim_path": prim_path,
                    "id": object_id or prim_path,
                    "center": np.asarray(center, dtype=np.float64),
                    "half": half,
                }
            )
        return boxes

    def _find_grasp_candidate(self, tool_pose: np.ndarray) -> dict[str, Any] | None:
        """夹爪闭合前检测位于两指之间的物体（简化接触/碰撞检测）。"""
        tool_position = tool_pose[:3, 3]
        best: dict[str, Any] | None = None
        best_distance = 1e9
        for box in self._object_boxes():
            center = box["center"]
            half = float(box["half"])
            dx = abs(float(tool_position[0] - center[0]))
            dy = abs(float(tool_position[1] - center[1]))
            max_dy = max(0.0, ARM_FINGER_OPEN_HALF_GAP_M - half) + 0.008
            if dx > half + 0.012 or dy > max_dy:
                continue
            finger_bottom = float(tool_position[2]) - ARM_FINGER_TIP_BELOW_TOOL_M
            finger_top = float(tool_position[2]) + ARM_FINGER_TOP_ABOVE_TOOL_M
            block_bottom = float(center[2]) - half
            block_top = float(center[2]) + half
            overlap = min(finger_top, block_top) - max(finger_bottom, block_bottom)
            if overlap < half:
                continue
            distance = float(np.hypot(dx, dy))
            if distance < best_distance:
                best_distance = distance
                best = box
        return best

    def _support_floor(self, prim_path: str, center: Any, half: float) -> float:
        """物体自由落体的支撑高度（地面或下方方块顶面）。"""
        floor = half
        for box in self._object_boxes():
            if box["prim_path"] == prim_path:
                continue
            other = box["center"]
            other_half = float(box["half"])
            top = float(other[2]) + other_half
            if top > float(center[2]) + half:
                continue
            if (
                abs(float(center[0]) - float(other[0])) < half + other_half - 0.002
                and abs(float(center[1]) - float(other[1])) < half + other_half - 0.002
            ):
                floor = max(floor, top + half)
        return floor

    def _release_grasped_object(self) -> None:
        """张开夹爪时解除夹持；悬空物体按简化自由落体下落到支撑面。"""
        grasped, self._grasped_object = self._grasped_object, None
        if grasped is None:
            return
        prim_path = str(grasped["prim_path"])
        center = self._prim_position(prim_path)
        if center is None:
            return
        half = float(grasped.get("half") or 0.025)
        floor = self._support_floor(prim_path, center, half)
        if float(center[2]) > floor + 0.001:
            self._falls.append(
                {
                    "prim_path": prim_path,
                    "position": list(center),
                    "velocity": 0.0,
                    "floor": floor,
                    "quat": None,
                }
            )
            LOGGER.info(
                "会话 %s 松开夹爪，物体 %s 自由落到 z=%.3f",
                self._session_id,
                prim_path,
                floor,
            )

    def _find_close_blocker(
        self, tool_pose: np.ndarray, target_value: float
    ) -> dict[str, Any] | None:
        """检测夹爪从当前开度合拢到 ``target_value`` 的扫掠体积内是否有物体。

        手指为 Y 向对称的两条厚板（厚度 ``ARM_FINGER_THICKNESS_Y_M``），闭合过程中
        两指从当前开度内沿扫到目标开度内沿；只要任一手指扫掠带与某物体的 AABB 在
        X/Y/Z 三轴都有正重叠，就认为继续闭合会发生穿模。
        """
        tool_position = tool_pose[:3, 3]
        current_gap = (
            max(0.0, min(1.0, float(self._gripper_value))) * ARM_FINGER_OPEN_HALF_GAP_M
        )
        target_gap = (
            max(0.0, min(1.0, float(target_value))) * ARM_FINGER_OPEN_HALF_GAP_M
        )
        finger_bottom = float(tool_position[2]) - ARM_FINGER_TIP_BELOW_TOOL_M
        finger_top = float(tool_position[2]) + ARM_FINGER_TOP_ABOVE_TOOL_M
        swept_bands = (
            (-(current_gap + ARM_FINGER_THICKNESS_Y_M), -target_gap),
            (target_gap, current_gap + ARM_FINGER_THICKNESS_Y_M),
        )
        for box in self._object_boxes():
            center = box["center"]
            half = float(box["half"])
            dx = abs(float(tool_position[0] - center[0]))
            if dx > half + ARM_FINGER_HALF_X_M + ARM_COLLISION_MARGIN_M:
                continue
            block_bottom = float(center[2]) - half
            block_top = float(center[2]) + half
            if min(finger_top, block_top) <= max(finger_bottom, block_bottom):
                continue
            block_y_low = float(center[1] - half) - float(tool_position[1])
            block_y_high = float(center[1] + half) - float(tool_position[1])
            for band_low, band_high in swept_bands:
                if min(band_high, block_y_high) > max(band_low, block_y_low):
                    return box
        return None

    def _plan_gripper_close(
        self, requested_value: float
    ) -> tuple[float, dict[str, Any] | None, str | None]:
        """闭合夹爪前的统一规划：返回 ``(目标开合度, 新夹持状态, 中止原因)``。

        - 找到双指之间的抓取候选：停在恰好夹住物体的安全开合度并建立夹持；
        - 无候选但闭合扫掠会撞上近邻物体：中止闭合（目标开合度保持当前值），
          由调用方记录告警，杜绝手指直接穿过方块闭到 0；
        - 附近无阻挡：按请求值（通常为 0）正常闭合。
        """
        tool_pose = self._arm_tool_pose()
        if tool_pose is None:
            return float(requested_value), None, "tool_pose_unavailable"
        candidate = self._find_grasp_candidate(tool_pose)
        if candidate is not None:
            half = float(candidate["half"])
            safe_value = min(1.0, max(0.0, half / ARM_FINGER_OPEN_HALF_GAP_M))
            grasped = {
                "prim_path": candidate["prim_path"],
                "offset": candidate["center"] - tool_pose[:3, 3],
                "half": half,
            }
            return safe_value, grasped, None
        blocker = self._find_close_blocker(tool_pose, requested_value)
        if blocker is not None:
            return (
                float(self._gripper_value),
                None,
                f"close_sweep_blocked_by:{blocker.get('id') or blocker['prim_path']}",
            )
        return float(requested_value), None, None

    def _grasped_id(self) -> str | None:
        grasped = self._grasped_object
        if not grasped:
            return None
        prim_path = str(grasped.get("prim_path") or "")
        for obj in (self._config or {}).get("objects") or []:
            if not isinstance(obj, dict):
                continue
            obj_id = str(obj.get("id") or "")
            obj_path = str(obj.get("prim_path") or self._prim_paths.get(obj_id) or "")
            if obj_id and obj_path == prim_path:
                return obj_id
        return prim_path or None
