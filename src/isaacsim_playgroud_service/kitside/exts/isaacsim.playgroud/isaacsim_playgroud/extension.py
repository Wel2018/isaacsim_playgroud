# -*- coding: utf-8 -*-
"""精简 Kit 扩展入口：只做会话舞台装配与相机推帧，无面板 / 无 pplx / 无 ROS2。"""

from __future__ import annotations

import gc
import logging
import os
import time
from typing import Any

import omni.ext

LOGGER = logging.getLogger("isaacsim_playgroud")


class Extension(omni.ext.IExt):
    """isaacsim.playgroud 会话模式扩展。"""

    def on_startup(self, ext_id: str) -> None:
        self._ext_id = ext_id
        self._session_stage: Any = None
        self._preview_subscription: Any = None
        if not os.environ.get("ISAACSIM_SESSION_ID", "").strip():
            LOGGER.info("isaacsim.playgroud 已启动（无会话 ID，跳过舞台装配）")
            return
        from .session_stage import SessionStageController

        self._session_stage = SessionStageController()
        self._bind_preview_fps()
        stream = __import__("omni.kit.app", fromlist=["get_app"]).get_app().get_post_update_event_stream()
        self._preview_subscription = stream.create_subscription_to_pop(
            self._publish_preview_frames, name="isaacsim_playgroud_frame_pump"
        )
        LOGGER.info("isaacsim.playgroud 会话模式已启用：session=%s", os.environ["ISAACSIM_SESSION_ID"])

    def _bind_preview_fps(self) -> None:
        """把服务端下发的预览帧率（默认 30fps，上限 120fps）接到 WebRTC 推流器。"""
        session = getattr(self, "_session_stage", None)
        service_socket = getattr(session, "_service_socket", None)
        if service_socket is None:
            return
        try:
            from .frame_publisher import set_webrtc_fps

            service_socket.set_preview_callback(set_webrtc_fps)
        except Exception:  # noqa: BLE001 - 帧率下发不可用不影响会话启动
            LOGGER.exception("绑定预览帧率回调控件失败")

    def on_shutdown(self) -> None:
        subscription, self._preview_subscription = self._preview_subscription, None
        if subscription is not None:
            subscription.unsubscribe()
        try:
            from .frame_publisher import shutdown_publisher

            shutdown_publisher()
        except Exception:  # noqa: BLE001 - 退出清理失败不阻塞 Kit 关闭
            LOGGER.exception("关闭相机推流失败")
        session, self._session_stage = getattr(self, "_session_stage", None), None
        if session is not None:
            try:
                session.shutdown()
            except Exception:
                LOGGER.exception("会话舞台清理失败")
        gc.collect()
        LOGGER.info("isaacsim.playgroud 已关闭")

    def _publish_preview_frames(self, _event: Any) -> None:
        session = getattr(self, "_session_stage", None)
        if session is None:
            return
        try:
            if not session.built:
                session.maybe_build()
                return
            session.advance()
            from .frame_publisher import publish_frames

            publish_frames(session.frames(), getattr(session, "_service_socket", None))
        except Exception:
            LOGGER.exception("会话舞台推帧失败")


__all__ = ["Extension"]
