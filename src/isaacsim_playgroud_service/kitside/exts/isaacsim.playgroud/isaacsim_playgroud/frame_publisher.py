# -*- coding: utf-8 -*-
"""把相机帧推给 isaacsim_playgroud_service，供内建网页端预览。

真实帧只存在于 Kit 进程内（USD 相机 + Replicator rgb annotator / 主窗口视口），由会话控制器读取。
两条推送通道并行：

* WebRTC（首选）：每路相机一个 ffmpeg 子进程，把 RGB 原始帧编码为 H.264 后经 RTSP(TCP)
  推到服务托管的 MediaMTX（``ISAACSIM_WEBRTC_RTSP_URL``，默认 ``rtsp://127.0.0.1:8554``），
  浏览器经 WHEP 直接播放视频流；写入在独立线程完成，最新帧覆盖旧帧，不阻塞仿真主循环。
* JPEG 兜底：优先走 WS ``telemetry.frame``，未连接时回退到 REST ``/frames``；节流编码，
  仅在 WebRTC 不可用或连接失败时由网页端使用。服务不可达时只丢弃，不影响仿真画面。
"""

from __future__ import annotations

import base64
import json
import logging
import os
import re
import shutil
import subprocess
import threading
import time
import urllib.request
from io import BytesIO
from typing import Any

import numpy as np

LOGGER = logging.getLogger("isaacsim_playgroud.frame_publisher")

WEBRTC_FPS_DEFAULT = 30
WEBRTC_FPS_MIN = 1
WEBRTC_FPS_MAX = 120
_SAFE_PART = re.compile(r"[^A-Za-z0-9_.-]+")


def _clamp_fps(value: Any) -> int:
    """把任意输入归一化为 1..120 的整数帧率；非法值回退默认值。"""
    try:
        fps = int(round(float(value)))
    except (TypeError, ValueError):
        fps = WEBRTC_FPS_DEFAULT
    return max(WEBRTC_FPS_MIN, min(WEBRTC_FPS_MAX, fps))


def _encode_jpeg(frame: Any, max_size: int = 640, quality: int = 80) -> bytes:
    """RGB ndarray → JPEG；预览不需要原始分辨率，限制长边以控制 POST 体积。"""
    from PIL import Image

    image = Image.fromarray(frame).convert("RGB")
    image.thumbnail((max_size, max_size))
    stream = BytesIO()
    image.save(stream, format="JPEG", quality=quality, optimize=True)
    return stream.getvalue()


def _webrtc_stream_path(session_id: str, camera: str) -> str:
    """MediaMTX 路径名；必须与服务端 ``domain/webrtc.py::stream_path`` 保持一致。"""
    def _safe(part: str) -> str:
        cleaned = _SAFE_PART.sub("_", part).strip("._")
        return cleaned or "stream"

    return f"{_safe(session_id)}__{_safe(camera)}"


def _ffmpeg_command(ffmpeg: str, width: int, height: int, fps: int, url: str) -> list[str]:
    """rawvideo(rgb24, stdin) → H.264 baseline（yuv420p, 无 B 帧）→ RTSP(TCP)。"""
    gop = max(1, fps)
    return [
        ffmpeg,
        "-hide_banner",
        "-loglevel",
        "error",
        "-f",
        "rawvideo",
        "-pix_fmt",
        "rgb24",
        "-s",
        f"{width}x{height}",
        "-r",
        str(fps),
        "-i",
        "-",
        "-an",
        "-c:v",
        "libx264",
        "-preset",
        "ultrafast",
        "-tune",
        "zerolatency",
        "-profile:v",
        "baseline",
        "-pix_fmt",
        "yuv420p",
        "-g",
        str(gop),
        "-keyint_min",
        str(gop),
        "-x264-params",
        "repeat-headers=1",
        "-f",
        "rtsp",
        "-rtsp_transport",
        "tcp",
        url,
    ]


