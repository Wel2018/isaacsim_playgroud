# -*- coding: utf-8 -*-
"""world.reset：复位整个仿真世界（不重启 Isaac Sim 进程、不重载 USD）。

先调用 timeline ``stop()`` 让 PhysX 回到初始作者态（清除刚体速度、穿模修正与休眠
状态），再执行 ``_reset_scene_state()`` 清空脚本侧动画/落体/夹持状态，并把物体与
机械臂显式写回初始位姿，最后 ``timeline.play()`` 恢复播放；无 timeline 接口（纯
脚本模式）时跳过时间轴调用，但脚本复位照常。返回 ``reset=True``、固定的
``timeline="stop-reset-play"``、回显参数 ``scene`` 与复位后的 ``simulation_time``。
"""

from __future__ import annotations


from typing import Any

from ..context import CommandContext
from ..host import StageHost


class ResetMixin(StageHost):
    """世界复位 Mixin，提供 ``world.reset`` 处理器（timeline stop → 脚本复位 → play）。"""

    def _cmd_world_reset(self, ctx: CommandContext) -> dict[str, Any] | None:
        """重启 PhysX 初始作者态并清空/写回脚本侧全部运动与位姿，返回复位摘要。"""
        command = ctx.command
        params = ctx.params
        scene_name = command.get("scene")
        if scene_name is None:
            scene_name = params.get("scene")
        self._paused = False
        timeline = None
        try:
            import omni.timeline

            timeline = omni.timeline.get_timeline_interface()
            # 先停止时间轴：PhysX 回到初始作者态（速度/穿模/刚体休眠全部清除），
            # 同时不重启 Isaac Sim 进程、不重新加载 USD。
            timeline.stop()
        except Exception:  # noqa: BLE001 - 无时间轴接口（纯脚本模式）时仍执行脚本复位
            timeline = None
        # 再复位脚本态：清空动画/落体/夹持，并把物体与机械臂显式写回初始位姿。
        self._reset_scene_state()
        try:
            if timeline is not None:
                timeline.play()
        except Exception:  # noqa: BLE001
            pass
        return {
            "reset": True,
            "timeline": "stop-reset-play",
            "scene": str(scene_name or ""),
            "simulation_time": float(self._sim_time),
        }
