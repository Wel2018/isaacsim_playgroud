"""相机预览设置：按会话保存 WebRTC 推流帧率（默认 30fps，范围 1..120fps）。"""

from __future__ import annotations

import threading
from typing import Any

from ..config import WEBRTC_FPS_DEFAULT, WEBRTC_FPS_MAX, WEBRTC_FPS_MIN, webrtc_fps_default

_lock = threading.Lock()
_fps_by_session: dict[str, int] = {}


def clamp_fps(value: Any) -> int:
    """把任意输入归一化为 1..120 的整数帧率；非法值回退默认值。"""
    try:
        fps = int(round(float(value)))
    except (TypeError, ValueError):
        fps = webrtc_fps_default()
    return max(WEBRTC_FPS_MIN, min(WEBRTC_FPS_MAX, fps))


def get_fps(session_id: str) -> int:
    with _lock:
        return _fps_by_session.get(session_id, webrtc_fps_default())


def set_fps(session_id: str, fps: Any) -> int:
    value = clamp_fps(fps)
    with _lock:
        _fps_by_session[session_id] = value
    return value


def clear(session_id: str) -> None:
    with _lock:
        _fps_by_session.pop(session_id, None)


def describe(session_id: str) -> dict[str, Any]:
    """返回当前帧率与允许范围，供网页端渲染帧率选择器。"""
    return {
        "session_id": session_id,
        "fps": get_fps(session_id),
        "min_fps": WEBRTC_FPS_MIN,
        "max_fps": WEBRTC_FPS_MAX,
        "default_fps": WEBRTC_FPS_DEFAULT,
    }
