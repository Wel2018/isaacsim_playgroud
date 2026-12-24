# -*- coding: utf-8 -*-
"""object.move_by：以相对位移移动物体，并委托 object.move 完成实际运动。

从 ``params.delta``（兼容 command 顶层）读取 [dx, dy, dz]，以物体当前世界位置为
起点相加得到绝对目标点，先把 start/requested/delta 写入 ``job["result_extra"]``；
随后用 ``dataclasses.replace`` 派生 ``kind="object.move"``、``position=目标点`` 的
新上下文，显式调用 ``_cmd_object_move``，完整复用其夹持搬运、补间跟随与瞬时写位姿
路径（等价于旧单体方法中顺序 if 的 fall-through）。
"""

from __future__ import annotations

from dataclasses import replace
from typing import Any

from ..context import CommandContext
from ..host import AssembledCommandHost, StageHost
from ..parsing import vector_values as _vector


class MoveByMixin(StageHost):
    """物体相对位移 Mixin，提供 ``object.move_by`` 处理器（预处理后委托 MoveMixin）。"""

    def _cmd_object_move_by(
        self: AssembledCommandHost, ctx: CommandContext
    ) -> dict[str, Any] | None:
        """计算物体当前位置 + delta 的绝对目标点，再委托 ``_cmd_object_move``。

        委托通过 ``dataclasses.replace`` 派生改写了 kind/position 的上下文完成，
        返回值即 ``object.move`` 处理器的返回（通常为 ``None``）。
        """
        command = ctx.command
        job = ctx.job
        target = ctx.target
        params = ctx.params
        prim_path = ctx.prim_path
        delta_raw = (command.get("params") or {}).get("delta")
        if delta_raw is None:
            delta_raw = params.get("delta")
        delta = _vector(delta_raw, 3, (0.0, 0.0, 0.0))
        self._require_prim(prim_path, target)
        start = self._prim_position(prim_path) or [0.0, 0.0, 0.0]
        target_position = [start[index] + delta[index] for index in range(3)]
        if job is not None:
            job["result_extra"].update(
                {
                    "start_position": start,
                    "requested_position": target_position,
                    "delta": delta,
                }
            )
        # 旧实现里本分支末尾改写局部 ``kind/position`` 后顺序落入
        # ``object.move`` 分支；拆成独立处理器后改为显式委托，复用其
        # 夹持联动与动画路径（等价于旧的 fall-through）。
        forwarded = replace(ctx, kind="object.move", position=target_position)
        return self._cmd_object_move(forwarded)
