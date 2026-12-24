# -*- coding: utf-8 -*-
"""scene.get_state：查询场景内全部资产的实时位姿与仿真运行状态。

可用 ``ids``（command 顶层或 params，列表）限定只返回指定 id 的机器人/物体/相机；
不传则返回会话配置中的全部资产。每个资产输出 id、kind、prim_path 以及实时从 stage
读取的 position/orientation（prim 缺失时为 None）。顶层另返回 ``paused``、
``simulation_time`` 与相位 ``phase``（``"paused"`` / ``"running"``）。
"""

from __future__ import annotations


from typing import Any

from ..context import CommandContext
from ..host import StageHost


class GetStateMixin(StageHost):
    """场景资产与仿真时钟查询 Mixin，提供 ``scene.get_state`` 处理器。"""

    def _cmd_scene_get_state(self, ctx: CommandContext) -> dict[str, Any] | None:
        """按可选 ids 过滤，汇总机器人/物体/相机的实时位姿及暂停/时钟相位。"""
        command = ctx.command
        params = ctx.params
        raw_ids = command.get("ids")
        if raw_ids is None:
            raw_ids = params.get("ids")
        ids_filter = (
            {str(item) for item in raw_ids}
            if isinstance(raw_ids, (list, tuple))
            else None
        )
        assets: dict[str, Any] = {}
        cfg = self._config or {}
        for key in ("robots", "objects", "cameras"):
            for item in cfg.get(key) or []:
                if not isinstance(item, dict):
                    continue
                asset_id = str(item.get("id") or "")
                if not asset_id or (
                    ids_filter is not None and asset_id not in ids_filter
                ):
                    continue
                path = str(
                    item.get("prim_path") or self._prim_paths.get(asset_id) or ""
                )
                pos = self._prim_position(path) if path else None
                assets[asset_id] = {
                    "id": asset_id,
                    "kind": str(item.get("kind") or key[:-1]),
                    "prim_path": path,
                    "position": [float(v) for v in pos] if pos is not None else None,
                    "orientation": self._prim_orientation(path) if path else None,
                }
        return {
            "assets": assets,
            "paused": bool(self._paused),
            "simulation_time": float(self._sim_time),
            "phase": "paused" if self._paused else "running",
        }
