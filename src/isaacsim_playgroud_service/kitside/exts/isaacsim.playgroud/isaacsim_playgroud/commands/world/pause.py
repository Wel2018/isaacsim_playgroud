# -*- coding: utf-8 -*-
"""world.pause：暂停仿真时间轴与脚本侧运动推进。

置 ``self._paused = True`` 并尝试调用 ``omni.timeline`` 的 ``pause()``；在非 Kit
环境（无 omni 命名空间）下静默跳过时间轴调用，但脚本侧暂停标志仍然生效，主循环
不再推进补间。返回 ``{"paused": True}``。
"""

from __future__ import annotations


from typing import Any

from ..context import CommandContext
from ..host import StageHost


class PauseMixin(StageHost):
    """仿真暂停 Mixin，提供 ``world.pause`` 处理器。"""

    def _cmd_world_pause(self, ctx: CommandContext) -> dict[str, Any] | None:
        """置暂停标志并尝试暂停 omni timeline，返回 ``{"paused": True}``。"""
        self._paused = True
        try:
            import omni.timeline

            omni.timeline.get_timeline_interface().pause()
        except Exception:  # noqa: BLE001 - 非 Kit 环境无 timeline
            pass
        return {"paused": True}
