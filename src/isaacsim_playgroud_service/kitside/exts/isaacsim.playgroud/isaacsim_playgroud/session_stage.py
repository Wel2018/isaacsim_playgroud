# -*- coding: utf-8 -*-
"""会话模式舞台：按 ``isaacsim-session/v1`` 配置自动装配 USD 资产、相机并回报实时状态。

* 本模块只在 ``ISAACSIM_SESSION_ID`` 非空（由服务 ``/runtime/start`` 注入）时启用，
  启动后从服务 / 共享会话目录 / 生成目录 manifest 读取会话配置，自动把
  ``scene.ground_usd``、``robots[]``、``objects[]`` 的 USD 引用与 ``cameras[]`` 挂进舞台，
  装配结果（成功与否、prim 类型、失败原因）回报给服务 ``/runtime/assets``，网页端据此展示
  实时资产清单。

边界与降级：
- 所有 Kit / pxr / isaacsim import 都在方法内惰性执行，模块本身可在普通 Python 下导入；
- 单个资产装配失败只记在该资产的 ``loaded=false`` 记录里，不影响其它资产与旧面板；
- 会话配置或装配在重试后仍失败时置 ``failed=True``，扩展回落旧预览流程；
- 不做运行中热更新：修改会话配置后需通过网页/接口重启仿真。
"""

from __future__ import annotations

import asyncio
import gc
import json
import os
import threading
import time
import urllib.parse
import urllib.request
from collections import deque
from pathlib import Path
from typing import Any

import numpy as np

from .commands import AllCommandsMixin
from .runtime import StageRuntimeMixin
from .runtime.constants import (
    LOGGER,
    BUILD_DELAY_S,
    HEADLESS_RENDER_START_DELAY_S,
    CONFIG_FETCH_TIMEOUT_S,
    BUILD_RETRY_DELAY_S,
    MAX_BUILD_ATTEMPTS,
    MAX_CONFIG_WAIT_S,
    HEARTBEAT_TIMEOUT_S,
)


