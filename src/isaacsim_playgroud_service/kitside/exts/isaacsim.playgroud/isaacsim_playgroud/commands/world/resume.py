# -*- coding: utf-8 -*-
"""world.resume：恢复仿真时间轴与脚本侧运动推进。

置 ``self._paused = False`` 并尝试调用 ``omni.timeline`` 的 ``play()``；非 Kit
环境下静默跳过时间轴调用。返回 ``{"paused": False}``。
"""

from __future__ import annotations


from typing import Any

from ..context import CommandContext
from ..host import StageHost


class ResumeMixin(StageHost):
    """仿真恢复 Mixin，提供 ``world.resume`` 处理器。"""

    def _cmd_world_resume(self, ctx: CommandContext) -> dict[str, Any] | None:
        """清暂停标志并尝试播放 omni timeline，返回 ``{"paused": False}``。"""
        self._paused = False
        try:
            import omni.timeline

            omni.timeline.get_timeline_interface().play()
        except Exception:  # noqa: BLE001
            pass
        return {"paused": False}
