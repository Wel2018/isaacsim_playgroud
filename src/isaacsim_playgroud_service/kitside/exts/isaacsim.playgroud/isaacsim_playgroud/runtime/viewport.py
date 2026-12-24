# -*- coding: utf-8 -*-
"""网页主视角视口：orbit/pan/zoom 事件合并、视口相机控制与 Replicator/回退抓帧。"""

from __future__ import annotations

import asyncio
import math
import time
from typing import Any

import numpy as np

from .constants import (
    LOGGER,
    VIEWPORT_CAMERA_ID,
    VIEW_ORBIT_RADIANS_PER_PX,
    VIEW_PAN_WORLD_PER_PX,
    VIEW_ZOOM_FACTOR_PER_DELTA,
    VIEW_MIN_DISTANCE,
    VIEW_MAX_DISTANCE,
    VIEW_MAX_PITCH,
    VIEWPORT_CAPTURE_INTERVAL_S,
    VIEWPORT_CAPTURE_TIMEOUT_S,
    VIEWPORT_CALLBACK_TIMEOUT_S,
    VIEWPORT_ANNOTATOR_RETRY_S,
    VIEWPORT_ANNOTATOR_DATA_TIMEOUT_S,
)
from .usd_utils import (
    _look_at_quaternion,
)
from .host import RuntimeHost