class SessionStageController(StageRuntimeMixin, AllCommandsMixin):
    """按会话配置自动装配舞台并回报资产状态；无会话 ID 时整体禁用。"""

    def __init__(self) -> None:
        self._session_id = os.environ.get("ISAACSIM_SESSION_ID", "").strip()
        self._service_base_url = (
            os.environ.get("ISAACSIM_SERVICE_URL")
            or os.environ.get("ISAACSIM_CATALOG_URL")
            or "http://127.0.0.1:18100"
        ).rstrip("/")
        self._catalog_url = self._service_base_url + "/api/v1"
        sessions_dir = (
            os.environ.get("ISAACSIM_SESSIONS_DIR", "").strip()
            or os.environ.get("ISAACSIM_SERVICE_SESSIONS_DIR", "").strip()
        )
        self._sessions_dir = Path(sessions_dir) if sessions_dir else None
        self._opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        self._started_at = time.monotonic()
        self._built_at = 0.0
        self._config: dict[str, Any] | None = None
        self._built = False
        self._failed = False
        self._build_attempts = 0
        self._next_build_at = 0.0
        self._cameras: dict[str, dict[str, Any]] = {}
        self._camera_configs: dict[str, dict[str, Any]] = {}
        self._assets: list[dict[str, Any]] = []
        self._report_signature = ""
        self._report_ok = False
        self._last_report_at = 0.0
        self._last_render_step_at = 0.0
        self._render_step_task: Any = None
        self._render_logged = False
        self._viewport_fallback = False
        self._viewport_frame: Any = None
        self._viewport_capture_task: Any = None
        self._last_viewport_capture_at = 0.0
        self._viewport_logged = False
        self._viewport_annotator: Any = None
        self._viewport_annotator_attached_at = 0.0
        self._viewport_annotator_retry_at = 0.0
        self._viewport_annotator_failed = False
        self._stage: Any = None
        self._prim_paths: dict[str, str] = {}
        self._initial_poses: dict[str, dict[str, Any]] = {}
        self._motions: list[dict[str, Any]] = []
        self._falls: list[dict[str, Any]] = []
        self._arm_rig: dict[str, Any] | None = None
        self._arm_q: np.ndarray | None = None
        self._arm_motion: dict[str, Any] | None = None
        self._gripper_value = 0.0
        self._gripper_motion: dict[str, Any] | None = None
        # 「快速松开再闭合」恶作剧动作的二段闭合时刻（仿真时钟），None 表示无待执行关键帧。
        self._pending_gripper_close_at: float | None = None
        self._grasped_object: dict[str, Any] | None = None
        self._last_advance_at = 0.0
        self._command_lock = threading.Lock()
        self._command_thread: threading.Thread | None = None
        self._pending_commands: deque[dict[str, Any]] = deque()
        self._active_job: dict[str, Any] | None = None
        self._cancel_requests: dict[str, str] = {}
        # 网页端主视角交互（orbit/pan/zoom）由 WS 线程入队，仿真主线程在 advance() 中合并应用。
        self._viewport_lock = threading.Lock()
        self._viewport_events: deque[dict[str, Any]] = deque()
        # 无头模式下自动创建的 viewport 相机没有活动视口状态，用该字典缓存 eye/target 轨道参数。
        self._main_view_state: dict[str, Any] | None = None
        self._paused = False
        self._sim_time = 0.0
        self._last_progress_at = 0.0
        self._last_progress_value = -1.0
        self._next_command_poll_at = 0.0
        # ISAACSIM_LIVE_MODE=managed 由服务 /runtime/start 注入；手动启动默认 external。
        self._live_mode = os.environ.get("ISAACSIM_LIVE_MODE", "external").strip() or "external"
        self._next_heartbeat_at = 0.0
        from .ws_client import ServiceSocket

        self._service_socket = ServiceSocket(
            self._service_base_url,
            self._session_id,
            self._live_mode,
            on_command=self._on_ws_command,
            on_cancel=self._on_ws_cancel,
            on_viewport=self._on_viewport_control,
        ) if self._session_id else None

    # ------------------------------------------------------------------
    # 状态
    # ------------------------------------------------------------------
    @property
    def enabled(self) -> bool:
        """是否处于网页会话模式（由 ``ISAACSIM_SESSION_ID`` 决定）。"""
        return bool(self._session_id)

    @property
    def built(self) -> bool:
        """会话舞台是否已按配置装配完成。"""
        return self._built

    @property
    def failed(self) -> bool:
        """配置获取或装配重试耗尽；为 True 时扩展回落旧预览流程。"""
        return self._failed

    # ------------------------------------------------------------------
    # 配置获取
    # ------------------------------------------------------------------
    def _generated_dir(self) -> Path | None:
        try:
            import carb.settings  # type: ignore[import-not-found]

            value = carb.settings.get_settings().get("/isaacsim/session/generated_dir")
        except Exception:  # noqa: BLE001 - 非 Kit 环境或未传参时静默回退
            return None
        if not value:
            return None
        return Path(str(value))

    def _fetch_config(self) -> dict[str, Any] | None:
        """按 服务 HTTP → 共享会话目录 → 生成目录 manifest 的顺序读取配置。"""
        url = f"{self._catalog_url}/sessions/{self._session_id}"
        try:
            with self._opener.open(url, timeout=CONFIG_FETCH_TIMEOUT_S) as response:
                data = json.loads(response.read().decode("utf-8"))
            if isinstance(data, dict) and data.get("id") == self._session_id:
                return data
        except Exception as exc:  # noqa: BLE001 - 服务可能尚未就绪，继续尝试本地回退
            LOGGER.debug("从服务读取会话配置失败（%s）：%s", url, exc)
        if self._sessions_dir is not None:
            path = self._sessions_dir / f"{self._session_id}.json"
            try:
                if path.is_file():
                    data = json.loads(path.read_text(encoding="utf-8"))
                    if isinstance(data, dict):
                        return data
            except Exception as exc:  # noqa: BLE001
                LOGGER.warning("读取会话文件失败 %s：%s", path, exc)
        generated = self._generated_dir()
        if generated is not None:
            manifest = generated / "manifest.json"
            try:
                if manifest.is_file():
                    payload = json.loads(manifest.read_text(encoding="utf-8"))
                    config = payload.get("config")
                    if isinstance(config, dict):
                        return config
            except Exception as exc:  # noqa: BLE001
                LOGGER.warning("读取生成目录 manifest 失败 %s：%s", manifest, exc)
        return None

    # ------------------------------------------------------------------
    # 每帧驱动
    # ------------------------------------------------------------------
    def maybe_build(self) -> None:
        """每帧调用：等 app ready 后尝试取配置并装配舞台，失败有限重试。"""
        if not self.enabled:
            return
        now = time.monotonic()
        self._heartbeat_if_needed(now)
        if self._built or self._failed:
            return
        if now - self._started_at < BUILD_DELAY_S or now < self._next_build_at:
            return
        if self._config is None:
            self._config = self._fetch_config()
            if self._config is None:
                if now - self._started_at > MAX_CONFIG_WAIT_S:
                    LOGGER.error(
                        "会话 %s：等待配置超时（服务 %s），降级为旧预览流程",
                        self._session_id,
                        self._catalog_url,
                    )
                    self._failed = True
                return
        try:
            self._build(self._config)
        except Exception:
            self._build_attempts += 1
            LOGGER.exception(
                "会话 %s 自动装配失败（第 %d/%d 次）",
                self._session_id,
                self._build_attempts,
                MAX_BUILD_ATTEMPTS,
            )
            if self._build_attempts >= MAX_BUILD_ATTEMPTS:
                self._failed = True
            else:
                self._next_build_at = time.monotonic() + BUILD_RETRY_DELAY_S
            return
        self._built = True
        self._built_at = time.monotonic()
        LOGGER.info(
            "会话 %s 舞台已按配置自动装配：%d 个资产，%d 路相机",
            self._session_id,
            len(self._assets),
            len(self._cameras),
        )
        self._report_assets_if_needed()

    def advance(self) -> None:
        """每帧调用：推进控制命令/运动、补报资产状态，并在无头模式下驱动出图。"""
        if not self._built:
            return
        now = time.monotonic()
        self._heartbeat_if_needed(now)
        raw_dt = (
            min(0.1, max(0.0, now - self._last_advance_at)) if self._last_advance_at else 0.016
        )
        self._last_advance_at = now
        self._apply_cancel_requests()
        self._drain_viewport_events()
        if not self._paused:
            self._sim_time += raw_dt
            self._advance_motions(self._sim_time, raw_dt)
        self._poll_command_if_needed(now)
        self._consume_pending_command()
        self._advance_active_job()
        self._report_assets_if_needed()
        frames = self.frames()
        pending_cameras = any(name not in frames for name in self._cameras)
        if frames and not pending_cameras:
            return
        if time.monotonic() - self._built_at < HEADLESS_RENDER_START_DELAY_S:
            return
        now = time.monotonic()
        pending = self._render_step_task is not None and not self._render_step_task.done()
        if now - self._last_render_step_at >= 1.0 and not pending:
            first = self._last_render_step_at == 0.0
            self._last_render_step_at = now
            if first:
                LOGGER.info("会话舞台请求首帧渲染（orchestrator step_async）")
            self._render_step_task = asyncio.ensure_future(self._step_render_async())

    async def _step_render_async(self) -> None:
        """Kit 内只能用异步 orchestrator step 驱动 Replicator annotator。"""
        try:
            import omni.replicator.core as rep

            rep.orchestrator.set_capture_on_play(False)
            try:
                await rep.orchestrator.step_async(
                    rt_subframes=1, delta_time=0.0, pause_timeline=False
                )
            except TypeError:
                await rep.orchestrator.step_async()
            await rep.orchestrator.wait_until_complete_async()
            # 无头模式下未出图前每秒都会 step 一次，只在首次完成时打一条 INFO，避免刷屏。
            if not self._render_logged:
                self._render_logged = True
                LOGGER.info("会话舞台首帧渲染完成")
        except Exception as error:  # pragma: no cover - 只在 Kit 运行时发生
            LOGGER.warning("会话舞台 orchestrator.step_async 失败：%s", error)

    def shutdown(self) -> None:
        """卸载相机（先释放 render product 再断引用），取消渲染步进与视口捕获任务。"""
        if self._service_socket is not None:
            self._service_socket.heartbeat_off()
            self._service_socket.close()
        if self.enabled:
            try:
                query = urllib.parse.urlencode({"session_id": self._session_id})
                request = urllib.request.Request(
                    f"{self._catalog_url}/runtime/heartbeat?{query}", method="DELETE"
                )
                with self._opener.open(request, timeout=HEARTBEAT_TIMEOUT_S) as response:
                    response.read()
            except Exception as exc:  # noqa: BLE001 - 退出路径不因网络失败阻塞
                LOGGER.debug("会话心跳注销失败：%s", exc)
        task, self._render_step_task = self._render_step_task, None
        if task is not None and not task.done():
            task.cancel()
        viewport_task, self._viewport_capture_task = self._viewport_capture_task, None
        if viewport_task is not None and not viewport_task.done():
            viewport_task.cancel()
        self._detach_viewport_annotator()
        self._viewport_annotator_failed = False
        self._viewport_frame = None
        self._viewport_fallback = False
        self._main_view_state = None
        with self._viewport_lock:
            self._viewport_events.clear()
        for camera_id in list(self._cameras):
            self._destroy_camera(camera_id)
        self._cameras.clear()
        gc.collect()
        self._built = False


__all__ = ["SessionStageController"]
