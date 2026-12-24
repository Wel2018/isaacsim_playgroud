# -*- coding: utf-8 -*-
"""arm.set_gripper：设置夹爪开合度（1=张开，0=闭合，入参已夹取到 [0, 1]）。

- 装备没有夹爪关节时直接返回 ``{"grasped": None, ...}``，不产生运动；
- 闭合（value ≤ 0.5）：先由 ``_plan_gripper_close`` 做闭合扫掠与碰撞安全检测；
  若路径会穿过近邻物体则中止闭合、保持当前开度，返回 ``aborted="close_blocked"``
  与 ``reason``；否则把规划接触到的物体登记为 ``self._grasped_object``
  （未接触到物体时为 ``None``）；
- 张开（value > 0.5）：通过 ``_release_grasped_object`` 释放当前夹持物；
- 最后调用 ``_set_gripper_motion`` 启动开合补间（``duration`` 缺省 0.3s）。

正常启动补间后返回 ``None``；被碰撞安全中止时立即返回中止结果字典。
"""

from __future__ import annotations

import logging

from typing import Any

from ..context import CommandContext
from ..host import StageHost

LOGGER = logging.getLogger("pplx_tool.session_stage")


class SetGripperMixin(StageHost):
    """夹爪开合控制 Mixin，提供 ``arm.set_gripper`` 处理器（含闭合防穿模安全中止）。"""

    def _cmd_arm_set_gripper(self, ctx: CommandContext) -> dict[str, Any] | None:
        """按目标开度规划夹持/释放并启动夹爪补间。

        无夹爪关节或闭合被碰撞检测中止时返回结果字典；正常启动补间后返回 ``None``。
        """
        target = ctx.target
        prim_path = ctx.prim_path
        duration = ctx.duration
        grip_value = ctx.grip_value
        now = ctx.now
        if self._arm_rig is None or not self._arm_rig.get("gripper_joints"):
            return {"target": target, "value": grip_value, "grasped": None}
        target_value = grip_value
        close_abort: str | None = None
        if grip_value <= 0.5:
            target_value, planned_grasped, close_abort = self._plan_gripper_close(
                grip_value
            )
            if close_abort is not None:
                # 穿模防护：闭合扫掠会穿过近邻方块时保持当前开度，不启动闭合动画，
                # 避免夹爪在未对准/未张开重抓时直接穿过物体闭到 0。
                target_value = float(self._gripper_value)
                LOGGER.warning(
                    "会话 %s 夹爪闭合被碰撞安全中止（%s），保持开合度 %.2f",
                    self._session_id,
                    close_abort,
                    target_value,
                )
                return {
                    "target": target or prim_path,
                    "value": target_value,
                    "aborted": "close_blocked",
                    "reason": close_abort,
                    "grasped": None,
                }
            self._grasped_object = planned_grasped
            if planned_grasped is not None:
                LOGGER.info(
                    "会话 %s 夹爪接触物体 %s，停在开合度 %.2f（避免穿透）",
                    self._session_id,
                    planned_grasped["prim_path"],
                    target_value,
                )
            else:
                LOGGER.warning(
                    "会话 %s 夹爪闭合未检测到可抓取物体（闭合路径无阻挡，按请求闭合）",
                    self._session_id,
                )
        else:
            self._release_grasped_object()
        self._set_gripper_motion(target_value, duration or 0.3, now)
        LOGGER.info(
            "会话 %s 设置夹爪开合：%s -> %.2f（1=开，0=合）",
            self._session_id,
            target or prim_path,
            target_value,
        )
        return None