class _WebRtcStream:
    """单路相机的 ffmpeg 推流器：按目标帧率出帧、进程退出后自动重连。"""

    def __init__(
        self,
        camera: str,
        url: str,
        ffmpeg: str,
        width: int,
        height: int,
        fps: int,
    ) -> None:
        self.camera = camera
        self.url = url
        self.ffmpeg = ffmpeg
        self.width = width
        self.height = height
        self.fps = _clamp_fps(fps)
        self.frames_sent = 0
        self._cond = threading.Condition()
        self._slot: np.ndarray | None = None
        self._last_frame: np.ndarray | None = None
        self._stop = threading.Event()
        self._proc: subprocess.Popen[bytes] | None = None
        self._spawned_fps = 0
        self._next_send_at = 0.0
        self._thread = threading.Thread(
            target=self._run, name=f"webrtc-stream-{camera}", daemon=True
        )
        self._thread.start()

    def submit(self, frame: np.ndarray) -> None:
        with self._cond:
            self._slot = frame
            self._cond.notify()

    def set_fps(self, fps: int) -> None:
        """切换目标帧率；推流线程会在下一轮循环用新帧率重启 ffmpeg。"""
        with self._cond:
            value = _clamp_fps(fps)
            if value == self.fps:
                return
            self.fps = value
            self._cond.notify_all()

    def close(self) -> None:
        self._stop.set()
        with self._cond:
            self._slot = None
            self._cond.notify_all()
        self._thread.join(timeout=3.0)
        if self._thread.is_alive():
            self._terminate()

    # ------------------------------------------------------------------
    # 推流线程
    # ------------------------------------------------------------------
    def _spawn(self) -> None:
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
        self._proc = subprocess.Popen(
            _ffmpeg_command(self.ffmpeg, self.width, self.height, self.fps, self.url),
            stdin=subprocess.PIPE,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=flags,
        )
        self._spawned_fps = self.fps
        self._next_send_at = 0.0
        LOGGER.info(
            "WebRTC 推流已启动：%s -> %s (%dx%d@%dfps)",
            self.camera,
            self.url,
            self.width,
            self.height,
            self.fps,
        )

    def _terminate(self) -> None:
        proc, self._proc = self._proc, None
        self._spawned_fps = 0
        if proc is None:
            return
        try:
            if proc.stdin is not None:
                proc.stdin.close()
        except OSError:
            pass
        try:
            proc.terminate()
            proc.wait(timeout=2.0)
        except (OSError, subprocess.SubprocessError):
            try:
                proc.kill()
                proc.wait(timeout=2.0)
            except (OSError, subprocess.SubprocessError):
                pass

    def _take_frame(self, timeout: float) -> np.ndarray | None:
        with self._cond:
            if self._slot is None and not self._stop.is_set() and timeout > 0:
                self._cond.wait(timeout)
            frame, self._slot = self._slot, None
            return frame

    def _run(self) -> None:
        backoff = 1.0
        try:
            while not self._stop.is_set():
                proc = self._proc
                if proc is None or proc.poll() is not None or self._spawned_fps != self.fps:
                    switching = (
                        proc is not None
                        and proc.poll() is None
                        and bool(self._spawned_fps)
                        and self._spawned_fps != self.fps
                    )
                    if proc is not None:
                        if switching:
                            LOGGER.info(
                                "WebRTC 推流帧率切换：%s %d -> %dfps",
                                self.camera,
                                self._spawned_fps,
                                self.fps,
                            )
                        else:
                            LOGGER.info("WebRTC 推流进程已退出（%s），稍后重连", self.camera)
                        self._terminate()
                        if not switching and self._stop.wait(0.5):
                            break
                    try:
                        self._spawn()
                        backoff = 1.0
                    except Exception as exc:  # noqa: BLE001 - 单路推流失败不影响仿真
                        LOGGER.warning("启动 ffmpeg WebRTC 推流失败（%s）：%s", self.camera, exc)
                        if self._stop.wait(backoff):
                            break
                        backoff = min(10.0, backoff * 2.0)
                        continue
                # 用短超时取最新帧并保留为 last_frame：源帧率低于目标帧率时重复上一帧，
                # 保证输出维持在设定的目标帧率。已有上一帧时不再阻塞等新帧，否则会拖低帧率。
                frame = self._take_frame(0.0 if self._last_frame is not None else 0.05)
                if frame is not None:
                    self._last_frame = frame
                if self._last_frame is None:
                    continue
                self._wait_next_frame_slot()
                if self._stop.is_set():
                    break
                if self._spawned_fps != self.fps:
                    continue
                newer = self._take_frame(0.0)
                if newer is not None:
                    self._last_frame = newer
                frame = self._last_frame
                proc = self._proc
                if proc is None or proc.stdin is None:
                    continue
                try:
                    proc.stdin.write(frame.tobytes())
                    proc.stdin.flush()
                    # Windows 上 time.monotonic() 只有约 15.6ms 粒度，帧间隔计时必须用 perf_counter。
                    now = time.perf_counter()
                    period = 1.0 / max(1, self._spawned_fps or self.fps)
                    self._next_send_at = (
                        now + period if self._next_send_at <= 0
                        else max(self._next_send_at + period, now)
                    )
                    self.frames_sent += 1
                except (BrokenPipeError, OSError, ValueError):
                    LOGGER.info("WebRTC 推流管道断开（%s），稍后重连", self.camera)
                    self._terminate()
                    if self._stop.wait(1.0):
                        break
        finally:
            self._terminate()

    def _wait_next_frame_slot(self) -> None:
        """等到下一帧发送时刻；分片等待以便及时响应停止或帧率切换。

        不用 Condition.wait 计时：Windows 上它的定时粒度约 15.6ms，会让 30fps 等高帧率实际偏低。
        """
        while not self._stop.is_set() and self._spawned_fps == self.fps:
            if self._next_send_at <= 0:
                return
            remaining = self._next_send_at - time.perf_counter()
            if remaining <= 0:
                return
            time.sleep(min(remaining, 0.01))


