# -*- coding: utf-8 -*-
"""arm.move_by / arm.approach_object：机械臂末端的相对位移与物体靠近运动。

- ``arm.move_by``：以当前工具世界位姿（取不到时回退到 ``prim_path`` 对应 prim 的
  位置）为起点，加上 ``params.delta``（[dx, dy, dz]，也兼容放在 command 顶层）
  得到绝对目标点，再走 ``_execute_arm_plan`` 的 IK 与抬升/直线动画通道。
- ``arm.approach_object``：复用同一方法体，按 ``ctx.kind`` 分流。解析 ``target``
  物体的世界坐标后，把目标设为物体 XY 正上方 ``height`` 米处（悬停接近），
  此时 ``params.delta`` 不参与计算；物体无法定位时抛 ``prim_not_found``。

两种形式都会在 ``job["result_extra"]`` 写入 ``start_position`` /
``requested_position`` / ``delta``（靠近模式下 delta 记为 [0, 0, height]）。
"""

from __future__ import annotations

from ..errors import CommandError
from ..parsing import vector_values as _vector
from typing import Any

from ..context import CommandContext
from ..host import StageHost


class MoveByMixin(StageHost):
    """末端相对位移 / 物体靠近 Mixin，同一方法体服务 ``arm.move_by`` 与 ``arm.approach_object``。"""

    def _cmd_arm_move_by(self, ctx: CommandContext) -> dict[str, Any] | None:
        """按 ``ctx.kind`` 计算相对目标或物体上方悬停点，再转交 ``_execute_arm_plan``。

        物体靠近模式下若无法解析目标 prim，抛 :class:`CommandError`
        （``prim_not_found``）；成功启动运动后返回 ``None``。
        """
        command = ctx.command
        job = ctx.job
        kind = ctx.kind
        target = ctx.target
        params = ctx.params
        prim_path = ctx.prim_path
        orientation = ctx.orientation
        duration = ctx.duration
        height = ctx.height
        now = ctx.now
        delta_raw = (command.get("params") or {}).get("delta")
        if delta_raw is None:
            delta_raw = params.get("delta")
        delta = _vector(delta_raw, 3, (0.0, 0.0, 0.0))
        tool = self._tool_world_pose_dict()
        start = (
            [float(v) for v in tool["position"]]
            if tool is not None
            else (self._prim_position(prim_path) or [0.0, 0.0, 0.0])
        )
        if kind == "arm.approach_object":
            object_path = self._resolve_command_prim({"target": target})
            object_position = self._prim_position(object_path)
            if object_position is None:
                raise CommandError("prim_not_found", f"无法定位目标物体：{target}")
            effective_delta = [0.0, 0.0, height]
            target_position = [
                float(object_position[0]),
                float(object_position[1]),
                float(object_position[2] + height),
            ]
        else:
            effective_delta = delta
            target_position = [start[index] + delta[index] for index in range(3)]
        if job is not None:
            job["result_extra"].update(
                {
                    "start_position": start,
                    "requested_position": target_position,
                    "delta": effective_delta,
                }
            )
        # 复用 plan_arm 的 IK / 两段抬升动画路径，仅替换绝对目标位置。
        return self._execute_arm_plan(
            target, prim_path, target_position, orientation, duration, now, job
        )
