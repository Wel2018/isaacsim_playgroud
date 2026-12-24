# -*- coding: utf-8 -*-
"""world.step：手动推进若干仿真帧（暂停状态下的确定性步进 / 脚本测试用）。

帧数取 ``command.frames`` 或 ``params.frames``，缺省 1 且最小为 1；每帧步长 dt
取会话配置 ``scene.physics_dt``（缺省 1/60 秒，下限 1e-4）。步进只累加脚本时钟
``_sim_time`` 并调用 ``_advance_motions`` 推进全部补间与落体，不依赖实时 timeline
tick。返回 ``stepped_frames``、``physics_dt``、``simulation_time`` 与当前
``paused`` 标志。
"""

from __future__ import annotations


from typing import Any

from ..context import CommandContext
from ..host import StageHost


class StepMixin(StageHost):
    """手动定帧步进 Mixin，提供 ``world.step`` 处理器。"""

    def _cmd_world_step(self, ctx: CommandContext) -> dict[str, Any] | None:
        """按 frames 与 physics_dt 累加脚本时钟并推进所有补间，返回步进统计。"""
        command = ctx.command
        params = ctx.params
        frames_raw = command.get("frames")
        if frames_raw is None:
            frames_raw = params.get("frames", 1)
        frames = max(1, int(self._number(frames_raw, 1.0)))
        scene_cfg = (self._config or {}).get("scene")
        if not isinstance(scene_cfg, dict):
            scene_cfg = {}
        dt = self._number(scene_cfg.get("physics_dt"), 1.0 / 60.0, minimum=1e-4)
        for _ in range(frames):
            self._sim_time += dt
            self._advance_motions(self._sim_time, dt)
        return {
            "stepped_frames": frames,
            "physics_dt": dt,
            "simulation_time": float(self._sim_time),
            "paused": bool(self._paused),
        }