class ViewportMixin(RuntimeHost):
    """主视角视口 Mixin：WS 视口事件、相机数学、annotator 取帧与预览帧编码。"""

    # ------------------------------------------------------------------
    # 主视角交互（网页拖动 / 缩放 → GUI 视口或无头主视角相机）
    # ------------------------------------------------------------------
    def _on_viewport_control(self, data: dict[str, Any]) -> None:
        """WS viewport 主题回调（WS 接收线程）：校验后入队，实际操作放到仿真主线程。"""
        if not isinstance(data, dict):
            return
        action = str(data.get("action") or "").strip().lower()
        event: dict[str, Any] = {"action": action}
        if action in {"orbit", "pan"}:
            has_value = False
            for key in ("dx", "dy"):
                value = data.get(key)
                if isinstance(value, (int, float)) and not isinstance(value, bool):
                    event[key] = float(value)
                    has_value = True
            if not has_value:
                return
        elif action == "zoom":
            value = data.get("delta")
            if isinstance(value, (int, float)) and not isinstance(value, bool):
                event["delta"] = float(value)
            else:
                return
        else:
            return
        with self._viewport_lock:
            # 拖动事件可能短时间大量到达，积压过多时丢弃最旧的，只保留最新手势增量。
            if len(self._viewport_events) >= 64:
                self._viewport_events.popleft()
            self._viewport_events.append(event)

    def _drain_viewport_events(self) -> None:
        """仿真主线程每帧合并待处理的视口交互并应用；异常不能影响仿真主循环。"""
        with self._viewport_lock:
            if not self._viewport_events:
                return
            events = list(self._viewport_events)
            self._viewport_events.clear()
        orbit_dx = orbit_dy = pan_dx = pan_dy = zoom_delta = 0.0
        for event in events:
            action = event.get("action")
            if action == "orbit":
                orbit_dx += float(event.get("dx") or 0.0)
                orbit_dy += float(event.get("dy") or 0.0)
            elif action == "pan":
                pan_dx += float(event.get("dx") or 0.0)
                pan_dy += float(event.get("dy") or 0.0)
            elif action == "zoom":
                zoom_delta += float(event.get("delta") or 0.0)
        try:
            if self._active_viewport() is not None:
                self._control_gui_viewport(orbit_dx, orbit_dy, pan_dx, pan_dy, zoom_delta)
            else:
                self._control_main_view_camera(orbit_dx, orbit_dy, pan_dx, pan_dy, zoom_delta)
        except Exception:  # noqa: BLE001 - 交互失败不影响仿真与推帧
            LOGGER.warning("应用主视角交互失败", exc_info=True)

    def _control_gui_viewport(
        self,
        orbit_dx: float,
        orbit_dy: float,
        pan_dx: float,
        pan_dy: float,
        zoom_delta: float,
    ) -> None:
        """把交互增量应用到 Isaac Sim GUI 的活动视口相机，效果与鼠标直接操作视口一致。"""
        viewport = self._active_viewport()
        if viewport is None:
            return
        camera_path = str(getattr(viewport, "camera_path", "") or "")
        if not camera_path:
            return
        from omni.kit.viewport.utility.camera_state import ViewportCameraState
        from pxr import Gf

        camera_state = ViewportCameraState(camera_path, viewport=viewport)
        eye = np.asarray(camera_state.position_world, dtype=np.float64).reshape(3)
        target = np.asarray(camera_state.target_world, dtype=np.float64).reshape(3)
        eye, target = self._apply_view_math(
            eye, target, orbit_dx, orbit_dy, pan_dx, pan_dy, zoom_delta
        )
        # 先更新兴趣点再更新位置：位置写入时会按当前兴趣点重建朝向。
        camera_state.set_target_world(Gf.Vec3d(*target.tolist()), True)
        camera_state.set_position_world(Gf.Vec3d(*eye.tolist()), True)

    def _control_main_view_camera(
        self,
        orbit_dx: float,
        orbit_dy: float,
        pan_dx: float,
        pan_dy: float,
        zoom_delta: float,
    ) -> None:
        """无头模式：直接改写自动创建的 viewport USD 相机的世界位姿。"""
        state = self._main_view_state
        entry = self._cameras.get(VIEWPORT_CAMERA_ID)
        if not isinstance(state, dict) or not isinstance(entry, dict):
            return
        eye = np.asarray(state.get("eye"), dtype=np.float64).reshape(3)
        target = np.asarray(state.get("target"), dtype=np.float64).reshape(3)
        eye, target = self._apply_view_math(
            eye, target, orbit_dx, orbit_dy, pan_dx, pan_dy, zoom_delta
        )
        prim_path = str(entry.get("prim_path") or f"/World/Cameras/{VIEWPORT_CAMERA_ID}")
        orientation = _look_at_quaternion(eye, target).tolist()
        if self._set_prim_pose(prim_path, eye.tolist(), orientation):
            state["eye"] = eye.tolist()
            state["target"] = target.tolist()

    @staticmethod
    def _apply_view_math(
        eye: Any,
        target: Any,
        orbit_dx: float,
        orbit_dy: float,
        pan_dx: float,
        pan_dy: float,
        zoom_delta: float,
    ) -> tuple[np.ndarray, np.ndarray]:
        """轨道相机数学：左键环绕（绕世界 Z 的偏航 + 俯仰）、右键/Shift 平移、滚轮缩放。

        统一服务于 GUI 视口相机与无头主视角相机；Z-up 场景，与场景地面/机械臂约定一致。
        """
        eye = np.asarray(eye, dtype=np.float64).reshape(3).copy()
        target = np.asarray(target, dtype=np.float64).reshape(3).copy()
        world_up = np.array([0.0, 0.0, 1.0], dtype=np.float64)
        offset = eye - target
        distance = float(np.linalg.norm(offset))
        if distance < 1e-4:
            offset = np.array([1.3, -1.3, 1.0], dtype=np.float64)
            distance = float(np.linalg.norm(offset))

        # 环绕：偏航角绕世界 Z，俯仰角限制在接近极点前，避免翻转。
        # 符号采用与平移一致的「抓住画面」手感：鼠标右拖/下拖时画面跟随向右/向下，
        # 即相机沿自身 -right 环绕、仰角随下拖增大；因此偏航取减号、俯仰取加号。
        if orbit_dx or orbit_dy:
            yaw = math.atan2(offset[1], offset[0]) - orbit_dx * VIEW_ORBIT_RADIANS_PER_PX
            pitch = math.asin(float(np.clip(offset[2] / distance, -1.0, 1.0)))
            pitch = float(
                np.clip(pitch + orbit_dy * VIEW_ORBIT_RADIANS_PER_PX, -VIEW_MAX_PITCH, VIEW_MAX_PITCH)
            )
            horizontal = distance * math.cos(pitch)
            offset = np.array(
                [
                    horizontal * math.cos(yaw),
                    horizontal * math.sin(yaw),
                    distance * math.sin(pitch),
                ],
                dtype=np.float64,
            )

        # 缩放：delta>0（滚轮向上）靠近目标，按指数收缩观察半径。
        if zoom_delta:
            radius = float(np.linalg.norm(offset))
            radius *= math.exp(-float(zoom_delta) * VIEW_ZOOM_FACTOR_PER_DELTA)
            radius = float(np.clip(radius, VIEW_MIN_DISTANCE, VIEW_MAX_DISTANCE))
            offset = offset / max(float(np.linalg.norm(offset)), 1e-9) * radius

        # 平移：沿相机右向量与上向量整体移动 eye/target，拖动方向采用「抓住画面」式手感。
        if pan_dx or pan_dy:
            radius = float(np.linalg.norm(offset))
            forward = -offset / max(radius, 1e-9)
            right = np.cross(forward, world_up)
            right_norm = float(np.linalg.norm(right))
            if right_norm < 1e-6:
                right = np.array([1.0, 0.0, 0.0], dtype=np.float64)
            else:
                right /= right_norm
            camera_up = np.cross(right, forward)
            step = radius * VIEW_PAN_WORLD_PER_PX
            shift = right * (-pan_dx * step) + camera_up * (pan_dy * step)
            target = target + shift

        eye = target + offset
        return eye, target

    # ------------------------------------------------------------------
    # 取帧 / 回报 / 清理
    # ------------------------------------------------------------------
    def frames(self) -> dict[str, Any]:
        """当前各路相机画面（``{相机名: uint8 RGB}``）；尚未出图的相机不出现。"""
        frames: dict[str, Any] = {}
        for name, entry in self._cameras.items():
            annotator = entry.get("annotator")
            if annotator is None:
                continue
            try:
                data = annotator.get_data()
            except Exception:  # noqa: BLE001 - render product 失效或尚未出图时静默跳过本帧
                continue
            if data is None:
                continue
            try:
                frame = np.asarray(data)
            except Exception:  # noqa: BLE001
                continue
            if frame.ndim != 3 or frame.shape[2] < 3:
                continue
            frames[name] = np.ascontiguousarray(frame[..., :3].astype(np.uint8, copy=False))
        # GUI 模式下始终把活动视口作为「主视角」发布（即使还配置了 cam_overhead 等相机），
        # 网页主预览随之实时跟随用户在 Isaac Sim GUI 中转动的视角；
        # 无头模式的主视角是 self._cameras 中的 viewport USD 相机，已在上面的循环里出帧。
        if VIEWPORT_CAMERA_ID not in frames and self._active_viewport() is not None:
            frame = self._viewport_preview_frame()
            if frame is not None:
                frames[VIEWPORT_CAMERA_ID] = frame
        return frames

    def _viewport_preview_frame(self) -> Any:
        """主窗口视口预览帧：优先 Replicator rgb annotator 持续取帧（满足 WebRTC 高帧率），
        annotator 不可用或迟迟无数据时回退为 capture_viewport_to_buffer 节流抓取。"""
        if not self._viewport_annotator_failed:
            annotator = self._ensure_viewport_annotator()
            if annotator is not None:
                frame = self._read_viewport_annotator(annotator)
                if frame is not None:
                    self._viewport_frame = frame
                    self._log_viewport_frame("viewport rgb annotator")
                    return frame
                if (
                    time.monotonic() - self._viewport_annotator_attached_at
                    < VIEWPORT_ANNOTATOR_DATA_TIMEOUT_S
                ):
                    return self._viewport_frame
                LOGGER.warning(
                    "会话 %s 的视口 rgb annotator 绑定后未产出画面，回退为视口抓取",
                    self._session_id,
                )
                self._detach_viewport_annotator()
                self._viewport_annotator_failed = True
        self._maybe_capture_viewport()
        return self._viewport_frame

    def _ensure_viewport_annotator(self) -> Any:
        """把 Replicator rgb annotator 绑到活动视口的 render product；成功一次后复用。"""
        if self._viewport_annotator is not None:
            return self._viewport_annotator
        now = time.monotonic()
        if now < self._viewport_annotator_retry_at:
            return None
        self._viewport_annotator_retry_at = now + VIEWPORT_ANNOTATOR_RETRY_S
        viewport = self._active_viewport()
        render_product_path = (
            str(getattr(viewport, "render_product_path", "") or "")
            if viewport is not None
            else ""
        )
        if not render_product_path:
            return None
        try:
            import omni.replicator.core as rep

            annotator = rep.AnnotatorRegistry.get_annotator("rgb")
            annotator.attach([render_product_path])
        except Exception as exc:  # noqa: BLE001 - 绑定失败保持旧抓取路径
            LOGGER.debug("绑定主窗口视口 rgb annotator 失败：%s", exc)
            return None
        self._viewport_annotator = annotator
        self._viewport_annotator_attached_at = now
        LOGGER.info(
            "会话 %s 已绑定主窗口视口 rgb annotator：%s",
            self._session_id,
            render_product_path,
        )
        return annotator

    def _read_viewport_annotator(self, annotator: Any) -> Any:
        """读取 annotator 最新一帧并转成连续 RGB uint8；尚无画面时返回 None。"""
        try:
            array = np.asarray(annotator.get_data())
        except Exception:  # noqa: BLE001 - 单帧读取失败跳过
            return None
        if array.ndim != 3 or array.shape[0] <= 0 or array.shape[1] <= 0 or array.shape[2] < 3:
            return None
        return np.ascontiguousarray(array[..., :3])

    def _detach_viewport_annotator(self) -> None:
        annotator, self._viewport_annotator = self._viewport_annotator, None
        if annotator is None:
            return
        try:
            annotator.detach()
        except Exception as exc:  # noqa: BLE001 - 清理失败忽略
            LOGGER.debug("解除主窗口视口 rgb annotator 失败：%s", exc)

    def _log_viewport_frame(self, source: str) -> None:
        if self._viewport_logged:
            return
        self._viewport_logged = True
        LOGGER.info(
            "会话 %s 已抓取主窗口视口画面（相机名 %s，来源 %s）",
            self._session_id,
            VIEWPORT_CAMERA_ID,
            source,
        )

    def _maybe_capture_viewport(self) -> None:
        """节流调度主窗口视口抓取；同一时刻只允许一个捕获任务。"""
        now = time.monotonic()
        if now - self._last_viewport_capture_at < VIEWPORT_CAPTURE_INTERVAL_S:
            return
        if self._viewport_capture_task is not None and not self._viewport_capture_task.done():
            return
        self._last_viewport_capture_at = now
        self._viewport_capture_task = asyncio.ensure_future(self._capture_viewport_async())

    async def _capture_viewport_async(self) -> None:
        """抓取 Isaac Sim 主窗口活动视口的 LdrColor，供无相机会话预览。"""
        try:
            import omni.kit.app
            import omni.kit.renderer_capture
            from omni.kit.viewport.utility import capture_viewport_to_buffer, get_active_viewport

            viewport_api = get_active_viewport()
            if viewport_api is None:
                LOGGER.debug("暂无活动视口，跳过主窗口画面采集")
                return
            result: dict[str, Any] = {}
            captured = asyncio.Event()

            def _on_capture(buffer: Any, buffer_size: int, width: int, height: int, pixel_format: Any) -> None:
                try:
                    pixels = omni.kit.renderer_capture.convert_raw_bytes_to_list(
                        buffer, buffer_size, width, height, pixel_format
                    )
                    rgba = np.asarray(pixels, dtype=np.uint8).reshape((height, width, 4))
                    result["frame"] = np.ascontiguousarray(rgba[..., :3])
                except Exception as exc:  # noqa: BLE001 - 单帧解码失败不影响下一帧
                    LOGGER.warning("主窗口视口帧解码失败：%s", exc)
                finally:
                    captured.set()

            capture = capture_viewport_to_buffer(viewport_api, _on_capture, is_hdr=False)
            await omni.kit.app.get_app().next_update_async()
            try:
                await asyncio.wait_for(
                    capture.wait_for_result(), timeout=VIEWPORT_CAPTURE_TIMEOUT_S
                )
            except asyncio.TimeoutError:
                LOGGER.warning("主窗口视口捕获超时，稍后重试")
            try:
                await asyncio.wait_for(captured.wait(), timeout=VIEWPORT_CALLBACK_TIMEOUT_S)
            except asyncio.TimeoutError:
                LOGGER.warning("主窗口视口捕获回调未返回，稍后重试")
            frame = result.get("frame")
            if frame is None:
                return
            self._viewport_frame = frame
            if not self._viewport_logged:
                self._viewport_logged = True
                LOGGER.info(
                    "会话 %s 已抓取主窗口视口画面（相机名 %s）",
                    self._session_id,
                    VIEWPORT_CAMERA_ID,
                )
        except Exception as exc:  # noqa: BLE001 - 预览失败必须静默降级
            LOGGER.debug("主窗口视口采集失败：%s", exc)
