# -*- coding: utf-8 -*-
"""world.load_scene：热切换场景 USD 子层并复位场景状态。

``scene_usd`` 依次取自 command 顶层、``params``、会话配置 ``scene.scene_usd``；
均为空抛 ``missing_scene``，文件不存在抛 ``scene_not_found``，当前无可写 stage 抛
``stage_unavailable``。切换通过替换（旧路径已在子层列表中时）或追加
``rootLayer.subLayerPaths`` 中的场景子层完成，写入失败抛 ``load_failed``；随后更新
会话配置里的 ``scene.scene_usd`` 并调用 ``_reset_scene_state()`` 复位脚本态。
返回 ``{"scene_usd": <路径>, "loaded": True}``。
"""

from __future__ import annotations

from pathlib import Path
from ..errors import CommandError
from typing import Any

from ..context import CommandContext
from ..host import StageHost


class LoadSceneMixin(StageHost):
    """场景 USD 热切换 Mixin，提供 ``world.load_scene`` 处理器。"""

    def _cmd_world_load_scene(self, ctx: CommandContext) -> dict[str, Any] | None:
        """校验 scene_usd 后替换/追加 stage 子层，更新配置并复位脚本状态。

        参数缺失、文件不存在、stage 不可写或子层写入失败时分别抛
        ``missing_scene`` / ``scene_not_found`` / ``stage_unavailable`` /
        ``load_failed``；成功返回加载路径与 loaded 标志。
        """
        command = ctx.command
        params = ctx.params
        raw_scene = command.get("scene_usd")
        if raw_scene is None:
            raw_scene = params.get("scene_usd")
        scene_usd = str(raw_scene or "").strip()
        scene_cfg = (self._config or {}).get("scene")
        if not isinstance(scene_cfg, dict):
            scene_cfg = {}
        if not scene_usd:
            scene_usd = str(scene_cfg.get("scene_usd") or "").strip()
        if not scene_usd:
            raise CommandError(
                "missing_scene", "未指定 scene_usd，会话配置也没有 scene.scene_usd"
            )
        if not Path(scene_usd).is_file():
            raise CommandError(
                "scene_not_found", f"场景 USD 文件不存在：{scene_usd}"
            )
        stage = self._stage
        if stage is None:
            raise CommandError("stage_unavailable", "当前没有可写的 stage")
        previous = str(scene_cfg.get("scene_usd") or "").strip()
        try:
            root_layer = stage.GetRootLayer()
            layers = list(root_layer.subLayerPaths)
            if previous and previous in layers:
                layers[layers.index(previous)] = scene_usd
            elif scene_usd not in layers:
                layers.append(scene_usd)
            root_layer.subLayerPaths = layers
        except Exception as exc:  # noqa: BLE001
            raise CommandError(
                "load_failed", f"替换场景 sublayer 失败：{exc}"
            ) from exc
        if self._config is not None:
            scene = self._config.get("scene")
            if not isinstance(scene, dict):
                scene = {}
                self._config["scene"] = scene
            scene["scene_usd"] = scene_usd
        self._reset_scene_state()
        return {"scene_usd": scene_usd, "loaded": True}