class WebRtcPublisher:
    """把各路相机帧经 ffmpeg 推到 MediaMTX；ffmpeg 缺失或禁用时整体关闭。"""

    def __init__(self) -> None:
        self._session_id = os.environ.get("ISAACSIM_SESSION_ID", "").strip()
        raw_enabled = os.environ.get("ISAACSIM_WEBRTC_ENABLED", "1").strip().lower()
        self._enabled = bool(self._session_id) and raw_enabled not in {"0", "false", "no", "off"}
        self._rtsp_base = (
            os.environ.get("ISAACSIM_WEBRTC_RTSP_URL", "").strip() or "rtsp://127.0.0.1:8554"
        ).rstrip("/")
        try:
            fps = int(float(os.environ.get("ISAACSIM_WEBRTC_FPS", str(WEBRTC_FPS_DEFAULT))))
        except ValueError:
            fps = WEBRTC_FPS_DEFAULT
        self._fps = _clamp_fps(fps)
        self._ffmpeg = os.environ.get("ISAACSIM_FFMPEG_BIN", "").strip() or (shutil.which("ffmpeg") or "")
        self._streams: dict[str, _WebRtcStream] = {}
        self._lock = threading.Lock()
        if not self._enabled:
            LOGGER.info("WebRTC 相机推流已禁用")
        elif not self._ffmpeg:
            self._enabled = False
            LOGGER.warning("未找到 ffmpeg，WebRTC 相机推流已禁用（预览回退为 JPEG 推帧）")
        else:
            LOGGER.info(
                "WebRTC 相机推流已启用：%s -> %s (%dfps)", self._session_id, self._rtsp_base, self._fps
            )

    @property
    def enabled(self) -> bool:
        return self._enabled

    @property
    def fps(self) -> int:
        return self._fps

    def set_fps(self, fps: int) -> int:
        """切换推流帧率（1..120）；各推流线程会用新帧率重启 ffmpeg，不重建推流器。"""
        value = _clamp_fps(fps)
        with self._lock:
            if value == self._fps:
                return value
            previous, self._fps = self._fps, value
            streams = list(self._streams.values())
        for stream in streams:
            stream.set_fps(value)
        LOGGER.info("WebRTC 相机推流帧率切换：%d -> %dfps", previous, value)
        return value

    def publish(self, frames: dict[str, Any]) -> None:
        if not self._enabled or not frames:
            return
        for name, frame in frames.items():
            try:
                array = np.asarray(frame)
                if array.ndim != 3 or array.shape[2] < 3 or array.shape[0] <= 0 or array.shape[1] <= 0:
                    continue
                height, width = int(array.shape[0]), int(array.shape[1])
                # 独立拷贝：标注器/传感器缓冲区下一帧会被复用，写入线程需要稳定的数据。
                owned = np.array(array[..., :3], dtype=np.uint8, copy=True, order="C")
            except Exception as exc:  # noqa: BLE001 - 单路相机失败不应拖垮其它路
                LOGGER.debug("相机 %s 的 WebRTC 帧无效：%s", name, exc)
                continue
            with self._lock:
                stream = self._streams.get(name)
                if stream is not None and (stream.width != width or stream.height != height):
                    stream.close()
                    self._streams.pop(name, None)
                    stream = None
                if stream is None:
                    try:
                        stream = _WebRtcStream(
                            camera=name,
                            url=f"{self._rtsp_base}/{_webrtc_stream_path(self._session_id, name)}",
                            ffmpeg=self._ffmpeg,
                            width=width,
                            height=height,
                            fps=self._fps,
                        )
                    except Exception as exc:  # noqa: BLE001
                        LOGGER.warning("创建 WebRTC 推流失败（%s）：%s", name, exc)
                        continue
                    self._streams[name] = stream
            stream.submit(owned)

    def close(self) -> None:
        with self._lock:
            streams = list(self._streams.values())
            self._streams.clear()
        for stream in streams:
            stream.close()


