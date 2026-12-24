# -*- coding: utf-8 -*-
"""心跳租约与资产清单的周期性 HTTP/WS 回报。"""

from __future__ import annotations

import json
import os
import socket
import time
import urllib.parse
import urllib.request


from .constants import (
    LOGGER,
    REPORT_TIMEOUT_S,
    REPORT_RETRY_INTERVAL_S,
    HEARTBEAT_INTERVAL_S,
    HEARTBEAT_TIMEOUT_S,
    VIEWPORT_CAMERA_ID,
)
from .host import RuntimeHost


class TelemetryMixin(RuntimeHost):
    """遥测 Mixin：向服务回报心跳与装配资产清单（节流、签名去重）。"""

    def _heartbeat_if_needed(self, now: float) -> None:
        """向服务续租 live 会话；失败静默重试，不影响仿真主循环。"""
        if now < self._next_heartbeat_at:
            return
        self._next_heartbeat_at = now + HEARTBEAT_INTERVAL_S
        payload = {
            "session_id": self._session_id,
            "pid": os.getpid(),
            "host": socket.gethostname(),
            "mode": self._live_mode,
            "cameras": sorted(
                set(self._cameras)
                | (
                    {VIEWPORT_CAMERA_ID}
                    if self._viewport_fallback or self._active_viewport() is not None
                    else set()
                )
            ),
            "active": True,
            "supports_ws_dispatch": True,
            "protocol": 2,
        }
        if self._service_socket is not None and self._service_socket.heartbeat(
            payload["cameras"], payload["pid"], payload["host"]
        ) and self._service_socket.connected():
            return
        try:
            request = urllib.request.Request(
                f"{self._catalog_url}/runtime/heartbeat",
                data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with self._opener.open(request, timeout=HEARTBEAT_TIMEOUT_S) as response:
                response.read()
        except Exception as exc:  # noqa: BLE001 - 服务可能尚未就绪或异机不可达
            LOGGER.debug("会话心跳上报失败：%s", exc)

    def _report_assets_if_needed(self) -> None:
        signature = json.dumps(self._assets, sort_keys=True, ensure_ascii=False)
        if signature == self._report_signature and self._report_ok:
            return
        now = time.monotonic()
        if now - self._last_report_at < REPORT_RETRY_INTERVAL_S:
            return
        self._last_report_at = now
        payload = {"session_id": self._session_id, "assets": self._assets}
        if self._service_socket is not None and self._service_socket.assets(
            self._assets
        ) and self._service_socket.connected():
            self._report_signature = signature
            self._report_ok = True
            return
        try:
            request = urllib.request.Request(
                f"{self._catalog_url}/runtime/assets",
                data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with self._opener.open(request, timeout=REPORT_TIMEOUT_S) as response:
                response.read()
            self._report_signature = signature
            self._report_ok = True
        except Exception as exc:  # noqa: BLE001 - 回报失败静默重试，不影响仿真
            self._report_ok = False
            LOGGER.debug("会话资产状态回报失败：%s", exc)
