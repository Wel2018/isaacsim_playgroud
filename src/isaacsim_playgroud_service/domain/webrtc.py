"""WebRTC 相机预览：托管 MediaMTX，并把 WHEP 播放信息提供给网页端。

Kit 扩展用 ffmpeg 把相机帧编码为 H.264 推到 ``rtsp://127.0.0.1:<rtsp_port>/<流名>``；
本服务启动时拉起 ``runtime/mediamtx`` 组件，由它在 ``<web_port>`` 上通过 WHEP 把同一路流
以 WebRTC 发给浏览器。端口上已有外部 MediaMTX 时直接复用，不重复拉起也不终止它。
"""

from __future__ import annotations

import logging
import re
import socket
import subprocess
import time
from pathlib import Path
from typing import Any, Iterable

from ..config import (
    is_windows,
    mediamtx_bin,
    webrtc_dir,
    webrtc_enabled,
    webrtc_public_host,
    webrtc_rtsp_port,
    webrtc_udp_port,
    webrtc_web_port,
)

LOGGER = logging.getLogger("isaacsim_playgroud_service.webrtc")

_SAFE_PART = re.compile(r"[^A-Za-z0-9_.-]+")


def _safe_part(value: str) -> str:
    cleaned = _SAFE_PART.sub("_", value).strip("._")
    return cleaned or "stream"


def stream_path(session_id: str, camera: str) -> str:
    """MediaMTX 路径名；Kit 侧 ``frame_publisher`` 必须使用相同规则。"""
    return f"{_safe_part(session_id)}__{_safe_part(camera)}"


def render_mediamtx_config(*, log_file: Path, rtsp_port: int, web_port: int, udp_port: int) -> str:
    """只保留 RTSP 推流与 WebRTC 播放，关闭 RTMP/HLS/SRT/MoQ 等额外端口。"""
    log_text = str(log_file).replace("\\", "/").replace('"', '\\"')
    return "\n".join([
        "logLevel: info",
        "logDestinations: [file]",
        f'logFile: "{log_text}"',
        "logStructured: false",
        "readTimeout: 10s",
        "writeTimeout: 10s",
        "api: false",
        "metrics: false",
        "pprof: false",
        "rtsp: true",
        "rtspTransports: [tcp]",
        f"rtspAddress: :{rtsp_port}",
        "rtmp: false",
        "hls: false",
        "webrtc: true",
        f"webrtcAddress: :{web_port}",
        'webrtcAllowOrigins: ["*"]',
        f"webrtcLocalUDPAddress: :{udp_port}",
        'webrtcLocalTCPAddress: ""',
        "srt: false",
        "moq: false",
        "authInternalUsers:",
        "  - user: any",
        "    pass:",
        "    ips: []",
        "    permissions:",
        "      - action: publish",
        "      - action: read",
        "paths:",
        "  all_others:",
        "",
    ])


def _port_open(host: str, port: int, timeout: float = 0.3) -> bool:
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


