# -*- coding: utf-8 -*-
"""Kit 侧最小 WebSocket 客户端（仅标准库，不依赖 Isaac Sim 未提供的第三方包）。

负责把心跳、相机帧、资产状态推送到 isaacsim_playgroud_service 的 `/ws/v1/service`；
连接不可用时调用方回退到 REST。控制命令的执行仍以服务端队列为准，WS 的
`commands` 事件只用于通知，避免队列轮询与 WS 订阅重复执行。
"""

from __future__ import annotations

import base64
import json
import logging
import os
import queue
import select
import socket
import ssl
import struct
import threading
import time
import urllib.parse
from collections.abc import Callable
from typing import Any

LOGGER = logging.getLogger("isaacsim_playgroud.ws_client")


class ServiceSocket:
    """后台线程维护的 WS 连接；所有网络操作不阻塞仿真主循环。"""

    def __init__(
        self,
        http_url: str,
        session_id: str,
        mode: str = "external",
        on_command: Callable[[dict[str, Any]], None] | None = None,
        on_cancel: Callable[[dict[str, Any]], None] | None = None,
        on_viewport: Callable[[dict[str, Any]], None] | None = None,
    ) -> None:
        parsed = urllib.parse.urlsplit(http_url.rstrip("/"))
        scheme = "wss" if parsed.scheme == "https" else "ws"
        query = urllib.parse.urlencode({"role": "kit", "session_id": session_id})
        self._url = f"{scheme}://{parsed.netloc}/ws/v1/service?{query}"
        self._host = parsed.hostname or "127.0.0.1"
        self._port = parsed.port or (443 if scheme == "wss" else 80)
        self._session_id = session_id
        self._mode = mode
        self._sock: socket.socket | None = None
        self._connected = threading.Event()
        self._stop = threading.Event()
        self._outbox: queue.Queue[dict[str, Any]] = queue.Queue(maxsize=64)
        self._callback_lock = threading.Lock()
        self._preview_callback: Callable[[int], None] | None = None
        self._preview_fps: int | None = None
        self._command_callback: Callable[[dict[str, Any]], None] | None = on_command
        self._cancel_callback: Callable[[dict[str, Any]], None] | None = on_cancel
        self._viewport_callback: Callable[[dict[str, Any]], None] | None = on_viewport
        threading.Thread(target=self._run, name="isaacsim-service-ws", daemon=True).start()

    def set_preview_callback(self, callback: Callable[[int], None]) -> None:
        """注册预览帧率回调；若连接后已收到过帧率，立即补调一次，避免错过初始下发。"""
        with self._callback_lock:
            self._preview_callback = callback
            pending = self._preview_fps
        if pending is not None:
            self._invoke_preview(callback, pending)

    def set_command_callback(self, callback: Callable[[dict[str, Any]], None]) -> None:
        """注册 WS 下发命令回调（payload 为服务端 ``commands`` 主题的 data）。"""
        with self._callback_lock:
            self._command_callback = callback

    def set_cancel_callback(self, callback: Callable[[dict[str, Any]], None]) -> None:
        """注册 WS 取消命令回调。"""
        with self._callback_lock:
            self._cancel_callback = callback

    def set_viewport_callback(self, callback: Callable[[dict[str, Any]], None]) -> None:
        """注册主视角交互回调（拖动/缩放）。"""
        with self._callback_lock:
            self._viewport_callback = callback

    def _invoke_preview(self, callback: Callable[[int], None], fps: int) -> None:
        try:
            callback(fps)
        except Exception:  # noqa: BLE001 - 推流帧率切换失败不应中断 WS 连接
            LOGGER.exception("应用预览帧率失败：%d", fps)

    def connected(self) -> bool:
        return self._connected.is_set()

    def send(self, kind: str, payload: dict[str, Any] | None = None) -> bool:
        """仅入队；返回 False 表示队列已满（慢消费者保护）。"""
        message = {
            "type": kind,
            "session_id": self._session_id,
            "request_id": f"{time.time_ns()}",
            "ts": time.time(),
            "payload": payload or {},
        }
        try:
            self._outbox.put_nowait(message)
            return True
        except queue.Full:
            return False

    def heartbeat(self, cameras: list[str], pid: int | None = None, host: str = "") -> bool:
        return self.send("heartbeat", {
            "pid": pid if pid is not None else os.getpid(),
            "host": host or socket.gethostname(),
            "mode": self._mode,
            "cameras": list(cameras),
            # 声明支持 WS 直接下发命令与作业回报协议（服务端据此选择 WS 派发）。
            "supports_ws_dispatch": True,
            "protocol": 2,
        })

    def report_job(self, event: str, payload: dict[str, Any]) -> bool:
        """回报命令作业状态：event 为 accepted/started/progress/completed/failed/canceled。"""
        return self.send(f"command.{event}", payload)

    def heartbeat_off(self) -> bool:
        return self.send("heartbeat.off")

    def frame(self, camera: str, jpeg: bytes) -> bool:
        if len(jpeg) > 4 * 1024 * 1024:
            return False
        return self.send("telemetry.frame", {
            "camera": camera, "jpeg": base64.b64encode(jpeg).decode("ascii"),
        })

    def assets(self, assets: list[dict[str, Any]]) -> bool:
        return self.send("telemetry.assets", {"assets": assets})

    def close(self) -> None:
        self._stop.set()
        self._connected.clear()
        sock, self._sock = self._sock, None
        if sock is not None:
            try:
                sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            try:
                sock.close()
            except OSError:
                pass

    # ------------------------------------------------------------------
    # 连接维护
    # ------------------------------------------------------------------
    def _run(self) -> None:
        while not self._stop.is_set():
            try:
                self._connect()
                self._pump()
            except Exception as exc:  # noqa: BLE001 - 网络异常只记录，断线重连
                LOGGER.debug("服务 WS 连接异常：%s", exc)
            finally:
                self._connected.clear()
                sock, self._sock = self._sock, None
                if sock is not None:
                    try:
                        sock.close()
                    except OSError:
                        pass
            if not self._stop.wait(2.0):
                continue

    def _connect(self) -> None:
        parsed = urllib.parse.urlsplit(self._url)
        sock = socket.create_connection((self._host, self._port), timeout=3.0)
        if parsed.scheme == "wss":
            sock = ssl.create_default_context().wrap_socket(sock, server_hostname=self._host)
        sock.settimeout(3.0)
        key = base64.b64encode(os.urandom(16)).decode("ascii")
        path = urllib.parse.urlunsplit(("", "", parsed.path, parsed.query, ""))
        request = (
            f"GET {path} HTTP/1.1\r\n"
            f"Host: {self._host}:{self._port}\r\n"
            "Upgrade: websocket\r\n"
            "Connection: Upgrade\r\n"
            f"Sec-WebSocket-Key: {key}\r\n"
            "Sec-WebSocket-Version: 13\r\n\r\n"
        )
        sock.sendall(request.encode("ascii"))
        buffer = b""
        while b"\r\n\r\n" not in buffer:
            chunk = sock.recv(4096)
            if not chunk:
                raise ConnectionError("WS 握手无响应")
            buffer += chunk
        head, _, rest = buffer.partition(b"\r\n\r\n")
        if b" 101 " not in head.split(b"\r\n", 1)[0]:
            raise ConnectionError(f"WS 握手失败: {head[:120]!r}")
        self._sock = sock
        self._connected.set()
        self.heartbeat([])
        LOGGER.info("已连接服务 WS：%s", self._url)

    def _pump(self) -> None:
        sock = self._sock
        if sock is None:
            return
        pending = b""
        while not self._stop.is_set():
            while True:
                try:
                    message = self._outbox.get_nowait()
                except queue.Empty:
                    break
                self._send_text(json.dumps(message, ensure_ascii=False))
            readable, _, _ = select.select([sock], [], [], 0.1)
            if not readable:
                continue
            chunk = sock.recv(65536)
            if not chunk:
                raise ConnectionError("WS 连接已关闭")
            pending += chunk
            while True:
                result = self._decode_frame(pending)
                if result is None:
                    break
                frame, consumed = result
                pending = pending[consumed:]
                opcode, payload = frame
                if opcode == 0x8:
                    raise ConnectionError("服务端关闭 WS")
                if opcode == 0x9:
                    self._send_frame(0xA, payload)
                elif opcode == 0x1:
                    self._on_message(payload)

    def _on_message(self, payload: bytes) -> None:
        try:
            message = json.loads(payload.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            return
        if not isinstance(message, dict):
            return
        kind = message.get("type") or message.get("topic")
        if kind == "commands":
            data = message.get("data")
            if isinstance(data, dict):
                self._on_command_event(data)
            return
        if kind == "command.dispatch":
            data = message.get("payload") or message.get("data")
            if isinstance(data, dict):
                self._invoke_command(data)
            return
        if kind == "command.request":
            # 旧通知：命令以服务端队列为唯一执行入口，此处只记录通知，避免双份执行。
            LOGGER.info("收到命令通知：%s", message.get("payload"))
        elif kind == "preview":
            payload = message.get("payload") or message.get("data") or {}
            if not isinstance(payload, dict):
                return
            try:
                fps = int(payload.get("fps"))
            except (TypeError, ValueError):
                return
            with self._callback_lock:
                self._preview_fps = fps
                callback = self._preview_callback
            if callback is not None:
                self._invoke_preview(callback, fps)
        elif kind == "viewport":
            payload = message.get("payload") or message.get("data") or {}
            if isinstance(payload, dict):
                self._invoke_viewport(payload)

    def _invoke_viewport(self, data: dict[str, Any]) -> None:
        with self._callback_lock:
            callback = self._viewport_callback
        if callback is None:
            return
        try:
            callback(dict(data))
        except Exception:  # noqa: BLE001 - 交互异常不能中断 WS 接收线程
            LOGGER.exception("处理 WS 视口交互失败")

    def _on_command_event(self, data: dict[str, Any]) -> None:
        event = str(data.get("event") or "")
        if event == "dispatched" and isinstance(data.get("command"), dict):
            self._invoke_command(data)
        elif event == "cancel":
            self._invoke_cancel(data)

    def _invoke_command(self, data: dict[str, Any]) -> None:
        with self._callback_lock:
            callback = self._command_callback
        if callback is None:
            return
        try:
            callback(dict(data))
        except Exception:  # noqa: BLE001 - 回调异常不能中断 WS 接收线程
            LOGGER.exception("处理 WS 下发命令失败")

    def _invoke_cancel(self, data: dict[str, Any]) -> None:
        with self._callback_lock:
            callback = self._cancel_callback
        if callback is None:
            return
        try:
            callback(dict(data))
        except Exception:  # noqa: BLE001
            LOGGER.exception("处理 WS 取消命令失败")

    def _send_text(self, text: str) -> None:
        self._send_frame(0x1, text.encode("utf-8"))

    def _send_frame(self, opcode: int, payload: bytes) -> None:
        sock = self._sock
        if sock is None:
            return
        mask = os.urandom(4)
        length = len(payload)
        if length < 126:
            header = bytes([0x80 | opcode, 0x80 | length])
        elif length < 65536:
            header = bytes([0x80 | opcode, 0x80 | 126]) + struct.pack("!H", length)
        else:
            header = bytes([0x80 | opcode, 0x80 | 127]) + struct.pack("!Q", length)
        masked = bytes(byte ^ mask[index % 4] for index, byte in enumerate(payload))
        sock.sendall(header + mask + masked)

    @staticmethod
    def _decode_frame(buffer: bytes) -> tuple[tuple[int, bytes], int] | None:
        if len(buffer) < 2:
            return None
        opcode = buffer[0] & 0x0F
        masked = bool(buffer[1] & 0x80)
        length = buffer[1] & 0x7F
        offset = 2
        if length == 126:
            if len(buffer) < offset + 2:
                return None
            length = struct.unpack("!H", buffer[offset:offset + 2])[0]
            offset += 2
        elif length == 127:
            if len(buffer) < offset + 8:
                return None
            length = struct.unpack("!Q", buffer[offset:offset + 8])[0]
            offset += 8
        mask = b""
        if masked:
            if len(buffer) < offset + 4:
                return None
            mask = buffer[offset:offset + 4]
            offset += 4
        if len(buffer) < offset + length:
            return None
        payload = buffer[offset:offset + length]
        if masked:
            payload = bytes(byte ^ mask[index % 4] for index, byte in enumerate(payload))
        return (opcode, payload), offset + length