class FramePublisher:
    """单实例后台推帧器；无会话 ID 时整体禁用。"""

    def __init__(self) -> None:
        self._session_id = os.environ.get("ISAACSIM_SESSION_ID", "").strip()
        self._catalog_url = (os.environ.get("ISAACSIM_SERVICE_URL") or os.environ.get("ISAACSIM_CATALOG_URL") or "http://127.0.0.1:18100").rstrip("/") + "/api/v1"
        self._interval = max(0.1, float(os.environ.get("ISAACSIM_PREVIEW_INTERVAL_S", "0.2")))
        self._lock = threading.Lock()
        self._pending: dict[str, Any] | None = None
        self._last_enqueue = 0.0
        self._last_encoded: dict[str, str] = {}
        self._enabled = bool(self._session_id)
        self._opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        if self._enabled:
            threading.Thread(target=self._run, name="isaacsim-frame-publisher", daemon=True).start()
            LOGGER.info("相机预览推帧已启用：session=%s -> %s", self._session_id, self._catalog_url)

    def publish(self, frames: dict[str, Any], service_socket: Any = None) -> None:
        """由会话控制器调用；只在节流窗口内编码并覆盖待发送帧。"""
        if not self._enabled or not frames:
            return
        now = time.monotonic()
        if now - self._last_enqueue < self._interval:
            return
        self._last_enqueue = now

        encoded: dict[str, str] = {}
        for name, frame in frames.items():
            try:
                encoded[name] = base64.b64encode(_encode_jpeg(frame)).decode("ascii")
            except Exception as exc:  # noqa: BLE001 - 单路相机失败不应拖垮其它路
                LOGGER.warning("相机 %s 预览编码失败：%s", name, exc)
        if not encoded:
            return
        changed = {
            name: payload
            for name, payload in encoded.items()
            if self._last_encoded.get(name) != payload
        }
        if not changed:
            return
        if service_socket is not None and service_socket.connected():
            for name, jpeg_b64 in changed.items():
                if service_socket.send("telemetry.frame", {
                    "camera": name, "jpeg": jpeg_b64,
                }):
                    self._last_encoded[name] = jpeg_b64
            return
        with self._lock:
            self._pending = {"session_id": self._session_id, "frames": changed}
        self._last_encoded.update(changed)

    def _run(self) -> None:
        while True:
            with self._lock:
                payload = self._pending
                self._pending = None
            if payload is not None:
                try:
                    request = urllib.request.Request(
                        f"{self._catalog_url}/frames",
                        data=json.dumps(payload).encode("utf-8"),
                        headers={"Content-Type": "application/json"},
                        method="POST",
                    )
                    with self._opener.open(request, timeout=1.0) as response:
                        response.read()
                except Exception as exc:  # noqa: BLE001 - 预览失败必须静默
                    LOGGER.debug("相机预览推帧失败：%s", exc)
            time.sleep(0.05)


_publisher: FramePublisher | None = None
_webrtc_publisher: WebRtcPublisher | None = None
_publisher_lock = threading.Lock()


def _ensure_webrtc_publisher() -> WebRtcPublisher:
    global _webrtc_publisher
    with _publisher_lock:
        if _webrtc_publisher is None:
            _webrtc_publisher = WebRtcPublisher()
        return _webrtc_publisher


def set_webrtc_fps(fps: int) -> int:
    """接收服务端下发的推流帧率（1..120）；推流器尚未创建时按该帧率初始化。"""
    value = _clamp_fps(fps)
    _ensure_webrtc_publisher().set_fps(value)
    return value


def publish_frames(frames: dict[str, Any], service_socket: Any = None) -> None:
    """供会话控制器每帧调用；首次调用时按当前环境初始化单例。"""
    global _publisher
    if not frames:
        return
    if _publisher is None:
        with _publisher_lock:
            if _publisher is None:
                _publisher = FramePublisher()
    _publisher.publish(frames, service_socket)
    _ensure_webrtc_publisher().publish(frames)


def shutdown_publisher() -> None:
    """关闭 ffmpeg 推流子进程（扩展/会话退出时调用）。"""
    global _webrtc_publisher
    with _publisher_lock:
        publisher, _webrtc_publisher = _webrtc_publisher, None
    if publisher is not None:
        publisher.close()