class MediamtxManager:
    """托管一个 MediaMTX 子进程；启动失败但端口已有服务时视为外部实例。"""

    def __init__(self) -> None:
        self._process: subprocess.Popen[bytes] | None = None
        self._mode = "disabled"
        self._error = ""
        self._config_path: Path | None = None

    @property
    def mode(self) -> str:
        return self._mode

    def ready(self) -> bool:
        if not webrtc_enabled():
            return False
        process = self._process
        if process is not None and process.poll() is None:
            return True
        if self._mode == "external":
            return _port_open("127.0.0.1", webrtc_web_port())
        return False

    def start(self) -> dict[str, Any]:
        if not webrtc_enabled():
            self._mode = "disabled"
            LOGGER.info("WebRTC 预览已禁用（ISAACSIM_WEBRTC_ENABLED=0）")
            return self.describe()
        web_port = webrtc_web_port()
        rtsp_port = webrtc_rtsp_port()
        if _port_open("127.0.0.1", web_port) and _port_open("127.0.0.1", rtsp_port):
            self._mode = "external"
            self._error = ""
            LOGGER.info(
                "检测到已有 MediaMTX 在监听 rtsp:%d / webrtc:%d，复用外部实例", rtsp_port, web_port
            )
            return self.describe()
        binary = mediamtx_bin()
        if binary is None:
            self._mode = "disabled"
            self._error = "未找到 runtime/mediamtx 可执行文件"
            LOGGER.warning("WebRTC 预览不可用：%s（网页端回退为 JPEG 帧预览）", self._error)
            return self.describe()
        directory = webrtc_dir().resolve()
        try:
            directory.mkdir(parents=True, exist_ok=True)
            config_path = directory / "mediamtx.yml"
            log_file = directory / "mediamtx.log"
            config_path.write_text(
                render_mediamtx_config(
                    log_file=log_file,
                    rtsp_port=rtsp_port,
                    web_port=web_port,
                    udp_port=webrtc_udp_port(),
                ),
                encoding="utf-8",
            )
        except OSError as exc:
            self._mode = "disabled"
            self._error = f"写入 MediaMTX 配置失败: {exc}"
            LOGGER.warning("WebRTC 预览不可用：%s", self._error)
            return self.describe()
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if is_windows() else 0
        try:
            process = subprocess.Popen(
                [str(binary), str(config_path)],
                cwd=str(directory),
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                creationflags=flags,
            )
        except OSError as exc:
            self._mode = "disabled"
            self._error = f"启动 MediaMTX 失败: {exc}"
            LOGGER.warning("WebRTC 预览不可用：%s", self._error)
            return self.describe()
        # 等它绑定端口；进程提前退出说明端口冲突或二进制不可用。
        deadline = time.monotonic() + 2.0
        while time.monotonic() < deadline:
            if process.poll() is not None or _port_open("127.0.0.1", web_port):
                break
            time.sleep(0.05)
        if process.poll() is None and _port_open("127.0.0.1", web_port):
            self._process = process
            self._config_path = config_path
            self._mode = "managed"
            self._error = ""
            LOGGER.info(
                "MediaMTX 已启动：rtsp:%d / webrtc:%d（配置 %s）", rtsp_port, web_port, config_path
            )
            return self.describe()
        returncode = process.poll()
        if returncode is not None:
            LOGGER.warning("MediaMTX 启动后退出（code=%s）", returncode)
        else:
            self._terminate_process(process)
        if _port_open("127.0.0.1", web_port):
            self._mode = "external"
            self._error = ""
            LOGGER.info("复用已在监听 webrtc:%d 的外部 MediaMTX 实例", web_port)
        else:
            self._mode = "disabled"
            self._error = f"MediaMTX 未能监听 webrtc:{web_port}"
            LOGGER.warning("WebRTC 预览不可用：%s（网页端回退为 JPEG 帧预览）", self._error)
        return self.describe()

    def stop(self) -> None:
        process, self._process = self._process, None
        if process is not None:
            self._terminate_process(process)
            LOGGER.info("MediaMTX 已停止")
        if self._mode == "managed":
            self._mode = "disabled"

    @staticmethod
    def _terminate_process(process: subprocess.Popen[bytes]) -> None:
        try:
            process.terminate()
            process.wait(timeout=5.0)
        except (OSError, subprocess.SubprocessError):
            try:
                process.kill()
                process.wait(timeout=2.0)
            except (OSError, subprocess.SubprocessError):
                pass

    def describe(self, session_id: str = "", cameras: Iterable[str] = ()) -> dict[str, Any]:
        """网页端播放参数：是否可用、WHEP 端口、每路相机对应的 MediaMTX 路径名。"""
        enabled = webrtc_enabled()
        ready = self.ready()
        info: dict[str, Any] = {
            "enabled": ready,
            "port": webrtc_web_port(),
            "public_host": webrtc_public_host(),
            "mode": self._mode if enabled else "disabled",
            "paths": {},
        }
        if ready and session_id:
            info["paths"] = {
                str(camera): stream_path(session_id, str(camera)) for camera in cameras
            }
        if enabled and self._error:
            info["error"] = self._error
        return info


mediamtx = MediamtxManager()
