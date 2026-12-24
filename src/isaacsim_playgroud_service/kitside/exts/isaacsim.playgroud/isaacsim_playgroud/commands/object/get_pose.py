# -*- coding: utf-8 -*-
"""object.get_pose：即时查询物体当前的世界位置与朝向。

返回 ``{"target", "position": [x, y, z], "orientation": [w, x, y, z]}``；
prim 不存在或位姿不可读时抛 ``prim_not_found``。纯读取，不改变仿真状态。
"""

from __future__ import annotations

from ..errors import CommandError
from typing import Any

from ..context import CommandContext
from ..host import StageHost


class GetPoseMixin(StageHost):
    """物体位姿查询 Mixin，提供 ``object.get_pose`` 处理器。"""

    def _cmd_object_get_pose(self, ctx: CommandContext) -> dict[str, Any] | None:
        """读取并返回目标 prim 的当前世界位置与单位化朝向。

        prim 缺失或位姿不可读时抛 ``prim_not_found``。
        """
        target = ctx.target
        prim_path = ctx.prim_path
        self._require_prim(prim_path, target)
        current_position = self._prim_position(prim_path)
        if current_position is None:
            raise CommandError(
                "prim_not_found", f"无法读取物体位姿：{target or prim_path}"
            )
        return {
            "target": target,
            "position": [float(v) for v in current_position],
            "orientation": self._prim_orientation(prim_path),
        }
