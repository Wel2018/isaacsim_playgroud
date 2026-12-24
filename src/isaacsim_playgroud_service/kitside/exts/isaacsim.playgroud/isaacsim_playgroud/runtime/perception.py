# -*- coding: utf-8 -*-
"""相机抓帧/成像配置与传感器采样的会话侧实现。"""

from __future__ import annotations

import json
import os
import time
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

import numpy as np

from ..commands.errors import CommandError
from .constants import (
    JOB_REPORT_TIMEOUT_S,
    VIEWPORT_CAMERA_ID,
)
from .host import RuntimeHost


class PerceptionMixin(RuntimeHost):
    """感知 Mixin：``camera.capture`` / ``camera.configure`` / ``sensor.read`` 命令的实际实现。"""

    def _capture_dir(self) -> Path:
        override = os.environ.get("ISAACSIM_SERVICE_CAPTURE_DIR", "").strip()
        if override:
            return Path(override)
        sessions_override = os.environ.get("ISAACSIM_SERVICE_SESSIONS_DIR", "").strip()
        if sessions_override:
            return Path(sessions_override).expanduser().resolve().parent / "captures"
        return Path.cwd() / "data" / "captures"

    def _capture_camera(self, command: dict[str, Any]) -> dict[str, Any]:
        target = str(command.get("target") or "viewport").strip() or "viewport"
        params = command.get("params") if isinstance(command.get("params"), dict) else {}
        fmt = str(params.get("format") or "jpg").strip().lower()
        if fmt not in {"jpg", "png"}:
            fmt = "jpg"
        frames = self.frames()
        frame = frames.get(target)
        actual_camera = target
        if frame is None:
            for name in ("viewport", *frames.keys()):
                candidate = frames.get(name)
                if candidate is not None:
                    frame, actual_camera = candidate, name
                    break
        if frame is None:
            raise CommandError("no_frame", f"相机 {target} 当前没有可用画面")
        try:
            from PIL import Image
        except Exception as exc:  # noqa: BLE001
            raise CommandError("image_encoder_unavailable", f"缺少 PIL 图像库：{exc}") from exc
        frame_height, frame_width = int(frame.shape[0]), int(frame.shape[1])
        raw_name = str(params.get("name") or "").strip()
        if raw_name:
            filename = Path(raw_name).name
            suffix = Path(filename).suffix.lower()
            if suffix not in {".jpg", ".jpeg", ".png"}:
                filename = f"{filename}.{fmt}"
            elif (fmt == "jpg" and suffix == ".png") or (
                fmt == "png" and suffix in {".jpg", ".jpeg"}
            ):
                filename = f"{Path(filename).stem}.{fmt}"
        else:
            stamp = time.strftime("%Y%m%d-%H%M%S")
            millis = int((time.time() % 1.0) * 1000)
            filename = f"{actual_camera}_{stamp}_{millis:03d}.{fmt}"
        directory = self._capture_dir()
        try:
            directory.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            raise CommandError("capture_dir_failed", f"创建抓拍目录失败：{exc}") from exc
        path = directory / filename
        try:
            image = Image.fromarray(np.asarray(frame, dtype=np.uint8)).convert("RGB")
            if fmt == "png":
                image.save(path, format="PNG")
            else:
                image.save(path, format="JPEG", quality=90)
        except Exception as exc:  # noqa: BLE001
            raise CommandError("capture_failed", f"保存抓拍图片失败：{exc}") from exc
        try:
            size = int(path.stat().st_size)
        except OSError:
            size = 0
        return {
            "target": target,
            "camera": actual_camera,
            "path": str(path),
            "width": frame_width,
            "height": frame_height,
            "bytes": size,
            "format": fmt,
            "ts": time.time(),
        }

    def _configure_camera_target(self, target: str, params: dict[str, Any]) -> dict[str, Any]:
        if not target:
            raise CommandError("missing_target", "camera.configure 缺少 target")
        config = self._camera_configs.get(target)
        loaded = self._cameras.get(target)
        if config is None and loaded is None:
            raise CommandError("camera_not_found", f"未知相机：{target}")
        if config is None:
            config = {"id": target, "prim_path": (loaded or {}).get("prim_path", "")}
            self._camera_configs[target] = config
        applied: dict[str, Any] = {}
        restart = False
        fps = params.get("fps")
        if fps is not None:
            try:
                fps_value = int(round(self._number(fps, 30.0)))
                request = urllib.request.Request(
                    f"{self._catalog_url}/preview",
                    data=json.dumps(
                        {"session_id": self._session_id, "fps": fps_value},
                        ensure_ascii=False,
                    ).encode("utf-8"),
                    headers={"Content-Type": "application/json"},
                    method="PUT",
                )
                with self._opener.open(request, timeout=JOB_REPORT_TIMEOUT_S) as response:
                    response.read()
            except Exception as exc:  # noqa: BLE001
                raise CommandError("preview_update_failed", f"更新推流帧率失败：{exc}") from exc
            applied["fps"] = fps_value
        for key in ("resolution", "position", "look_at"):
            if params.get(key) is not None:
                config[key] = params[key]
                applied[key] = params[key]
                restart = True
        if params.get("enabled") is not None:
            enabled = bool(params["enabled"])
            config["enabled"] = enabled
            applied["enabled"] = enabled
            restart = True
        if restart and self._stage is not None:
            try:
                if config.get("enabled", True) is False:
                    self._destroy_camera(target)
                else:
                    self._assemble_camera(self._stage, dict(config))
            except Exception as exc:  # noqa: BLE001
                raise CommandError(
                    "camera_reconfigure_failed", f"重建相机失败：{exc}"
                ) from exc
        return {"applied": applied, "restart_streams": restart}

    def _read_sensor(self, target: str, params: dict[str, Any]) -> dict[str, Any]:
        if not target:
            raise CommandError("missing_target", "sensor.read 缺少 target")
        metric = params.get("metric")
        metric_name = str(metric).strip() if metric is not None else ""
        robots = [
            item for item in (self._config or {}).get("robots") or [] if isinstance(item, dict)
        ]
        objects = [
            item for item in (self._config or {}).get("objects") or [] if isinstance(item, dict)
        ]
        if target in self._cameras or target == VIEWPORT_CAMERA_ID:
            frame = self.frames().get(target)
            if frame is None:
                frames = self.frames()
                for name in ("viewport", *frames.keys()):
                    candidate = frames.get(name)
                    if candidate is not None:
                        frame = candidate
                        break
            if frame is None:
                raise CommandError("no_frame", f"传感器 {target} 当前没有可用画面")
            array = np.asarray(frame, dtype=np.float64)
            snapshot: dict[str, Any] = {
                "camera": target,
                "width": int(array.shape[1]),
                "height": int(array.shape[0]),
                "mean_rgb": [
                    float(v) for v in array.reshape(-1, array.shape[-1]).mean(axis=0)
                ],
            }
        elif any(str(item.get("id") or "") == target for item in robots):
            snapshot = {
                "joints": [float(v) for v in self._arm_q.tolist()]
                if self._arm_q is not None
                else [],
                "gripper": float(self._gripper_value),
                "grasped": self._grasped_id(),
                "tool_pose": self._tool_world_pose_dict(),
            }
        elif any(str(item.get("id") or "") == target for item in objects):
            prim_path = self._resolve_command_prim({"target": target})
            position = self._prim_position(prim_path)
            if position is None:
                raise CommandError("prim_not_found", f"目标 Prim 不存在：{target}")
            snapshot = {
                "position": [float(v) for v in position],
                "orientation": self._prim_orientation(prim_path),
            }
        else:
            raise CommandError("sensor_not_found", f"未知传感器目标：{target}")
        if metric_name:
            if metric_name in snapshot:
                value: Any = snapshot[metric_name]
            else:
                raise CommandError("unknown_metric", f"传感器 {target} 不支持指标：{metric_name}")
        else:
            value = snapshot
        return {"target": target, "metric": metric_name or None, "value": value}
