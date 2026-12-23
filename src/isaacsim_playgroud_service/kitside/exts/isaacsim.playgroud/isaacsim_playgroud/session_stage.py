# -*- coding: utf-8 -*-
"""会话模式舞台：按 ``isaacsim-session/v1`` 配置自动装配 USD 资产、相机并回报实时状态。

与旧 :class:`~pnp_tool.preview_stage.PreviewStage`（pplx 面板手点「搭建预览」）的分工：

* 旧预览舞台只服务 pplx 面板的机位调试，不消费会话配置；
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
import logging
import math
import os
import random
import socket
import threading
import time
import urllib.parse
import urllib.request
from collections import deque
from pathlib import Path
from typing import Any

import numpy as np

LOGGER = logging.getLogger("pplx_tool.session_stage")

#: 不需要独占仿真执行权、可在动画运行中立即执行的控制类原语（与服务端目录一致）。
CONTROL_KINDS = frozenset(
    {"arm.stop", "world.pause", "world.resume", "world.step", "world.reset", "world.load_scene"}
)
#: 提交时会中断活动作业的控制类原语（服务端 INTERRUPT_KINDS 的子集）。
INTERRUPT_KINDS = frozenset({"arm.stop", "world.reset", "world.load_scene"})
#: 动画作业进度回报的最小间隔（真实时间秒）与最小进度增量。
JOB_PROGRESS_INTERVAL_S = 0.2
JOB_PROGRESS_MIN_DELTA = 0.02
#: HTTP 回退回报作业状态时的超时（WS 不可用时使用）。
JOB_REPORT_TIMEOUT_S = 1.0


class CommandError(Exception):
    """命令执行失败；code 会作为作业 error.code 回报服务端。"""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message

#: 等 Kit app ready 再建 stage / 挂 render product；过早操作会让 Replicator 初始化中止。
BUILD_DELAY_S = 5.0
HEADLESS_RENDER_START_DELAY_S = 5.0
CONFIG_FETCH_TIMEOUT_S = 1.0
REPORT_TIMEOUT_S = 0.5
REPORT_RETRY_INTERVAL_S = 5.0
BUILD_RETRY_DELAY_S = 2.0
MAX_BUILD_ATTEMPTS = 3
MAX_CONFIG_WAIT_S = 60.0
COMMAND_POLL_INTERVAL_S = 0.5
COMMAND_POLL_TIMEOUT_S = 0.4
#: 心跳租约：手动/异机启动的 Isaac Sim 据此被服务自动发现。
HEARTBEAT_INTERVAL_S = 3.0
HEARTBEAT_TIMEOUT_S = 0.5
GRAVITY_MPS2 = 9.81

#: 与 pnp.config.CameraPlacementConfig 的默认光学参数保持一致。
DEFAULT_HORIZONTAL_APERTURE = 0.0237
DEFAULT_NEAR_CLIP = 0.01
DEFAULT_FAR_CLIP = 100.0

GROUND_PATH = "/World/ground_plane"
DOME_LIGHT_PATH = "/World/DomeLight"
KEY_LIGHT_PATH = "/World/KeyLight"
#: 主视角（网页端第一路预览）的稳定相机名：GUI 模式映射活动视口，无头模式为自动创建的 USD 相机。
VIEWPORT_CAMERA_ID = "viewport"
#: 无头模式主视角相机相对目标物体的观察偏移（前右上方向），保证能看到物体正面。
MAIN_VIEW_CAMERA_OFFSET = (1.3, -1.3, 1.0)
#: 网页拖动 1 像素对应的环绕弧度（约 0.29°），接近常见轨道相机手感。
VIEW_ORBIT_RADIANS_PER_PX = 0.005
#: 平移速度系数：每拖动 1 像素移动「观察距离 × 该系数」的世界距离。
VIEW_PAN_WORLD_PER_PX = 0.0016
#: 滚轮一格（delta≈1）对应的观察距离指数缩放系数。
VIEW_ZOOM_FACTOR_PER_DELTA = 0.12
VIEW_MIN_DISTANCE = 0.05
VIEW_MAX_DISTANCE = 100.0
VIEW_MAX_PITCH = 1.45
VIEWPORT_CAPTURE_INTERVAL_S = 0.5
VIEWPORT_CAPTURE_TIMEOUT_S = 10.0
VIEWPORT_CALLBACK_TIMEOUT_S = 2.0
#: 主窗口视口优先绑定 Replicator rgb annotator 持续取帧；绑定/出图失败时回退节流抓取。
VIEWPORT_ANNOTATOR_RETRY_S = 1.0
VIEWPORT_ANNOTATOR_DATA_TIMEOUT_S = 5.0
#: 桌面抓取时夹爪工具坐标系的目标姿态：工具 +Z 朝下，夹爪沿世界 Y 开合。
ARM_TOOL_DOWN_ROTATION = np.array(
    [[1.0, 0.0, 0.0], [0.0, -1.0, 0.0], [0.0, 0.0, -1.0]], dtype=np.float64
)
ARM_IK_ORIENTATION_WEIGHT = 0.3
ARM_IK_MAX_ITERATIONS = 160
ARM_IK_STEP_LIMIT = 0.25
ARM_IK_DAMPING = 0.05
#: 关节空间最大角速度（rad/s，按五次多项式峰值速度计），据此拉长运动时间避免动作过快。
ARM_MAX_JOINT_SPEED_RAD_S = 1.0
#: 五次多项式（ smootherstep ）归一化峰值速度为 1.875 倍平均速度。
ARM_MOTION_PEAK_FACTOR = 1.875
ARM_MIN_MOTION_DURATION_S = 0.4
#: Franka 夹爪相对工具中心 tool_center 的几何尺寸（米，由 base.usda 网格实测）。
ARM_FINGER_TIP_BELOW_TOOL_M = 0.009
ARM_FINGER_TOP_ABOVE_TOOL_M = 0.045
ARM_FINGER_THICKNESS_Y_M = 0.0265
ARM_HAND_HALF_X_M = 0.032
ARM_HAND_HALF_Y_M = 0.104
ARM_HAND_BOTTOM_ABOVE_TOOL_M = 0.0374
ARM_FINGER_OPEN_HALF_GAP_M = 0.04
ARM_FINGER_HALF_X_M = 0.011
ARM_COLLISION_MARGIN_M = 0.002
#: 工具中心距物体中心小于该阈值时视为夹持中，物体移动会让机械臂同步跟随。
ARM_GRASP_DISTANCE_M = 0.14


def _vector(values: Any, length: int, default: tuple[float, ...]) -> list[float]:
    """把配置里的向量转成固定长度 float 列表；非法输入回退默认值。"""
    try:
        items = [float(value) for value in values]
    except (TypeError, ValueError):
        return list(default)
    if len(items) != length:
        return list(default)
    return items


def _quaternion_to_matrix(quaternion: Any) -> np.ndarray:
    """wxyz 四元数 → 3x3 旋转矩阵。"""
    values = np.asarray(quaternion, dtype=np.float64).reshape(4)
    w, x, y, z = values
    norm = math.sqrt(float(w * w + x * x + y * y + z * z))
    if norm < 1e-9:
        return np.eye(3, dtype=np.float64)
    w, x, y, z = w / norm, x / norm, y / norm, z / norm
    return np.array(
        [
            [1.0 - 2.0 * (y * y + z * z), 2.0 * (x * y - z * w), 2.0 * (x * z + y * w)],
            [2.0 * (x * y + z * w), 1.0 - 2.0 * (x * x + z * z), 2.0 * (y * z - x * w)],
            [2.0 * (x * z - y * w), 2.0 * (y * z + x * w), 1.0 - 2.0 * (x * x + y * y)],
        ],
        dtype=np.float64,
    )


def _axis_angle_matrix(axis: Any, angle: float) -> np.ndarray:
    """绕单位轴旋转 ``angle`` 弧度的旋转矩阵。"""
    vector = np.asarray(axis, dtype=np.float64).reshape(3)
    norm = float(np.linalg.norm(vector))
    if norm < 1e-9:
        return np.eye(3, dtype=np.float64)
    x, y, z = vector / norm
    c, s = math.cos(angle), math.sin(angle)
    return np.array(
        [
            [c + x * x * (1.0 - c), x * y * (1.0 - c) - z * s, x * z * (1.0 - c) + y * s],
            [y * x * (1.0 - c) + z * s, c + y * y * (1.0 - c), y * z * (1.0 - c) - x * s],
            [z * x * (1.0 - c) - y * s, z * y * (1.0 - c) + x * s, c + z * z * (1.0 - c)],
        ],
        dtype=np.float64,
    )


def _rigid_matrix(rotation: np.ndarray, translation: np.ndarray) -> np.ndarray:
    """旋转 + 平移 → 4x4 齐次矩阵。"""
    matrix = np.eye(4, dtype=np.float64)
    matrix[:3, :3] = rotation
    matrix[:3, 3] = translation
    return matrix


def _joint_transform(joint: dict[str, Any], displacement: float) -> np.ndarray:
    """按 USD PhysicsJoint 的局部坐标把父连杆变换到子连杆。"""
    frame = _rigid_matrix(_quaternion_to_matrix(joint["rot0"]), joint["pos0"])
    if joint["kind"] == "prismatic":
        motion = _rigid_matrix(np.eye(3, dtype=np.float64), joint["axis"] * displacement)
    else:
        motion = _rigid_matrix(_axis_angle_matrix(joint["axis"], displacement), np.zeros(3))
    child_inverse = _rigid_matrix(
        _quaternion_to_matrix(joint["rot1"]).T, -joint["pos1"]
    )
    return frame @ motion @ child_inverse


def _matrix_to_quaternion(matrix: np.ndarray) -> np.ndarray:
    """旋转矩阵 → wxyz 单位四元数。"""
    m = matrix
    trace = float(m[0, 0] + m[1, 1] + m[2, 2])
    if trace > 0.0:
        scale = (trace + 1.0) ** 0.5 * 2.0
        w = 0.25 * scale
        x = (m[2, 1] - m[1, 2]) / scale
        y = (m[0, 2] - m[2, 0]) / scale
        z = (m[1, 0] - m[0, 1]) / scale
    elif m[0, 0] > m[1, 1] and m[0, 0] > m[2, 2]:
        scale = (1.0 + m[0, 0] - m[1, 1] - m[2, 2]) ** 0.5 * 2.0
        w = (m[2, 1] - m[1, 2]) / scale
        x = 0.25 * scale
        y = (m[0, 1] + m[1, 0]) / scale
        z = (m[0, 2] + m[2, 0]) / scale
    elif m[1, 1] > m[2, 2]:
        scale = (1.0 + m[1, 1] - m[0, 0] - m[2, 2]) ** 0.5 * 2.0
        w = (m[0, 2] - m[2, 0]) / scale
        x = (m[0, 1] + m[1, 0]) / scale
        y = 0.25 * scale
        z = (m[1, 2] + m[2, 1]) / scale
    else:
        scale = (1.0 + m[2, 2] - m[0, 0] - m[1, 1]) ** 0.5 * 2.0
        w = (m[1, 0] - m[0, 1]) / scale
        x = (m[0, 2] + m[2, 0]) / scale
        y = (m[1, 2] + m[2, 1]) / scale
        z = 0.25 * scale
    quaternion = np.array([w, x, y, z], dtype=np.float64)
    norm = float(np.linalg.norm(quaternion))
    if norm < 1e-9:
        return np.array([1.0, 0.0, 0.0, 0.0], dtype=np.float64)
    return quaternion / norm


def _look_at_quaternion(eye: Any, target: Any) -> np.ndarray:
    """相机光轴（局部 -Z）指向 ``target`` 的世界姿态 wxyz；与 pnp.mathx 约定一致。"""
    eye_vector = np.asarray(eye, dtype=np.float64).reshape(3)
    target_vector = np.asarray(target, dtype=np.float64).reshape(3)
    backward = target_vector - eye_vector
    length = float(np.linalg.norm(backward))
    if length < 1e-9:
        return np.array([1.0, 0.0, 0.0, 0.0], dtype=np.float64)
    z_axis = -backward / length
    candidates = (
        np.array([0.0, 0.0, 1.0]),
        np.array([0.0, 1.0, 0.0]),
        np.array([1.0, 0.0, 0.0]),
    )
    x_axis: np.ndarray | None = None
    for candidate in candidates:
        crossed = np.cross(candidate, z_axis)
        norm = float(np.linalg.norm(crossed))
        if norm > 1e-6:
            x_axis = crossed / norm
            break
    if x_axis is None:
        return np.array([1.0, 0.0, 0.0, 0.0], dtype=np.float64)
    y_axis = np.cross(z_axis, x_axis)
    matrix = np.column_stack((x_axis, y_axis, z_axis))
    return _matrix_to_quaternion(matrix)


def _reference_with_pose(stage: Any, prim_path: str, usd: str, pose: dict[str, Any]) -> str:
    """把 USD 以 reference 挂到 ``prim_path`` 并写入位姿；返回 prim 类型名。"""
    from pxr import Gf, UsdGeom

    prim = stage.DefinePrim(prim_path)
    references = prim.GetReferences()
    try:
        references.ClearReferences()
    except Exception:  # noqa: BLE001 - 首次定义时没有引用，清空失败不影响装配
        pass
    references.AddReference(usd)
    position = _vector(pose.get("position"), 3, (0.0, 0.0, 0.0))
    orientation = _vector(pose.get("orientation"), 4, (1.0, 0.0, 0.0, 0.0))
    xformable = UsdGeom.Xformable(prim)
    xformable.ClearXformOpOrder()
    translate_op = xformable.AddTranslateOp()
    translate_op.Set(Gf.Vec3d(position[0], position[1], position[2]))
    orient_op = xformable.AddOrientOp()
    orient_op.Set(
        Gf.Quatf(
            orientation[0],
            Gf.Vec3f(orientation[1], orientation[2], orientation[3]),
        )
    )
    return prim.GetTypeName() or "Xform"


def _gf_quat_to_array(value: Any) -> np.ndarray:
    """Gf.Quatf/Quatd → wxyz numpy 四元数；缺失时回退单位四元数。"""
    if value is None:
        return np.array([1.0, 0.0, 0.0, 0.0], dtype=np.float64)
    try:
        real = float(value.GetReal())
        imaginary = value.GetImaginary()
        return np.array(
            [real, float(imaginary[0]), float(imaginary[1]), float(imaginary[2])],
            dtype=np.float64,
        )
    except Exception:  # noqa: BLE001 - 兼容可迭代四元数
        try:
            return np.asarray(value, dtype=np.float64).reshape(4)
        except Exception:  # noqa: BLE001
            return np.array([1.0, 0.0, 0.0, 0.0], dtype=np.float64)


def _gf_vec3_to_array(value: Any, default: tuple[float, float, float]) -> np.ndarray:
    """Gf.Vec3f/Vec3d → numpy 向量。"""
    if value is None:
        return np.asarray(default, dtype=np.float64)
    try:
        return np.array([float(value[0]), float(value[1]), float(value[2])], dtype=np.float64)
    except Exception:  # noqa: BLE001
        return np.asarray(default, dtype=np.float64)


def _prim_attr_value(prim: Any, name: str) -> Any:
    """读取 USD 属性值；属性不存在或无效时返回 None。"""
    attribute = prim.GetAttribute(name)
    if attribute is None or not attribute.IsValid():
        return None
    return attribute.Get()


def _read_local_pose(prim: Any) -> np.ndarray:
    """读取 prim 相对父级的 translate/orient 组合矩阵。"""
    translation = np.zeros(3, dtype=np.float64)
    rotation = np.eye(3, dtype=np.float64)
    if prim is not None and prim.IsValid():
        translate_attr = prim.GetAttribute("xformOp:translate")
        if translate_attr and translate_attr.IsValid():
            translation = _gf_vec3_to_array(translate_attr.Get(), (0.0, 0.0, 0.0))
        orient_attr = prim.GetAttribute("xformOp:orient")
        if orient_attr and orient_attr.IsValid():
            rotation = _quaternion_to_matrix(_gf_quat_to_array(orient_attr.Get()))
    return _rigid_matrix(rotation, translation)


class SessionStageController:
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
        self._initial_poses: dict[str, dict[str, Any]] = {}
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

    # ------------------------------------------------------------------
    # 装配
    # ------------------------------------------------------------------
    def _build(self, config: dict[str, Any]) -> None:
        from isaacsim.core.experimental.objects import DistantLight, DomeLight, GroundPlane
        from isaacsim.core.experimental.utils import stage as stage_utils

        try:
            stage = stage_utils.get_current_stage()
        except ValueError:
            # 无头启动（--no-window）时 Kit 还没建 stage；网页会话必须自建。
            stage = stage_utils.create_new_stage()
        if stage is None:
            raise RuntimeError("当前没有可写的 stage")

        if not stage.GetPrimAtPath(DOME_LIGHT_PATH).IsValid():
            DomeLight(DOME_LIGHT_PATH).set_intensities(250.0)
        if not stage.GetPrimAtPath(KEY_LIGHT_PATH).IsValid():
            light_position = np.array([1.6, -1.4, 2.6], dtype=np.float64)
            light_target = np.array([0.2, 0.05, 0.35], dtype=np.float64)
            light = DistantLight(
                KEY_LIGHT_PATH,
                angles=0.5,
                positions=light_position.reshape(1, 3),
                orientations=_look_at_quaternion(light_position, light_target).reshape(1, 4),
            )
            light.set_intensities(500.0)

        self._stage = stage
        self._prim_paths = {}
        self._initial_poses = {}
        self._camera_configs = {}
        self._motions = []
        self._falls = []
        self._arm_motion = None
        self._gripper_motion = None
        self._pending_gripper_close_at = None
        self._grasped_object = None
        scene_cfg = config.get("scene") if isinstance(config.get("scene"), dict) else {}
        scene_usd = str(scene_cfg.get("scene_usd") or "").strip()
        ground_usd = str(scene_cfg.get("ground_usd") or "").strip()
        separate_asset_usd = any(
            isinstance(item, dict) and str(item.get("usd") or "").strip()
            for key in ("robots", "objects")
            for item in (config.get(key) or [])
        )
        # 单 USD 场景：整份 USD 作为根层 sublayer 引入，保留其原生 prim 路径（/World/...），
        # 网页绑定的 prim_path 可直接命中，不再嵌套到 /World/ground_plane 下。
        scene_layer = scene_usd or (ground_usd if not separate_asset_usd else "")
        if scene_layer and Path(scene_layer).is_file():
            root_layer = stage.GetRootLayer()
            if scene_layer not in list(root_layer.subLayerPaths):
                root_layer.subLayerPaths.append(scene_layer)
            LOGGER.info("会话 %s 以单场景 USD 方式加载：%s", self._session_id, scene_layer)
            if not stage.GetPrimAtPath(GROUND_PATH).IsValid():
                GroundPlane(GROUND_PATH, sizes=30.0, colors=(0.12, 0.13, 0.15), templates=None)
        elif ground_usd and Path(ground_usd).is_file():
            prim = stage.DefinePrim(GROUND_PATH)
            references = prim.GetReferences()
            try:
                references.ClearReferences()
            except Exception:  # noqa: BLE001
                pass
            references.AddReference(ground_usd)
        elif not stage.GetPrimAtPath(GROUND_PATH).IsValid():
            # 无头模式没有注册 CreateMdlMaterialPrim，模板会断言失败；只用 displayColor。
            GroundPlane(GROUND_PATH, sizes=30.0, colors=(0.12, 0.13, 0.15), templates=None)

        assets: list[dict[str, Any]] = []
        for robot in config.get("robots") or []:
            if isinstance(robot, dict):
                assets.append(self._assemble_robot(stage, robot))
        for obj in config.get("objects") or []:
            if isinstance(obj, dict):
                assets.append(self._assemble_object(stage, obj))
        raw_cameras = [
            camera for camera in (config.get("cameras") or []) if isinstance(camera, dict)
        ]
        has_enabled_camera = any(cam.get("enabled", True) is not False for cam in raw_cameras)
        active_viewport = self._active_viewport()
        # 仅当用户未配置任何相机且存在 GUI 视口时，才自动构图主窗口视角，避免抢占已配置相机的视角。
        self._viewport_fallback = not has_enabled_camera and active_viewport is not None
        main_camera: dict[str, Any] | None = None
        if active_viewport is None and not any(
            str(cam.get("id") or "") == VIEWPORT_CAMERA_ID for cam in raw_cameras
        ):
            # 无头模式没有主窗口视口：始终补一个稳定 id=viewport 的主视角 RTX 相机，
            # 与网页端「主视角」预览及鼠标环绕/平移/缩放交互对应；cam_overhead 等其他相机另行装配。
            main_camera = self._main_view_camera_config(config)
            LOGGER.info(
                "会话 %s 无主窗口视口，创建主视角相机 %s 朝向 %s",
                self._session_id,
                VIEWPORT_CAMERA_ID,
                main_camera["look_at"],
            )
        for camera in raw_cameras:
            assets.append(self._assemble_camera(stage, camera))
        if main_camera is not None:
            record = self._assemble_camera(stage, main_camera)
            if record["loaded"]:
                record["message"] = "主视角相机（无头模式自动创建，支持网页鼠标交互）"
                position = main_camera.get("position")
                look_at = main_camera.get("look_at")
                if isinstance(position, list) and isinstance(look_at, list):
                    self._main_view_state = {
                        "eye": [float(v) for v in position],
                        "target": [float(v) for v in look_at],
                    }
            assets.append(record)
        if self._viewport_fallback:
            self._frame_active_viewport(config)
        self._assets = assets

    def _frame_active_viewport(self, config: dict[str, Any]) -> None:
        """无配置相机时把主窗口视口对准已装配的机械臂/物体，避免默认视角拍到空场景或过近。"""
        viewport = self._active_viewport()
        stage = self._stage
        if viewport is None or stage is None:
            return
        prims: list[str] = []
        for key in ("robots", "objects"):
            for item in config.get(key) or []:
                if not isinstance(item, dict):
                    continue
                prim_path = self._prim_paths.get(str(item.get("id") or ""), "")
                if prim_path and stage.GetPrimAtPath(prim_path).IsValid():
                    prims.append(prim_path)
        if not prims:
            return
        try:
            from omni.kit.viewport.utility.camera_state import ViewportCameraState
            from pxr import Gf, Usd, UsdGeom

            bbox_cache = UsdGeom.BBoxCache(Usd.TimeCode.Default(), [UsdGeom.Tokens.default_])
            min_point = np.full(3, np.inf)
            max_point = np.full(3, -np.inf)
            for prim_path in prims:
                prim = stage.GetPrimAtPath(prim_path)
                if not prim.IsValid():
                    continue
                aligned = bbox_cache.ComputeWorldBound(prim).ComputeAlignedRange()
                if aligned.IsEmpty():
                    continue
                low = np.asarray(aligned.GetMin(), dtype=np.float64)
                high = np.asarray(aligned.GetMax(), dtype=np.float64)
                min_point = np.minimum(min_point, low)
                max_point = np.maximum(max_point, high)
            if not np.all(np.isfinite(min_point)) or not np.all(np.isfinite(max_point)):
                return
            target = (min_point + max_point) * 0.5
            radius = float(np.linalg.norm(max_point - min_point)) * 0.5
            direction = np.array([1.0, -1.0, 0.8], dtype=np.float64)
            direction /= float(np.linalg.norm(direction))
            distance = max(0.6, radius * 3.4)
            position = target + direction * distance
            camera_path = str(getattr(viewport, "camera_path", ""))
            if not camera_path:
                return
            camera_state = ViewportCameraState(camera_path, viewport=viewport)
            camera_state.set_position_world(Gf.Vec3d(*position.tolist()), True)
            camera_state.set_target_world(Gf.Vec3d(*target.tolist()), True)
            LOGGER.info(
                "会话 %s 已将主窗口视口对准场景资产：目标 %s，相机 %s",
                self._session_id,
                np.round(target, 3).tolist(),
                np.round(position, 3).tolist(),
            )
        except Exception as exc:  # noqa: BLE001 - 视口调整失败不影响装配
            LOGGER.warning("会话 %s 调整主窗口视口失败：%s", self._session_id, exc)

    def _main_view_camera_config(self, config: dict[str, Any]) -> dict[str, Any]:
        """无头模式下生成稳定 id=viewport 的主视角相机：朝向场景里的第一个物体/机械臂。"""
        target = [0.0, 0.0, 0.0]
        for list_key, pose_key in (("objects", "initial_pose"), ("robots", "base_pose")):
            items = [item for item in (config.get(list_key) or []) if isinstance(item, dict)]
            if not items:
                continue
            pose = items[0].get(pose_key)
            if isinstance(pose, dict):
                target = _vector(pose.get("position"), 3, (0.0, 0.0, 0.0))
            break
        position = [
            target[0] + MAIN_VIEW_CAMERA_OFFSET[0],
            target[1] + MAIN_VIEW_CAMERA_OFFSET[1],
            target[2] + MAIN_VIEW_CAMERA_OFFSET[2],
        ]
        return {
            "id": VIEWPORT_CAMERA_ID,
            "kind": "camera",
            "prim_path": f"/World/Cameras/{VIEWPORT_CAMERA_ID}",
            "position": position,
            "look_at": [target[0], target[1], target[2] + 0.05],
            "resolution": [640, 480],
            "focal_length": 0.03,
            "enabled": True,
        }

    def _active_viewport(self) -> Any:
        """返回当前活动的 Kit viewport；无窗口或尚未就绪时返回 None。"""
        try:
            from omni.kit.viewport.utility import get_active_viewport

            return get_active_viewport()
        except Exception as exc:  # noqa: BLE001 - 非 Kit 环境或无窗口模式下静默降级
            LOGGER.debug("无法获取活动视口：%s", exc)
            return None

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

    def _assemble_robot(self, stage: Any, robot: dict[str, Any]) -> dict[str, Any]:
        asset_id = str(robot.get("id") or "robot")
        usd = str(robot.get("usd") or "").strip()
        prim_path = str(robot.get("prim_path") or f"/World/{asset_id}")
        self._prim_paths[asset_id] = prim_path
        gripper = robot.get("gripper") if isinstance(robot.get("gripper"), dict) else {}
        gripper_path = str(gripper.get("prim_path") or "").strip()
        if gripper_path:
            self._prim_paths[f"{asset_id}:gripper"] = gripper_path
        record = {
            "id": asset_id,
            "kind": str(robot.get("kind") or "robot_arm"),
            "prim_path": prim_path,
            "usd": usd,
            "loaded": False,
            "prim_type": "",
            "message": "",
        }
        if not usd:
            existing = stage.GetPrimAtPath(prim_path)
            if existing.IsValid():
                record["loaded"] = True
                record["prim_type"] = existing.GetTypeName() or "Xform"
                record["message"] = "绑定场景 USD 中已存在的 Prim"
                self._bind_arm_rig(stage, prim_path)
            else:
                record["message"] = "未配置可用 USD"
            return record
        if not Path(usd).is_file():
            record["message"] = f"USD 文件不存在: {usd}"
            return record
        pose = robot.get("base_pose") if isinstance(robot.get("base_pose"), dict) else {}
        try:
            record["prim_type"] = _reference_with_pose(stage, prim_path, usd, pose)
            record["loaded"] = True
            self._bind_arm_rig(stage, prim_path)
        except Exception as exc:  # noqa: BLE001 - 单个资产失败不拖垮整套装配
            record["message"] = f"USD 装配失败: {exc}"
            LOGGER.warning("机器人 %s 装配 USD 失败：%s", asset_id, exc)
        return record

    def _assemble_object(self, stage: Any, obj: dict[str, Any]) -> dict[str, Any]:
        asset_id = str(obj.get("id") or "object")
        kind = str(obj.get("kind") or "cube")
        usd = str(obj.get("usd") or "").strip()
        prim_path = str(obj.get("prim_path") or f"/World/{asset_id}")
        self._prim_paths[asset_id] = prim_path
        record = {
            "id": asset_id,
            "kind": kind,
            "prim_path": prim_path,
            "usd": usd,
            "loaded": False,
            "prim_type": "",
            "message": "",
        }
        pose = obj.get("initial_pose") if isinstance(obj.get("initial_pose"), dict) else {}
        self._initial_poses[asset_id] = {
            "position": _vector(pose.get("position"), 3, (0.0, 0.0, 0.025)),
            "orientation": _vector(pose.get("orientation"), 4, (1.0, 0.0, 0.0, 0.0)),
            "prim_path": prim_path,
        }
        if usd:
            if not Path(usd).is_file():
                record["message"] = f"USD 文件不存在: {usd}"
                return record
            try:
                record["prim_type"] = _reference_with_pose(stage, prim_path, usd, pose)
                record["loaded"] = True
            except Exception as exc:  # noqa: BLE001
                record["message"] = f"USD 装配失败: {exc}"
                LOGGER.warning("物体 %s 装配 USD 失败：%s", asset_id, exc)
            return record
        existing = stage.GetPrimAtPath(prim_path)
        if existing.IsValid():
            record["loaded"] = True
            record["prim_type"] = existing.GetTypeName() or "Xform"
            record["message"] = "绑定场景 USD 中已存在的 Prim"
            return record
        if kind in {"cube", "box"}:
            try:
                from isaacsim.core.experimental.objects import Cube

                position = _vector(pose.get("position"), 3, (0.0, 0.0, 0.025))
                orientation = _vector(pose.get("orientation"), 4, (1.0, 0.0, 0.0, 0.0))
                Cube(
                    prim_path,
                    sizes=float(obj.get("size") or 0.05),
                    positions=np.asarray(position, dtype=np.float64).reshape(1, 3),
                    orientations=np.asarray(orientation, dtype=np.float64).reshape(1, 4),
                )
                record["loaded"] = True
                record["prim_type"] = "Cube"
            except Exception as exc:  # noqa: BLE001
                record["message"] = f"几何体创建失败: {exc}"
                LOGGER.warning("物体 %s 创建几何体失败：%s", asset_id, exc)
            return record
        record["message"] = "未配置可用 USD"
        return record

    def _assemble_camera(self, stage: Any, camera: dict[str, Any]) -> dict[str, Any]:
        camera_id = str(camera.get("id") or "camera")
        prim_path = str(camera.get("prim_path") or f"/World/Cameras/{camera_id}")
        self._prim_paths[camera_id] = prim_path
        self._camera_configs[camera_id] = dict(camera)
        record = {
            "id": camera_id,
            "kind": str(camera.get("kind") or "camera"),
            "prim_path": prim_path,
            "usd": "",
            "loaded": False,
            "prim_type": "Camera",
            "message": "",
        }
        if camera.get("enabled", True) is False:
            record["message"] = "已在会话配置中禁用"
            return record
        try:
            import omni.replicator.core as rep
            from pxr import Gf, UsdGeom

            position = _vector(camera.get("position"), 3, (1.4, 0.6, 1.0))
            look_at_raw = camera.get("look_at")
            look_at: list[float] | None = None
            if isinstance(look_at_raw, (list, tuple)) and len(look_at_raw) == 3:
                look_at = _vector(look_at_raw, 3, (0.0, 0.0, 0.0))
            if look_at is not None:
                orientation = _look_at_quaternion(position, look_at)
            else:
                orientation = np.array([1.0, 0.0, 0.0, 0.0], dtype=np.float64)
            resolution = camera.get("resolution")
            try:
                width = max(1, int(resolution[0]))
                height = max(1, int(resolution[1]))
            except (TypeError, ValueError, IndexError):
                width, height = 640, 480
            focal_length = float(camera.get("focal_length") or 0.03)
            # 标准 USD Camera + Replicator render product / rgb annotator：
            # 不使用实验性 isaacsim.sensors.experimental.rtx（6.2 无头模式下首帧后
            # 会触发 CUDA error 700，渲染图失败导致画面与场景运动停止刷新）。
            self._destroy_camera(camera_id)
            camera_prim = UsdGeom.Camera.Define(stage, prim_path)
            self._set_prim_pose(prim_path, position, orientation.tolist())
            camera_prim.CreateFocalLengthAttr().Set(float(focal_length))
            camera_prim.CreateHorizontalApertureAttr().Set(float(DEFAULT_HORIZONTAL_APERTURE))
            camera_prim.CreateVerticalApertureAttr().Set(
                float(DEFAULT_HORIZONTAL_APERTURE) * float(height) / float(width)
            )
            camera_prim.CreateClippingRangeAttr().Set(
                Gf.Vec2f(DEFAULT_NEAR_CLIP, DEFAULT_FAR_CLIP)
            )
            prim = camera_prim.GetPrim()
            for attr_name, value in (
                ("clippingRange:near", DEFAULT_NEAR_CLIP),
                ("clippingRange:far", DEFAULT_FAR_CLIP),
            ):
                attr = prim.GetAttribute(attr_name)
                if attr and attr.IsValid():
                    attr.Set(float(value))
            render_product = rep.create.render_product(
                prim_path, (width, height), force_new=True
            )
            annotator = rep.AnnotatorRegistry.get_annotator("rgb")
            annotator.attach(render_product)
            self._cameras[camera_id] = {
                "render_product": render_product,
                "annotator": annotator,
                "prim_path": prim_path,
            }
            record["loaded"] = True
        except Exception as exc:  # noqa: BLE001
            record["message"] = f"相机装配失败: {exc}"
            LOGGER.warning("相机 %s 装配失败：%s", camera_id, exc)
        return record

    def _destroy_camera(self, camera_id: str) -> None:
        """解除 annotator 并释放 Replicator render product，避免重建时残留旧渲染资源。"""
        entry = self._cameras.pop(camera_id, None)
        if not entry:
            return
        annotator = entry.get("annotator")
        if annotator is not None:
            try:
                annotator.detach()
            except Exception as exc:  # noqa: BLE001 - 清理失败忽略
                LOGGER.debug("解除相机 %s annotator 失败：%s", camera_id, exc)
        render_product = entry.get("render_product")
        if render_product is not None:
            try:
                render_product.destroy()
            except Exception as exc:  # noqa: BLE001 - 清理失败忽略
                LOGGER.debug("销毁相机 %s render product 失败：%s", camera_id, exc)

    # ------------------------------------------------------------------
    # 场景控制命令（机械臂路径规划 / 物体移动 / 物体掉落）
    # ------------------------------------------------------------------
    def _is_busy(self) -> bool:
        """机械臂/夹爪/物体动画尚未结束时，后续命令留在服务队列中按顺序执行。"""
        return (
            self._arm_motion is not None
            or self._gripper_motion is not None
            or self._pending_gripper_close_at is not None
            or bool(self._motions)
            or bool(self._falls)
        )

    def _on_ws_command(self, data: dict[str, Any]) -> None:
        """WS 下发命令（commands.dispatched）→ 入本地待执行队列（WS 线程回调）。"""
        command = data.get("command")
        if not isinstance(command, dict):
            return
        job_id = str(data.get("job_id") or "")
        entry = {
            "job_id": job_id,
            "command": dict(command),
            "timeout_s": data.get("timeout_s"),
        }
        with self._command_lock:
            if job_id and (
                (self._active_job is not None and self._active_job.get("job_id") == job_id)
                or any(item.get("job_id") == job_id for item in self._pending_commands)
            ):
                return
            self._pending_commands.append(entry)

    def _on_ws_cancel(self, data: dict[str, Any]) -> None:
        """WS 取消/超时通知 → 记录待取消作业 id，由仿真主循环下一帧处理。"""
        job_id = str(data.get("job_id") or "")
        if not job_id:
            return
        reason = str(data.get("reason") or "cancel")
        with self._command_lock:
            self._cancel_requests[job_id] = reason

    def _poll_command_if_needed(self, now: float) -> None:
        """后台线程轮询服务命令队列（WS 未连接时回退，避免 HTTP 阻塞仿真主循环）。"""
        if self._service_socket is not None and self._service_socket.connected():
            return
        if self._command_thread is not None and self._command_thread.is_alive():
            return
        if now < self._next_command_poll_at:
            return
        self._next_command_poll_at = now + COMMAND_POLL_INTERVAL_S
        session_id = self._session_id

        def worker() -> None:
            try:
                query = urllib.parse.urlencode({"session_id": session_id})
                with self._opener.open(
                    f"{self._catalog_url}/runtime/command?{query}",
                    timeout=COMMAND_POLL_TIMEOUT_S,
                ) as response:
                    payload = json.loads(response.read().decode("utf-8"))
                if not isinstance(payload, dict):
                    return
                if self._service_socket is not None and self._service_socket.connected():
                    return
                command = payload.get("command")
                if not isinstance(command, dict):
                    return
                job_id = str(payload.get("job_id") or "")
                entry = {
                    "job_id": job_id,
                    "command": command,
                    "timeout_s": payload.get("timeout_s"),
                }
                with self._command_lock:
                    if job_id and (
                        (self._active_job is not None and self._active_job.get("job_id") == job_id)
                        or any(item.get("job_id") == job_id for item in self._pending_commands)
                    ):
                        return
                    self._pending_commands.append(entry)
            except Exception:  # noqa: BLE001 - 服务不可达/超时静默重试
                pass

        self._command_thread = threading.Thread(
            target=worker, name="session-command-poll", daemon=True
        )
        self._command_thread.start()

    def _report_job(self, job_id: str, event: str, **fields: Any) -> None:
        """向服务回报作业事件；优先 WS，必要时回退 HTTP。job_id 为空时静默跳过。"""
        if not job_id:
            return
        payload: dict[str, Any] = {"job_id": job_id}
        for key in ("progress", "message", "result", "error"):
            value = fields.get(key)
            if value is not None:
                payload[key] = value
        socket_client = self._service_socket
        if socket_client is not None and socket_client.connected():
            if socket_client.report_job(event, payload):
                return
        body: dict[str, Any] = {"event": event}
        if fields.get("progress") is not None:
            body["progress"] = fields["progress"]
        if fields.get("message"):
            body["message"] = str(fields["message"])
        if isinstance(fields.get("result"), dict):
            body["result"] = fields["result"]
        if isinstance(fields.get("error"), dict):
            body["error"] = fields["error"]
        try:
            request = urllib.request.Request(
                f"{self._catalog_url}/commands/jobs/{urllib.parse.quote(job_id)}/report",
                data=json.dumps(body, ensure_ascii=False).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with self._opener.open(request, timeout=JOB_REPORT_TIMEOUT_S) as response:
                response.read()
        except Exception as exc:  # noqa: BLE001 - 回报失败静默重试，不影响仿真
            LOGGER.debug("命令作业 %s 回报 %s 失败：%s", job_id, event, exc)

    def _clear_motions(self) -> None:
        """立即停止机械臂/夹爪/物体动画，保留当前已应用的位姿与夹持状态。"""
        self._arm_motion = None
        self._gripper_motion = None
        self._pending_gripper_close_at = None
        self._motions = []
        self._falls = []

    def _cancel_active_job(self, reason: str) -> bool:
        """取消当前活动作业：清空动画并回报 canceled。"""
        with self._command_lock:
            active = self._active_job
            self._active_job = None
        if active is None:
            return False
        self._clear_motions()
        self._report_job(
            str(active.get("job_id") or ""),
            "canceled",
            message=f"已取消（{reason}）",
        )
        return True

    def _apply_cancel_requests(self) -> None:
        """处理 WS 下发的取消/超时请求：打断活动作业或移除尚未开始的队列项。"""
        with self._command_lock:
            if not self._cancel_requests:
                return
            requests = dict(self._cancel_requests)
            self._cancel_requests.clear()
        for job_id, reason in requests.items():
            with self._command_lock:
                active = self._active_job
                active_match = active is not None and str(active.get("job_id") or "") == job_id
            if active_match:
                self._cancel_active_job(reason)
                continue
            removed = False
            with self._command_lock:
                for index, entry in enumerate(self._pending_commands):
                    if str(entry.get("job_id") or "") == job_id:
                        del self._pending_commands[index]
                        removed = True
                        break
            # 队列中未开始的命令也要回执；未知/已终态 job 服务端会忽略。
            if removed or job_id:
                self._report_job(job_id, "canceled", message=f"已取消（{reason}）")

    def _consume_pending_command(self) -> None:
        """消费本地待执行队列：控制类可并行/打断，普通命令占用独占执行槽。"""
        while True:
            with self._command_lock:
                if not self._pending_commands:
                    return
                head = self._pending_commands[0]
                command = head.get("command") if isinstance(head.get("command"), dict) else {}
                kind = str(command.get("kind") or "")
                is_control = kind in CONTROL_KINDS
                if self._active_job is not None and not is_control:
                    return
                if not is_control and self._is_busy():
                    return
                self._pending_commands.popleft()
            if is_control and kind in INTERRUPT_KINDS:
                self._cancel_active_job(f"interrupted_by_{kind.replace('.', '_')}")
            self._start_job_entry(head, is_control=is_control)
            if is_control:
                continue
            return

    def _start_job_entry(self, entry: dict[str, Any], *, is_control: bool) -> None:
        job_id = str(entry.get("job_id") or "")
        command = entry.get("command") if isinstance(entry.get("command"), dict) else {}
        kind = str(command.get("kind") or "")
        self._report_job(job_id, "accepted", message="Kit 已接收")
        self._report_job(job_id, "started", message="执行中")
        active: dict[str, Any] | None = None
        if not is_control:
            active = {
                "job_id": job_id,
                "command": command,
                "kind": kind,
                "result": None,
                "result_extra": {},
                "last_progress": None,
                "last_progress_at": 0.0,
            }
            with self._command_lock:
                self._active_job = active
        try:
            result = self._execute_command(command, active)
        except CommandError as exc:
            LOGGER.warning(
                "会话 %s 控制命令 %s 失败（%s）：%s",
                self._session_id,
                kind,
                exc.code,
                exc.message,
            )
            if not is_control:
                with self._command_lock:
                    if self._active_job is active:
                        self._active_job = None
                self._clear_motions()
            self._report_job(
                job_id,
                "failed",
                error={"code": exc.code, "message": exc.message},
                message=exc.message,
            )
            return
        except Exception as exc:  # noqa: BLE001 - 单条命令失败不影响仿真
            LOGGER.exception(
                "会话 %s 执行控制命令 %s 异常：%s", self._session_id, kind, command
            )
            message = str(exc) or "Kit 执行异常"
            if not is_control:
                with self._command_lock:
                    if self._active_job is active:
                        self._active_job = None
                self._clear_motions()
            self._report_job(
                job_id,
                "failed",
                error={"code": "kit_error", "message": message},
                message=message,
            )
            return
        if is_control:
            self._report_job(
                job_id,
                "completed",
                result=result if isinstance(result, dict) else {},
                message=f"{kind} 完成",
            )
            return
        assert active is not None
        if isinstance(result, dict) and not self._is_busy():
            with self._command_lock:
                if self._active_job is active:
                    self._active_job = None
            self._report_job(job_id, "completed", result=result, message=f"{kind} 完成")
            return
        if isinstance(result, dict):
            active["result"] = result
        # 动画类命令由 _advance_active_job 在动画结束时收集最终结果并回报 completed。

    def _job_progress(self) -> float | None:
        """按仿真时间估算当前动画作业完成度（0..1）；无可估算动画时返回 None。"""
        now = self._sim_time
        fractions: list[float] = []
        if self._arm_motion is not None:
            motion = self._arm_motion
            duration = max(1e-3, float(motion.get("duration") or 0.0))
            fractions.append(
                min(1.0, max(0.0, (now - float(motion.get("start") or 0.0)) / duration))
            )
        if self._gripper_motion is not None:
            motion = self._gripper_motion
            duration = max(1e-3, float(motion.get("duration") or 0.0))
            fractions.append(
                min(1.0, max(0.0, (now - float(motion.get("start") or 0.0)) / duration))
            )
        for motion in self._motions:
            duration = max(1e-3, float(motion.get("duration") or 0.0))
            fractions.append(
                min(1.0, max(0.0, (now - float(motion.get("start") or 0.0)) / duration))
            )
        if not fractions:
            return None
        return max(0.0, min(0.999, max(fractions)))

    def _advance_active_job(self) -> None:
        """推进活动作业：动画期间节流回报 progress，空闲时回报 completed。"""
        with self._command_lock:
            active = self._active_job
        if active is None:
            return
        if self._is_busy():
            if self._paused:
                return
            now = time.monotonic()
            last_at = float(active.get("last_progress_at") or 0.0)
            if now - last_at < JOB_PROGRESS_INTERVAL_S:
                return
            progress = self._job_progress()
            if progress is None:
                return
            last_value = active.get("last_progress")
            if (
                isinstance(last_value, (int, float))
                and progress - float(last_value) < JOB_PROGRESS_MIN_DELTA
                and progress < 0.999
            ):
                return
            active["last_progress_at"] = now
            active["last_progress"] = progress
            self._report_job(
                str(active.get("job_id") or ""),
                "progress",
                progress=round(progress, 3),
                message=f"{active.get('kind')} 执行中",
            )
            return
        result = active.get("result")
        if not isinstance(result, dict):
            result = self._build_job_result(active)
        with self._command_lock:
            if self._active_job is active:
                self._active_job = None
        self._report_job(
            str(active.get("job_id") or ""),
            "completed",
            result=result,
            message=f"{active.get('kind')} 完成",
        )

    def _resolve_command_prim(self, command: dict[str, Any]) -> str:
        target = str(command.get("target") or "").strip()
        prim_path = self._prim_paths.get(target, "")
        if not prim_path and target:
            cfg = self._config or {}
            for key in ("robots", "objects"):
                for item in cfg.get(key) or []:
                    if isinstance(item, dict) and str(item.get("id") or "") == target:
                        prim_path = str(item.get("prim_path") or f"/World/{target}")
                        break
                if prim_path:
                    break
        if not prim_path and target:
            prim_path = target if target.startswith("/") else f"/World/{target}"
        return prim_path

    def _bind_arm_rig(self, stage: Any, robot_path: str) -> None:
        """解析机器人 USD 的 PhysicsJoint 运动学树，供无物理步进时的关节动画使用。"""
        if self._arm_rig is not None:
            return
        try:
            from pxr import Usd

            root_prim = stage.GetPrimAtPath(robot_path)
            if not root_prim.IsValid():
                return
            prefix = robot_path.rstrip("/") + "/"
            joint_type_map = {
                "PhysicsRevoluteJoint": "revolute",
                "PhysicsPrismaticJoint": "prismatic",
                "PhysicsFixedJoint": "fixed",
            }
            axis_map = {
                "X": np.array([1.0, 0.0, 0.0], dtype=np.float64),
                "Y": np.array([0.0, 1.0, 0.0], dtype=np.float64),
                "Z": np.array([0.0, 0.0, 1.0], dtype=np.float64),
            }
            children_by_parent: dict[str, list[dict[str, Any]]] = {}
            child_paths: set[str] = set()
            parent_paths: set[str] = set()
            for prim in Usd.PrimRange(root_prim):
                kind = joint_type_map.get(prim.GetTypeName())
                if kind is None:
                    continue
                body0_rel = prim.GetRelationship("physics:body0")
                body1_rel = prim.GetRelationship("physics:body1")
                if not body0_rel or not body1_rel:
                    continue
                targets0 = body0_rel.GetTargets()
                targets1 = body1_rel.GetTargets()
                if not targets0 or not targets1:
                    continue
                parent_path = str(targets0[0])
                child_path = str(targets1[0])
                if not parent_path.startswith(prefix) or not child_path.startswith(prefix):
                    continue
                if kind == "revolute":
                    lower_raw = _prim_attr_value(prim, "physics:lowerLimit")
                    upper_raw = _prim_attr_value(prim, "physics:upperLimit")
                    lower = math.radians(float(lower_raw)) if lower_raw is not None else -math.pi
                    upper = math.radians(float(upper_raw)) if upper_raw is not None else math.pi
                    if lower > upper:
                        lower, upper = upper, lower
                elif kind == "prismatic":
                    lower_raw = _prim_attr_value(prim, "physics:lowerLimit")
                    upper_raw = _prim_attr_value(prim, "physics:upperLimit")
                    lower = float(lower_raw) if lower_raw is not None else 0.0
                    upper = float(upper_raw) if upper_raw is not None else 0.04
                    if lower > upper:
                        lower, upper = upper, lower
                else:
                    lower = upper = 0.0
                axis_token = str(_prim_attr_value(prim, "physics:axis") or "X").upper()
                joint = {
                    "name": prim.GetName(),
                    "kind": kind,
                    "parent": parent_path,
                    "child": child_path,
                    "pos0": _gf_vec3_to_array(
                        _prim_attr_value(prim, "physics:localPos0"), (0.0, 0.0, 0.0)
                    ),
                    "rot0": _gf_quat_to_array(
                        _prim_attr_value(prim, "physics:localRot0")
                    ),
                    "pos1": _gf_vec3_to_array(
                        _prim_attr_value(prim, "physics:localPos1"), (0.0, 0.0, 0.0)
                    ),
                    "rot1": _gf_quat_to_array(
                        _prim_attr_value(prim, "physics:localRot1")
                    ),
                    "axis": axis_map.get(axis_token, axis_map["X"]),
                    "lower": lower,
                    "upper": upper,
                    "chain_index": -1,
                    "gripper_index": -1,
                }
                children_by_parent.setdefault(parent_path, []).append(joint)
                child_paths.add(child_path)
                parent_paths.add(parent_path)

            roots = sorted((child_paths - parent_paths) | (parent_paths - child_paths))
            if not roots:
                return
            root_link = next(
                (path for path in roots if path.endswith("panda_link0")), roots[0]
            )
            links = set(child_paths) | set(parent_paths) | {root_link}
            ordered_joints: list[dict[str, Any]] = []
            queue = list(children_by_parent.get(root_link, []))
            visited = {root_link}
            while queue:
                joint = queue.pop(0)
                if joint["child"] in visited:
                    continue
                visited.add(joint["child"])
                ordered_joints.append(joint)
                queue.extend(children_by_parent.get(joint["child"], []))
            if not ordered_joints:
                return

            tool_prim = None
            for prim in Usd.PrimRange(root_prim):
                if prim.GetName() in ("tool_center", "gripper_tip", "ee_link", "panda_hand_tcp"):
                    tool_prim = prim
                    break
            parent_joint_by_child = {joint["child"]: joint for joint in ordered_joints}
            tool_parent = ""
            tool_local = np.eye(4, dtype=np.float64)
            if tool_prim is not None:
                candidate_parent = str(tool_prim.GetParent().GetPath())
                if candidate_parent in links:
                    tool_parent = candidate_parent
                    tool_local = _read_local_pose(tool_prim)
            if not tool_parent:
                leaf_links = [path for path in visited if path not in children_by_parent]
                tool_parent = next(
                    (path for path in leaf_links if path.endswith("panda_hand")),
                    leaf_links[0] if leaf_links else root_link,
                )
            chain_children: set[str] = set()
            cursor = tool_parent
            guard = 0
            while (
                cursor != root_link
                and cursor in parent_joint_by_child
                and guard < 64
            ):
                chain_children.add(cursor)
                cursor = parent_joint_by_child[cursor]["parent"]
                guard += 1
            chain_joints: list[dict[str, Any]] = []
            gripper_joints: list[dict[str, Any]] = []
            for joint in ordered_joints:
                if joint["kind"] == "prismatic":
                    joint["gripper_index"] = len(gripper_joints)
                    gripper_joints.append(joint)
                elif joint["kind"] == "revolute" and joint["child"] in chain_children:
                    joint["chain_index"] = len(chain_joints)
                    chain_joints.append(joint)
            if not chain_joints:
                return

            usd_parent: dict[str, str] = {}
            for link_path in links:
                link_prim = stage.GetPrimAtPath(link_path)
                if link_prim.IsValid():
                    usd_parent[link_path] = str(link_prim.GetParent().GetPath())
            self._arm_rig = {
                "robot_path": robot_path,
                "root_link": root_link,
                "root_pose": _read_local_pose(stage.GetPrimAtPath(root_link)),
                "joints": ordered_joints,
                "links": sorted(links),
                "usd_parent": usd_parent,
                "tool_parent": tool_parent,
                "tool_local": tool_local,
                "chain_joints": chain_joints,
                "gripper_joints": gripper_joints,
            }
            self._arm_q = np.zeros(len(chain_joints), dtype=np.float64)
            self._arm_motion = None
            self._gripper_value = 0.0
            self._gripper_motion = None
            LOGGER.info(
                "会话 %s 机械臂运动学已绑定：%d 连杆，%d 旋转关节，%d 夹爪关节，工具父级 %s",
                self._session_id,
                len(links),
                len(chain_joints),
                len(gripper_joints),
                tool_parent,
            )
        except Exception as exc:  # noqa: BLE001 - 运动学解析失败时回退脚本位姿动画
            LOGGER.warning("会话 %s 机械臂运动学绑定失败：%s", self._session_id, exc)

    def _arm_fk_poses(
        self, rig: dict[str, Any], q: np.ndarray, gripper_value: float
    ) -> dict[str, np.ndarray]:
        """正运动学：由 7 轴角度与夹爪开合度计算全部连杆相对机器人根部的位姿。"""
        poses: dict[str, np.ndarray] = {rig["root_link"]: rig["root_pose"]}
        for joint in rig["joints"]:
            parent_pose = poses.get(joint["parent"])
            if parent_pose is None:
                continue
            displacement = 0.0
            if joint["kind"] == "revolute":
                index = int(joint["chain_index"])
                if 0 <= index < q.size:
                    displacement = float(q[index])
            elif joint["kind"] == "prismatic":
                lower = float(joint["lower"])
                upper = float(joint["upper"])
                displacement = lower + gripper_value * (upper - lower)
            poses[joint["child"]] = parent_pose @ _joint_transform(joint, displacement)
        return poses

    def _arm_tool_pose(self, q: np.ndarray | None = None) -> np.ndarray | None:
        """返回当前（或给定关节角）夹爪工具中心的相对机器人根部 4x4 位姿。"""
        rig = self._arm_rig
        if rig is None or self._arm_q is None:
            return None
        angles = self._arm_q if q is None else q
        poses = self._arm_fk_poses(rig, angles, self._gripper_value)
        tool_parent_pose = poses.get(rig["tool_parent"])
        if tool_parent_pose is None:
            return None
        return tool_parent_pose @ rig["tool_local"]

    def _apply_arm_pose(self) -> None:
        """把当前关节角通过正运动学写回各连杆的 USD 局部位姿。"""
        rig = self._arm_rig
        stage = self._stage
        if rig is None or stage is None or self._arm_q is None:
            return
        poses = self._arm_fk_poses(rig, self._arm_q, self._gripper_value)
        for link_path in rig["links"]:
            pose = poses.get(link_path)
            if pose is None:
                continue
            usd_parent = rig["usd_parent"].get(link_path, rig["robot_path"])
            local = pose
            if usd_parent != rig["robot_path"] and usd_parent in poses:
                parent_pose = poses[usd_parent]
                inverse_rotation = parent_pose[:3, :3].T
                inverse_translation = -inverse_rotation @ parent_pose[:3, 3]
                local = np.eye(4, dtype=np.float64)
                local[:3, :3] = inverse_rotation @ pose[:3, :3]
                local[:3, 3] = inverse_rotation @ pose[:3, 3] + inverse_translation
            self._set_prim_pose(
                link_path,
                local[:3, 3].tolist(),
                _matrix_to_quaternion(local[:3, :3]).tolist(),
            )

    def _solve_arm_ik(
        self, target_position: Any, target_orientation: np.ndarray
    ) -> tuple[np.ndarray | None, float, float]:
        """阻尼最小二乘 IK：求解使工具中心到达目标位置并保持朝下姿态的关节角。"""
        rig = self._arm_rig
        if rig is None or self._arm_q is None or not rig["chain_joints"]:
            return None, 0.0, 0.0
        chain = rig["chain_joints"]
        lower = np.array([float(j["lower"]) for j in chain], dtype=np.float64)
        upper = np.array([float(j["upper"]) for j in chain], dtype=np.float64)
        low = np.minimum(lower, upper) + 1e-3
        high = np.maximum(lower, upper) - 1e-3
        valid = high > low
        if not np.any(valid):
            return None, 0.0, 0.0
        low = np.where(valid, low, lower)
        high = np.where(valid, high, upper)
        q_current = np.clip(self._arm_q.copy(), low, high)
        target_position = np.asarray(target_position, dtype=np.float64).reshape(3)
        target_orientation = np.asarray(target_orientation, dtype=np.float64).reshape(3, 3)

        def residual(q: np.ndarray) -> np.ndarray:
            poses = self._arm_fk_poses(rig, q, self._gripper_value)
            tool_parent_pose = poses.get(rig["tool_parent"])
            if tool_parent_pose is None:
                return np.zeros(6, dtype=np.float64)
            pose = tool_parent_pose @ rig["tool_local"]
            position_error = target_position - pose[:3, 3]
            relative = target_orientation @ pose[:3, :3].T
            trace = float(np.clip((np.trace(relative) - 1.0) * 0.5, -1.0, 1.0))
            angle = math.acos(trace)
            if angle < 1e-8:
                orientation_error = np.zeros(3, dtype=np.float64)
            else:
                orientation_error = (
                    np.array(
                        [
                            relative[2, 1] - relative[1, 2],
                            relative[0, 2] - relative[2, 0],
                            relative[1, 0] - relative[0, 1],
                        ],
                        dtype=np.float64,
                    )
                    * (angle / (2.0 * math.sin(angle)))
                )
            return np.concatenate(
                [position_error, ARM_IK_ORIENTATION_WEIGHT * orientation_error]
            )

        def solve(seed: np.ndarray) -> tuple[np.ndarray, float, float]:
            q = np.clip(np.asarray(seed, dtype=np.float64).reshape(q_current.size), low, high)
            for _ in range(ARM_IK_MAX_ITERATIONS):
                error = residual(q)
                if (
                    float(np.linalg.norm(error[:3])) < 0.004
                    and float(np.linalg.norm(error[3:])) < 0.05
                ):
                    break
                jacobian = np.zeros((6, q.size), dtype=np.float64)
                for index in range(q.size):
                    step = 1e-5
                    probe = q.copy()
                    if probe[index] + step <= high[index]:
                        probe[index] += step
                        delta = step
                    else:
                        probe[index] -= step
                        delta = -step
                    jacobian[:, index] = (residual(probe) - error) / delta
                matrix = jacobian.T @ jacobian + (ARM_IK_DAMPING**2) * np.eye(q.size)
                try:
                    delta_q = -np.linalg.solve(matrix, jacobian.T @ error)
                except np.linalg.LinAlgError:
                    break
                max_step = float(np.max(np.abs(delta_q)))
                if max_step > ARM_IK_STEP_LIMIT:
                    delta_q *= ARM_IK_STEP_LIMIT / max_step
                q = np.clip(q + delta_q, low, high)
            final_error = residual(q)
            return (
                q,
                float(np.linalg.norm(final_error[:3])),
                float(np.linalg.norm(final_error[3:]) / ARM_IK_ORIENTATION_WEIGHT),
            )

        seeds: list[np.ndarray] = [q_current]
        if q_current.size == 7:
            seeds.extend(
                [
                    np.array([0.0, -0.5, 0.0, -2.0, 0.0, 1.8, 0.8]),
                    np.array([0.5, -0.3, 0.0, -2.2, 0.0, 1.9, 0.8]),
                    np.array(
                        [0.0, -math.pi / 4, 0.0, -3 * math.pi / 4, 0.0, math.pi / 2, math.pi / 4]
                    ),
                ]
            )
        else:
            seeds.append((low + high) * 0.5)
        best: tuple[float, np.ndarray, float, float] | None = None
        for index, seed in enumerate(seeds):
            solution, position_error, orientation_error = solve(seed)
            distance = float(np.linalg.norm(solution - q_current))
            score = position_error + 0.05 * orientation_error + 0.01 * distance
            if best is None or score < best[0]:
                best = (score, solution, position_error, orientation_error)
            if index == 0 and position_error < 0.006 and orientation_error < 0.04:
                break
        if best is None:
            return None, 0.0, 0.0
        return best[1], best[2], best[3]

    def _object_boxes(self) -> list[dict[str, Any]]:
        """场景中可抓取物体的中心与半边长，用于抓取接触检测与碰撞保护。"""
        stage = self._stage
        if stage is None:
            return []
        boxes: list[dict[str, Any]] = []
        seen: set[str] = set()
        for item in (self._config or {}).get("objects") or []:
            if not isinstance(item, dict):
                continue
            object_id = str(item.get("id") or "")
            prim_path = str(
                item.get("prim_path") or self._prim_paths.get(object_id) or ""
            ).strip()
            if not prim_path or prim_path in seen:
                continue
            center = self._prim_position(prim_path)
            if center is None:
                continue
            half = 0.025
            try:
                half = max(0.001, float(item.get("size") or 0.05) * 0.5)
            except (TypeError, ValueError):
                half = 0.025
            prim = stage.GetPrimAtPath(prim_path)
            if prim is not None and prim.IsValid():
                size_attr = prim.GetAttribute("size")
                if size_attr and size_attr.IsValid():
                    try:
                        half = max(0.001, float(size_attr.Get()) * 0.5)
                    except (TypeError, ValueError):
                        pass
            seen.add(prim_path)
            boxes.append(
                {
                    "prim_path": prim_path,
                    "id": object_id or prim_path,
                    "center": np.asarray(center, dtype=np.float64),
                    "half": half,
                }
            )
        return boxes

    def _find_grasp_candidate(self, tool_pose: np.ndarray) -> dict[str, Any] | None:
        """夹爪闭合前检测位于两指之间的物体（简化接触/碰撞检测）。"""
        tool_position = tool_pose[:3, 3]
        best: dict[str, Any] | None = None
        best_distance = 1e9
        for box in self._object_boxes():
            center = box["center"]
            half = float(box["half"])
            dx = abs(float(tool_position[0] - center[0]))
            dy = abs(float(tool_position[1] - center[1]))
            max_dy = max(0.0, ARM_FINGER_OPEN_HALF_GAP_M - half) + 0.008
            if dx > half + 0.012 or dy > max_dy:
                continue
            finger_bottom = float(tool_position[2]) - ARM_FINGER_TIP_BELOW_TOOL_M
            finger_top = float(tool_position[2]) + ARM_FINGER_TOP_ABOVE_TOOL_M
            block_bottom = float(center[2]) - half
            block_top = float(center[2]) + half
            overlap = min(finger_top, block_top) - max(finger_bottom, block_bottom)
            if overlap < half:
                continue
            distance = float(np.hypot(dx, dy))
            if distance < best_distance:
                best_distance = distance
                best = box
        return best

    def _support_floor(self, prim_path: str, center: Any, half: float) -> float:
        """物体自由落体的支撑高度（地面或下方方块顶面）。"""
        floor = half
        for box in self._object_boxes():
            if box["prim_path"] == prim_path:
                continue
            other = box["center"]
            other_half = float(box["half"])
            top = float(other[2]) + other_half
            if top > float(center[2]) + half:
                continue
            if (
                abs(float(center[0]) - float(other[0])) < half + other_half - 0.002
                and abs(float(center[1]) - float(other[1])) < half + other_half - 0.002
            ):
                floor = max(floor, top + half)
        return floor

    def _release_grasped_object(self) -> None:
        """张开夹爪时解除夹持；悬空物体按简化自由落体下落到支撑面。"""
        grasped, self._grasped_object = self._grasped_object, None
        if grasped is None:
            return
        prim_path = str(grasped["prim_path"])
        center = self._prim_position(prim_path)
        if center is None:
            return
        half = float(grasped.get("half") or 0.025)
        floor = self._support_floor(prim_path, center, half)
        if float(center[2]) > floor + 0.001:
            self._falls.append(
                {
                    "prim_path": prim_path,
                    "position": list(center),
                    "velocity": 0.0,
                    "floor": floor,
                    "quat": None,
                }
            )
            LOGGER.info(
                "会话 %s 松开夹爪，物体 %s 自由落到 z=%.3f",
                self._session_id,
                prim_path,
                floor,
            )

    def _guard_arm_target(self, target: np.ndarray) -> tuple[np.ndarray, list[str]]:
        """目标位姿的简化碰撞检查：限制爪尖/手掌穿入地面或场景物体。"""
        adjusted = np.asarray(target, dtype=np.float64).reshape(3).copy()
        notes: list[str] = []
        min_z = ARM_FINGER_TIP_BELOW_TOOL_M + ARM_COLLISION_MARGIN_M
        if adjusted[2] < min_z:
            adjusted[2] = min_z
            notes.append("爪尖触地限制")
        grasped_path = (
            str(self._grasped_object["prim_path"]) if self._grasped_object else ""
        )
        gap_half = (
            max(0.0, min(1.0, float(self._gripper_value)))
            * ARM_FINGER_OPEN_HALF_GAP_M
        )
        for box in self._object_boxes():
            if box["prim_path"] == grasped_path:
                continue
            center = box["center"]
            half = float(box["half"])
            block_top = float(center[2]) + half
            block_bottom = float(center[2]) - half
            dx = abs(float(adjusted[0] - center[0]))
            dy = abs(float(adjusted[1] - center[1]))
            hand_clearance = (
                block_top + ARM_COLLISION_MARGIN_M - ARM_HAND_BOTTOM_ABOVE_TOOL_M
            )
            if (
                dx <= half + ARM_HAND_HALF_X_M
                and dy <= half + ARM_HAND_HALF_Y_M
                and adjusted[2] < hand_clearance
            ):
                adjusted[2] = hand_clearance
                notes.append(f"手掌接近 {box['id']}")
            in_x = dx <= half + ARM_FINGER_HALF_X_M
            block_y_low = float(center[1] - half) - float(adjusted[1])
            block_y_high = float(center[1] + half) - float(adjusted[1])
            left_overlap = min(-gap_half, block_y_high) > max(
                -gap_half - ARM_FINGER_THICKNESS_Y_M, block_y_low
            )
            right_overlap = min(
                gap_half + ARM_FINGER_THICKNESS_Y_M, block_y_high
            ) > max(gap_half, block_y_low)
            finger_top = float(adjusted[2]) + ARM_FINGER_TOP_ABOVE_TOOL_M
            finger_bottom = float(adjusted[2]) - ARM_FINGER_TIP_BELOW_TOOL_M
            vertical_overlap = min(finger_top, block_top) > max(
                finger_bottom, block_bottom
            )
            if in_x and (left_overlap or right_overlap) and vertical_overlap:
                finger_clearance = (
                    block_top + ARM_FINGER_TIP_BELOW_TOOL_M + ARM_COLLISION_MARGIN_M
                )
                if adjusted[2] < finger_clearance:
                    adjusted[2] = finger_clearance
                    notes.append(f"手指接近 {box['id']}")
        return adjusted, notes

    def _start_arm_motion(self, target_position: Any, duration: float, now: float) -> bool:
        """为工具中心目标位置生成 IK 解并启动关节空间插值动画。"""
        rig = self._arm_rig
        if rig is None or self._arm_q is None:
            return False
        target_world = np.asarray(target_position, dtype=np.float64).reshape(3)
        target_world, collision_notes = self._guard_arm_target(target_world)
        if collision_notes:
            LOGGER.warning(
                "会话 %s 机械臂目标 %s 触发碰撞保护（%s），调整后目标 %s",
                self._session_id,
                np.round(np.asarray(target_position, dtype=np.float64), 3).tolist(),
                "、".join(collision_notes),
                np.round(target_world, 3).tolist(),
            )
        target_in_base = target_world
        target_orientation = ARM_TOOL_DOWN_ROTATION
        stage = self._stage
        if stage is not None:
            try:
                from pxr import Usd, UsdGeom

                robot_prim = stage.GetPrimAtPath(rig["robot_path"])
                if robot_prim is not None and robot_prim.IsValid():
                    world = UsdGeom.Xformable(robot_prim).ComputeLocalToWorldTransform(
                        Usd.TimeCode.Default()
                    )
                    translation = world.ExtractTranslation()
                    rotation = _quaternion_to_matrix(
                        _gf_quat_to_array(world.ExtractRotationQuat())
                    )
                    offset = target_world - np.array(
                        [
                            float(translation[0]),
                            float(translation[1]),
                            float(translation[2]),
                        ],
                        dtype=np.float64,
                    )
                    target_in_base = rotation.T @ offset
                    target_orientation = rotation.T @ ARM_TOOL_DOWN_ROTATION
            except Exception:  # noqa: BLE001 - 机器人位于场景原点时直接使用世界坐标
                target_in_base = target_world
                target_orientation = ARM_TOOL_DOWN_ROTATION
        solution, position_error, orientation_error = self._solve_arm_ik(
            target_in_base, target_orientation
        )
        if solution is None:
            return False
        if position_error > 0.05 or orientation_error > 0.5:
            LOGGER.warning(
                "会话 %s 机械臂 IK 目标 %s 偏差较大：位置 %.3fm，姿态 %.2frad",
                self._session_id,
                np.round(target_world, 3).tolist(),
                position_error,
                orientation_error,
            )
        from_q = self._arm_q.copy()
        max_joint_delta = (
            float(np.max(np.abs(solution - from_q))) if solution.size else 0.0
        )
        speed_limited = (
            max_joint_delta * ARM_MOTION_PEAK_FACTOR / ARM_MAX_JOINT_SPEED_RAD_S
            if ARM_MAX_JOINT_SPEED_RAD_S > 0.0
            else 0.0
        )
        effective_duration = max(
            duration if duration > 0.0 else 1.0,
            speed_limited,
            ARM_MIN_MOTION_DURATION_S,
        )
        self._arm_motion = {
            "start": now,
            "duration": effective_duration,
            "from": from_q,
            "to": solution,
        }
        LOGGER.info(
            "会话 %s 机械臂运动至 %s（IK 位置偏差 %.3fm，姿态偏差 %.2frad，用时 %.2fs）",
            self._session_id,
            np.round(target_world, 3).tolist(),
            position_error,
            orientation_error,
            effective_duration,
        )
        return True

    def _start_arm_follow(
        self,
        object_from: Any,
        object_to: Any,
        duration: float,
        now: float,
    ) -> bool:
        """物体被夹持移动时，让工具中心保持相对偏移同步运动；未靠近物体则仅移动物体。"""
        tool_pose = self._arm_tool_pose()
        if tool_pose is None:
            return False
        source = np.asarray(object_from, dtype=np.float64).reshape(3)
        target = np.asarray(object_to, dtype=np.float64).reshape(3)
        if float(np.linalg.norm(target - source)) < 1e-4:
            return False
        offset = tool_pose[:3, 3] - source
        if float(np.linalg.norm(offset)) > ARM_GRASP_DISTANCE_M:
            return False
        return self._start_arm_motion(
            (target + offset).tolist(), duration if duration > 0.0 else 0.5, now
        )

    def _set_gripper_motion(self, value: float, duration: float, now: float) -> None:
        """按目标开合度（1=开，0=合）启动夹爪指关节动画。"""
        clamped = min(1.0, max(0.0, float(value)))
        self._gripper_motion = {
            "start": now,
            "duration": max(0.05, duration if duration > 0.0 else 0.3),
            "from": float(self._gripper_value),
            "to": clamped,
        }

    def _carry_grasped_object(self, previous_tool_pose: np.ndarray | None) -> None:
        """夹爪夹持物体移动时，让物体随工具中心位移同步移动。"""
        grasped = self._grasped_object
        if grasped is None or previous_tool_pose is None:
            return
        current_tool_pose = self._arm_tool_pose()
        if current_tool_pose is None:
            return
        delta = current_tool_pose[:3, 3] - previous_tool_pose[:3, 3]
        if float(np.linalg.norm(delta)) < 1e-9:
            return
        prim_path = str(grasped["prim_path"])
        position = self._prim_position(prim_path)
        if position is None:
            return
        moved = (np.asarray(position, dtype=np.float64) + delta).tolist()
        self._set_prim_pose(prim_path, moved, None)

    def _pin_grasped_object(self) -> None:
        """夹持期间把物体绝对定位到「当前工具中心 + 抓取时偏移」。

        与增量式的 ``_carry_grasped_object`` 不同，本方法每帧（含机械臂静止帧与
        命令间隙）执行，覆盖 PhysX 对动态刚体的重力积分，防止方块在两条命令之间
        掉回地面。释放夹持（``_grasped_object`` 被清空）后立即停止，交由落体逻辑。
        """
        grasped = self._grasped_object
        if grasped is None:
            return
        tool_pose = self._arm_tool_pose()
        if tool_pose is None:
            return
        prim_path = str(grasped["prim_path"])
        offset = np.asarray(grasped.get("offset", np.zeros(3)), dtype=np.float64).reshape(3)
        target = tool_pose[:3, 3] + offset
        self._set_prim_pose(prim_path, target.tolist(), None)

    def _find_close_blocker(
        self, tool_pose: np.ndarray, target_value: float
    ) -> dict[str, Any] | None:
        """检测夹爪从当前开度合拢到 ``target_value`` 的扫掠体积内是否有物体。

        手指为 Y 向对称的两条厚板（厚度 ``ARM_FINGER_THICKNESS_Y_M``），闭合过程中
        两指从当前开度内沿扫到目标开度内沿；只要任一手指扫掠带与某物体的 AABB 在
        X/Y/Z 三轴都有正重叠，就认为继续闭合会发生穿模。
        """
        tool_position = tool_pose[:3, 3]
        current_gap = (
            max(0.0, min(1.0, float(self._gripper_value))) * ARM_FINGER_OPEN_HALF_GAP_M
        )
        target_gap = (
            max(0.0, min(1.0, float(target_value))) * ARM_FINGER_OPEN_HALF_GAP_M
        )
        finger_bottom = float(tool_position[2]) - ARM_FINGER_TIP_BELOW_TOOL_M
        finger_top = float(tool_position[2]) + ARM_FINGER_TOP_ABOVE_TOOL_M
        swept_bands = (
            (-(current_gap + ARM_FINGER_THICKNESS_Y_M), -target_gap),
            (target_gap, current_gap + ARM_FINGER_THICKNESS_Y_M),
        )
        for box in self._object_boxes():
            center = box["center"]
            half = float(box["half"])
            dx = abs(float(tool_position[0] - center[0]))
            if dx > half + ARM_FINGER_HALF_X_M + ARM_COLLISION_MARGIN_M:
                continue
            block_bottom = float(center[2]) - half
            block_top = float(center[2]) + half
            if min(finger_top, block_top) <= max(finger_bottom, block_bottom):
                continue
            block_y_low = float(center[1] - half) - float(tool_position[1])
            block_y_high = float(center[1] + half) - float(tool_position[1])
            for band_low, band_high in swept_bands:
                if min(band_high, block_y_high) > max(band_low, block_y_low):
                    return box
        return None

    def _plan_gripper_close(
        self, requested_value: float
    ) -> tuple[float, dict[str, Any] | None, str | None]:
        """闭合夹爪前的统一规划：返回 ``(目标开合度, 新夹持状态, 中止原因)``。

        - 找到双指之间的抓取候选：停在恰好夹住物体的安全开合度并建立夹持；
        - 无候选但闭合扫掠会撞上近邻物体：中止闭合（目标开合度保持当前值），
          由调用方记录告警，杜绝手指直接穿过方块闭到 0；
        - 附近无阻挡：按请求值（通常为 0）正常闭合。
        """
        tool_pose = self._arm_tool_pose()
        if tool_pose is None:
            return float(requested_value), None, "tool_pose_unavailable"
        candidate = self._find_grasp_candidate(tool_pose)
        if candidate is not None:
            half = float(candidate["half"])
            safe_value = min(1.0, max(0.0, half / ARM_FINGER_OPEN_HALF_GAP_M))
            grasped = {
                "prim_path": candidate["prim_path"],
                "offset": candidate["center"] - tool_pose[:3, 3],
                "half": half,
            }
            return safe_value, grasped, None
        blocker = self._find_close_blocker(tool_pose, requested_value)
        if blocker is not None:
            return (
                float(self._gripper_value),
                None,
                f"close_sweep_blocked_by:{blocker.get('id') or blocker['prim_path']}",
            )
        return float(requested_value), None, None

    def _advance_arm_motion(self, now: float) -> None:
        """推进机械臂关节与夹爪动画，并在有变化时刷新连杆位姿。"""
        if self._arm_rig is None or self._arm_q is None:
            return
        previous_tool_pose = (
            self._arm_tool_pose() if self._grasped_object is not None else None
        )
        changed = False
        if self._arm_motion is not None:
            motion = self._arm_motion
            start_at = float(motion["start"])
            if now >= start_at:
                duration = max(1e-3, float(motion["duration"]))
                t = min(1.0, (now - start_at) / duration)
                eased = t * t * t * (t * (t * 6.0 - 15.0) + 10.0)
                self._arm_q = motion["from"] + (motion["to"] - motion["from"]) * eased
                if t >= 1.0:
                    self._arm_q = motion["to"].copy()
                    self._arm_motion = None
                changed = True
        if self._gripper_motion is not None:
            motion = self._gripper_motion
            start_at = float(motion["start"])
            if now >= start_at:
                duration = max(1e-3, float(motion["duration"]))
                t = min(1.0, (now - start_at) / duration)
                eased = t * t * (3.0 - 2.0 * t)
                self._gripper_value = float(
                    motion["from"] + (motion["to"] - motion["from"]) * eased
                )
                if t >= 1.0:
                    self._gripper_value = float(motion["to"])
                    self._gripper_motion = None
                changed = True
        if changed:
            self._apply_arm_pose()
            self._carry_grasped_object(previous_tool_pose)

    @staticmethod
    def _number(value: Any, default: float, *, minimum: float | None = None) -> float:
        try:
            number = float(default if value is None else value)
        except (TypeError, ValueError):
            number = float(default)
        if not math.isfinite(number):
            number = float(default)
        if minimum is not None:
            number = max(minimum, number)
        return number

    def _require_prim(self, prim_path: str, target: str = "") -> Any:
        stage = self._stage
        prim = stage.GetPrimAtPath(prim_path) if stage is not None and prim_path else None
        if prim is None or not prim.IsValid():
            raise CommandError("prim_not_found", f"目标 Prim 不存在：{target or prim_path}")
        return prim

    def _grasped_id(self) -> str | None:
        grasped = self._grasped_object
        if not grasped:
            return None
        prim_path = str(grasped.get("prim_path") or "")
        for obj in (self._config or {}).get("objects") or []:
            if not isinstance(obj, dict):
                continue
            obj_id = str(obj.get("id") or "")
            obj_path = str(obj.get("prim_path") or self._prim_paths.get(obj_id) or "")
            if obj_id and obj_path == prim_path:
                return obj_id
        return prim_path or None

    def _find_robot_grasp_pose(self, target: str, pose_name: str) -> dict[str, Any] | None:
        robots = [
            item for item in (self._config or {}).get("robots") or [] if isinstance(item, dict)
        ]
        selected: dict[str, Any] | None = None
        if target:
            for item in robots:
                if str(item.get("id") or "") == target or str(item.get("prim_path") or "") == target:
                    selected = item
                    break
        if selected is None and robots:
            selected = robots[0]
        if selected is None:
            return None
        poses = selected.get("grasp_poses")
        if isinstance(poses, dict):
            pose = poses.get(pose_name)
            if isinstance(pose, dict):
                return pose
        return None

    def _usd_world_matrix(self, prim_path: str) -> np.ndarray | None:
        try:
            from pxr import Usd, UsdGeom

            stage = self._stage
            prim = stage.GetPrimAtPath(prim_path) if stage is not None and prim_path else None
            if prim is None or not prim.IsValid():
                return None
            matrix = UsdGeom.Xformable(prim).ComputeLocalToWorldTransform(Usd.TimeCode.Default())
            return np.asarray(
                [[float(matrix[row][col]) for col in range(4)] for row in range(4)],
                dtype=np.float64,
            )
        except Exception:  # noqa: BLE001
            return None

    def _tool_world_pose_dict(self) -> dict[str, Any] | None:
        tool_pose = self._arm_tool_pose()
        if tool_pose is None:
            return None
        rig = self._arm_rig
        world = (
            self._usd_world_matrix(str(rig.get("robot_path") or ""))
            if rig is not None
            else None
        )
        pose = world @ tool_pose if world is not None else tool_pose
        return {
            "position": [float(v) for v in pose[:3, 3]],
            "orientation": [float(v) for v in _matrix_to_quaternion(pose[:3, :3])],
        }

    def _prim_orientation(self, prim_path: str) -> list[float]:
        try:
            from pxr import Usd, UsdGeom

            stage = self._stage
            prim = stage.GetPrimAtPath(prim_path) if stage is not None and prim_path else None
            if prim is None or not prim.IsValid():
                return [1.0, 0.0, 0.0, 0.0]
            xformable = UsdGeom.Xformable(prim)
            for op in xformable.GetOrderedXformOps():
                if op.GetOpName() == "xformOp:orient":
                    quat = _gf_quat_to_array(op.Get())
                    return [float(v) for v in quat]
            matrix = xformable.ComputeLocalToWorldTransform(Usd.TimeCode.Default())
            quat = _gf_quat_to_array(matrix.ExtractRotationQuat())
            return [float(v) for v in quat]
        except Exception:  # noqa: BLE001
            return [1.0, 0.0, 0.0, 0.0]

    def _reset_scene_state(self) -> None:
        """复位场景：清空动画与夹持、机械臂回零、物体回 initial_pose、仿真时钟归零。"""
        self._clear_motions()
        self._grasped_object = None
        self._gripper_value = 0.0
        if self._arm_q is not None:
            self._arm_q = np.zeros_like(self._arm_q)
        self._apply_arm_pose()
        self._sim_time = 0.0
        for asset_id, pose in self._initial_poses.items():
            prim_path = str(pose.get("prim_path") or self._prim_paths.get(asset_id) or "")
            if not prim_path:
                continue
            position = [
                float(v) for v in _vector(pose.get("position"), 3, (0.0, 0.0, 0.025))
            ]
            orientation = [
                float(v)
                for v in _vector(pose.get("orientation"), 4, (1.0, 0.0, 0.0, 0.0))
            ]
            self._set_prim_pose(prim_path, position, orientation)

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

    def _build_job_result(self, active: dict[str, Any]) -> dict[str, Any]:
        command = active.get("command") if isinstance(active.get("command"), dict) else {}
        kind = str(active.get("kind") or command.get("kind") or "")
        target = str(command.get("target") or "")
        extra = (
            active.get("result_extra") if isinstance(active.get("result_extra"), dict) else {}
        )
        params = command.get("params") if isinstance(command.get("params"), dict) else {}
        prim_path = str(
            extra.get("prim_path") or (self._resolve_command_prim(command) if target else "")
        )
        joints = (
            [float(v) for v in self._arm_q.tolist()] if self._arm_q is not None else []
        )
        if kind == "arm.move_pose":
            tool = self._tool_world_pose_dict()
            requested = [
                float(v) for v in _vector(command.get("position"), 3, (0.0, 0.0, 0.0))
            ]
            orientation = [
                float(v)
                for v in _vector(command.get("orientation"), 4, (1.0, 0.0, 0.0, 0.0))
            ]
            final_pose = tool or {"position": requested, "orientation": orientation}
            return {
                "target": target,
                "final_pose": final_pose,
                **final_pose,
                "joints": joints,
            }
        if kind == "arm.move_joints":
            return {
                "target": target,
                "joints": joints or [float(v) for v in extra.get("joints") or []],
                "duration": extra.get("duration"),
            }
        if kind == "arm.home":
            tool = self._tool_world_pose_dict()
            final_pose = tool or {
                "position": [
                    float(v)
                    for v in _vector(extra.get("target_position"), 3, (0.0, 0.0, 0.0))
                ],
                "orientation": [1.0, 0.0, 0.0, 0.0],
            }
            return {
                "target": target,
                "pose": extra.get("pose")
                or str(command.get("pose") or params.get("pose") or "home"),
                "final_pose": final_pose,
                **final_pose,
                "joints": joints,
            }
        if kind in {"arm.move_by", "arm.approach_object"}:
            tool = self._tool_world_pose_dict()
            final_pose = tool or {
                "position": [
                    float(v)
                    for v in (extra.get("requested_position") or [0.0, 0.0, 0.0])
                ],
                "orientation": [1.0, 0.0, 0.0, 0.0],
            }
            return {
                "target": target,
                "final_pose": final_pose,
                **final_pose,
                "joints": joints,
                "delta": extra.get("delta"),
                "requested_position": extra.get("requested_position"),
            }
        if kind == "object.move_by":
            position = self._prim_position(prim_path) if prim_path else None
            if position is None:
                position = extra.get("requested_position") or [0.0, 0.0, 0.0]
            final_pose = {
                "position": [float(v) for v in position],
                "orientation": self._prim_orientation(prim_path)
                if prim_path
                else [1.0, 0.0, 0.0, 0.0],
            }
            grasped = self._grasped_id()
            return {
                "target": target,
                "final_pose": final_pose,
                **final_pose,
                "delta": extra.get("delta"),
                "carried": bool(extra.get("carried")) or bool(
                    grasped and grasped in {target, prim_path}
                ),
            }
        if kind == "arm.set_gripper":
            return {
                "target": target,
                "value": float(self._gripper_value),
                "grasped": self._grasped_id(),
            }
        if kind == "object.move":
            position = self._prim_position(prim_path) if prim_path else None
            if position is None:
                position = extra.get("requested_position") or [0.0, 0.0, 0.0]
            final_pose = {
                "position": [float(v) for v in position],
                "orientation": self._prim_orientation(prim_path)
                if prim_path
                else (extra.get("orientation") or [1.0, 0.0, 0.0, 0.0]),
            }
            grasped = self._grasped_id()
            carried = bool(extra.get("carried")) or bool(
                grasped and grasped in {target, prim_path}
            )
            return {
                "target": target,
                "final_pose": final_pose,
                **final_pose,
                "carried": carried,
            }
        if kind == "object.drop":
            position = self._prim_position(prim_path) if prim_path else None
            if position is None:
                position = extra.get("requested_position") or [0.0, 0.0, 0.0]
            rest_pose = {
                "position": [float(v) for v in position],
                "orientation": self._prim_orientation(prim_path)
                if prim_path
                else (extra.get("orientation") or [1.0, 0.0, 0.0, 0.0]),
            }
            return {
                "target": target,
                "rest_pose": rest_pose,
                **rest_pose,
                "released": bool(extra.get("released", True)),
            }
        if kind == "arm.stop":
            return {
                "stopped_at": {"joints": joints, "gripper": float(self._gripper_value)}
            }
        return {"target": target, "kind": kind}

    def _execute_arm_plan(
        self,
        target: str,
        prim_path: str,
        position: Any,
        orientation: Any,
        duration: float,
        now: float,
        job: dict[str, Any] | None,
    ) -> dict[str, Any] | None:
        """执行 plan_arm 路径：优先 IK 关节动画，无运动学绑定则回退两段 Prim 动画。"""
        if self._start_arm_motion(position, duration, now):
            return None
        self._require_prim(prim_path, target)
        start = self._prim_position(prim_path) or [0.0, 0.0, 0.0]
        total = duration if duration > 0.0 else 1.0
        mid = [
            (start[0] + position[0]) * 0.5,
            (start[1] + position[1]) * 0.5,
            max(start[2], position[2]) + 0.15,
        ]
        self._motions.append(
            {
                "prim_path": prim_path,
                "start": now,
                "duration": total * 0.5,
                "from": start,
                "to": mid,
                "quat": orientation,
            }
        )
        self._motions.append(
            {
                "prim_path": prim_path,
                "start": now + total * 0.5,
                "duration": total * 0.5,
                "from": mid,
                "to": position,
                "quat": orientation,
            }
        )
        if job is not None:
            job["result_extra"]["prim_path"] = prim_path
        LOGGER.info(
            "会话 %s 执行机械臂路径规划：%s -> %s（%d 段）",
            self._session_id,
            prim_path,
            position,
            2,
        )
        return None

    def _execute_command(
        self, command: dict[str, Any], job: dict[str, Any] | None = None
    ) -> dict[str, Any] | None:
        """执行一条原子命令：即时命令返回 result，动画命令启动运动后返回 None。"""
        kind = str(command.get("kind") or "")
        target = str(command.get("target") or "")
        params = command.get("params") if isinstance(command.get("params"), dict) else {}
        prim_path = self._resolve_command_prim(command) if target else ""
        position = _vector(command.get("position"), 3, (0.0, 0.0, 0.0))
        orientation = _vector(command.get("orientation"), 4, (1.0, 0.0, 0.0, 0.0))
        duration = self._number(command.get("duration"), 0.0, minimum=0.0)
        height = self._number(command.get("height"), 0.3, minimum=0.0)
        grip_value = min(1.0, max(0.0, self._number(command.get("value", 1.0), 1.0)))
        now = self._sim_time
        if kind == "arm.move_pose":
            return self._execute_arm_plan(
                target, prim_path, position, orientation, duration, now, job
            )
        if kind in {"arm.move_by", "arm.approach_object"}:
            delta_raw = (command.get("params") or {}).get("delta")
            if delta_raw is None:
                delta_raw = params.get("delta")
            delta = _vector(delta_raw, 3, (0.0, 0.0, 0.0))
            tool = self._tool_world_pose_dict()
            start = (
                [float(v) for v in tool["position"]]
                if tool is not None
                else (self._prim_position(prim_path) or [0.0, 0.0, 0.0])
            )
            if kind == "arm.approach_object":
                object_path = self._resolve_command_prim({"target": target})
                object_position = self._prim_position(object_path)
                if object_position is None:
                    raise CommandError("prim_not_found", f"无法定位目标物体：{target}")
                effective_delta = [0.0, 0.0, height]
                target_position = [
                    float(object_position[0]),
                    float(object_position[1]),
                    float(object_position[2] + height),
                ]
            else:
                effective_delta = delta
                target_position = [start[index] + delta[index] for index in range(3)]
            if job is not None:
                job["result_extra"].update(
                    {
                        "start_position": start,
                        "requested_position": target_position,
                        "delta": effective_delta,
                    }
                )
            # 复用 plan_arm 的 IK / 两段抬升动画路径，仅替换绝对目标位置。
            return self._execute_arm_plan(
                target, prim_path, target_position, orientation, duration, now, job
            )
        if kind == "arm.move_joints":
            rig = self._arm_rig
            if rig is None or self._arm_q is None:
                raise CommandError(
                    "arm_not_available", "机械臂运动学尚未绑定，无法执行 arm.move_joints"
                )
            joints_raw = command.get("joints")
            if joints_raw is None:
                joints_raw = params.get("joints")
            if not isinstance(joints_raw, (list, tuple)) or not joints_raw:
                raise CommandError(
                    "invalid_joints", "arm.move_joints 需要非空 joints 数组"
                )
            if len(joints_raw) != int(self._arm_q.size):
                raise CommandError(
                    "joints_length_mismatch",
                    f"joints 长度 {len(joints_raw)} 与机械臂关节数 {int(self._arm_q.size)} 不一致",
                )
            chain = rig["chain_joints"]
            lower = np.array(
                [min(float(j["lower"]), float(j["upper"])) for j in chain],
                dtype=np.float64,
            )
            upper = np.array(
                [max(float(j["lower"]), float(j["upper"])) for j in chain],
                dtype=np.float64,
            )
            target_q = np.clip(
                np.asarray([float(item) for item in joints_raw], dtype=np.float64),
                lower,
                upper,
            )
            raw_speed = command.get("max_speed_rad_s")
            if raw_speed is None:
                raw_speed = params.get("max_speed_rad_s")
            max_speed = self._number(
                raw_speed, ARM_MAX_JOINT_SPEED_RAD_S, minimum=0.05
            )
            max_delta = (
                float(np.max(np.abs(target_q - self._arm_q))) if target_q.size else 0.0
            )
            effective_duration = max(
                duration if duration > 0.0 else 0.0,
                max_delta * ARM_MOTION_PEAK_FACTOR / max_speed,
                ARM_MIN_MOTION_DURATION_S,
            )
            self._arm_motion = {
                "start": now,
                "duration": effective_duration,
                "from": self._arm_q.copy(),
                "to": target_q,
            }
            if job is not None:
                job["result_extra"]["joints"] = [float(v) for v in target_q]
                job["result_extra"]["duration"] = effective_duration
            LOGGER.info(
                "会话 %s 关节空间运动至 %s（用时 %.2fs）",
                self._session_id,
                np.round(target_q, 3).tolist(),
                effective_duration,
            )
            return None
        if kind == "arm.home":
            rig = self._arm_rig
            if rig is None or self._arm_q is None:
                raise CommandError(
                    "arm_not_available", "机械臂运动学尚未绑定，无法执行 arm.home"
                )
            pose_name = (
                str(command.get("pose") or params.get("pose") or "home").strip() or "home"
            )
            position_override = command.get("position")
            if position_override is None:
                position_override = params.get("position")
            target_position: list[float] | None = None
            if position_override is not None:
                target_position = _vector(position_override, 3, (0.0, 0.0, 0.0))
                if not self._start_arm_motion(target_position, duration, now):
                    raise CommandError(
                        "ik_failed", f"机械臂回位 IK 求解失败：{target_position}"
                    )
            elif pose_name == "home":
                target_q = np.zeros(int(self._arm_q.size), dtype=np.float64)
                max_delta = float(np.max(np.abs(target_q - self._arm_q)))
                effective_duration = max(
                    duration if duration > 0.0 else 0.0,
                    max_delta * ARM_MOTION_PEAK_FACTOR / ARM_MAX_JOINT_SPEED_RAD_S,
                    ARM_MIN_MOTION_DURATION_S,
                )
                self._arm_motion = {
                    "start": now,
                    "duration": effective_duration,
                    "from": self._arm_q.copy(),
                    "to": target_q,
                }
                LOGGER.info(
                    "会话 %s 机械臂回零（用时 %.2fs）",
                    self._session_id,
                    effective_duration,
                )
            else:
                config_pose = self._find_robot_grasp_pose(target, pose_name)
                if config_pose is None:
                    raise CommandError("unknown_pose", f"未知命名位姿：{pose_name}")
                target_position = [
                    float(v)
                    for v in _vector(config_pose.get("position"), 3, (0.0, 0.0, 0.0))
                ]
                if not self._start_arm_motion(target_position, duration, now):
                    raise CommandError(
                        "ik_failed", f"机械臂回位 IK 求解失败：{pose_name}"
                    )
            if job is not None:
                job["result_extra"]["pose"] = pose_name
                if target_position is not None:
                    job["result_extra"]["target_position"] = target_position
            return None
        if kind == "arm.stop":
            self._clear_motions()
            return {
                "stopped_at": {
                    "joints": [float(v) for v in self._arm_q.tolist()]
                    if self._arm_q is not None
                    else [],
                    "gripper": float(self._gripper_value),
                }
            }
        if kind == "arm.set_gripper":
            if self._arm_rig is None or not self._arm_rig.get("gripper_joints"):
                return {"target": target, "value": grip_value, "grasped": None}
            target_value = grip_value
            close_abort: str | None = None
            if grip_value <= 0.5:
                target_value, planned_grasped, close_abort = self._plan_gripper_close(
                    grip_value
                )
                if close_abort is not None:
                    # 穿模防护：闭合扫掠会穿过近邻方块时保持当前开度，不启动闭合动画，
                    # 避免夹爪在未对准/未张开重抓时直接穿过物体闭到 0。
                    target_value = float(self._gripper_value)
                    LOGGER.warning(
                        "会话 %s 夹爪闭合被碰撞安全中止（%s），保持开合度 %.2f",
                        self._session_id,
                        close_abort,
                        target_value,
                    )
                    return {
                        "target": target or prim_path,
                        "value": target_value,
                        "aborted": "close_blocked",
                        "reason": close_abort,
                        "grasped": None,
                    }
                self._grasped_object = planned_grasped
                if planned_grasped is not None:
                    LOGGER.info(
                        "会话 %s 夹爪接触物体 %s，停在开合度 %.2f（避免穿透）",
                        self._session_id,
                        planned_grasped["prim_path"],
                        target_value,
                    )
                else:
                    LOGGER.warning(
                        "会话 %s 夹爪闭合未检测到可抓取物体（闭合路径无阻挡，按请求闭合）",
                        self._session_id,
                    )
            else:
                self._release_grasped_object()
            self._set_gripper_motion(target_value, duration or 0.3, now)
            LOGGER.info(
                "会话 %s 设置夹爪开合：%s -> %.2f（1=开，0=合）",
                self._session_id,
                target or prim_path,
                target_value,
            )
            return None
        if kind == "object.move_by":
            delta_raw = (command.get("params") or {}).get("delta")
            if delta_raw is None:
                delta_raw = params.get("delta")
            delta = _vector(delta_raw, 3, (0.0, 0.0, 0.0))
            self._require_prim(prim_path, target)
            start = self._prim_position(prim_path) or [0.0, 0.0, 0.0]
            target_position = [start[index] + delta[index] for index in range(3)]
            if job is not None:
                job["result_extra"].update(
                    {
                        "start_position": start,
                        "requested_position": target_position,
                        "delta": delta,
                    }
                )
            # 复用 move_object 的夹持联动与动画路径。
            kind = "object.move"
            position = target_position
        if kind == "object.move":
            self._require_prim(prim_path, target)
            start = self._prim_position(prim_path) or [0.0, 0.0, 0.0]
            grasped = self._grasped_object
            carried = False
            if (
                duration > 0.0
                and grasped is not None
                and str(grasped.get("prim_path")) == prim_path
            ):
                tool_target = np.asarray(position, dtype=np.float64) - np.asarray(
                    grasped.get("offset", np.zeros(3, dtype=np.float64)),
                    dtype=np.float64,
                )
                carried = self._start_arm_motion(tool_target.tolist(), duration, now)
            if carried:
                LOGGER.info(
                    "会话 %s 夹持移动物体：%s -> %s",
                    self._session_id,
                    prim_path,
                    position,
                )
            else:
                if duration > 0.0:
                    self._motions.append(
                        {
                            "prim_path": prim_path,
                            "start": now,
                            "duration": duration,
                            "from": start,
                            "to": position,
                            "quat": orientation,
                        }
                    )
                    self._start_arm_follow(start, position, duration, now)
                else:
                    self._set_prim_pose(prim_path, position, orientation)
                LOGGER.info(
                    "会话 %s 执行物体移动：%s -> %s",
                    self._session_id,
                    prim_path,
                    position,
                )
            if job is not None:
                job["result_extra"].update(
                    {
                        "target": target,
                        "prim_path": prim_path,
                        "requested_position": position,
                        "orientation": orientation,
                        "carried": carried,
                    }
                )
            return None
        if kind == "object.drop":
            self._require_prim(prim_path, target)
            current = self._prim_position(prim_path) or [0.0, 0.0, 0.0]
            # 挑战场景参数：
            #   slip=true            运输途中夹爪快速松开再闭合，物体带随机水平速度滑落
            #   random_offset_xy=r   落点在 XY 上叠加 [0,r) 随机极坐标偏移（故意没对齐）
            #   scripted_fall=true   即使 prim 带 RigidBodyAPI 也走确定性脚本落体
            slip = bool(params.get("slip"))
            random_offset = [0.0, 0.0]
            raw_offset = params.get("random_offset_xy", params.get("random_xy"))
            if raw_offset is not None:
                if isinstance(raw_offset, (list, tuple)) and len(raw_offset) >= 2:
                    random_offset = [float(raw_offset[0]), float(raw_offset[1])]
                else:
                    radius = max(0.0, float(raw_offset))
                    angle = random.uniform(0.0, math.tau)
                    distance = random.uniform(0.0, radius)
                    random_offset = [
                        math.cos(angle) * distance,
                        math.sin(angle) * distance,
                    ]
            slip_velocity: list[float] | None = None
            if slip:
                # 打滑发生在物体当前被夹持位置：直接脱手，不做目标位姿插值。
                base = list(current)
                drop_start = list(current)
                grasped_for_half = self._grasped_object
                half = (
                    float(grasped_for_half.get("half") or 0.025)
                    if grasped_for_half is not None
                    else 0.025
                )
                floor_z = self._support_floor(prim_path, current, half)
            else:
                base = position if any(abs(v) > 1e-9 for v in position) else current
                base = [
                    float(base[0]) + random_offset[0],
                    float(base[1]) + random_offset[1],
                    float(base[2]),
                ]
                drop_start = [base[0], base[1], base[2] + height]
                floor_z = float(base[2])
            grasped = self._grasped_object
            holding = grasped is not None and str(grasped.get("prim_path")) == prim_path
            if holding:
                self._grasped_object = None
            self._set_prim_pose(prim_path, drop_start, orientation)
            tool_pose = self._arm_tool_pose()
            near = (
                tool_pose is not None
                and self._arm_rig is not None
                and self._arm_rig.get("gripper_joints")
                and float(np.linalg.norm(tool_pose[:3, 3] - np.asarray(current)))
                <= ARM_GRASP_DISTANCE_M
            )
            if slip:
                # 快速张开（0.10s），0.22s 后再快速闭合（0.12s），模拟运输途中意外打滑。
                self._set_gripper_motion(1.0, 0.1, now)
                self._pending_gripper_close_at = now + 0.22
                speed_max = max(0.0, float(params.get("slip_speed_xy", 0.12)))
                speed_min = max(0.0, float(params.get("slip_speed_min", min(0.04, speed_max))))
                speed = random.uniform(speed_min, max(speed_min, speed_max))
                angle = random.uniform(0.0, math.tau)
                slip_velocity = [
                    math.cos(angle) * speed,
                    math.sin(angle) * speed,
                    float(params.get("slip_vz", 0.0)),
                ]
            elif holding or near:
                self._set_gripper_motion(1.0, duration if duration > 0.0 else 0.3, now)
                if duration > 0.0 and not holding:
                    self._start_arm_follow(current, base, duration, now)
            has_rigid = False
            try:
                from pxr import UsdPhysics

                rigid_prim = (
                    self._stage.GetPrimAtPath(prim_path) if self._stage is not None else None
                )
                has_rigid = bool(
                    rigid_prim is not None
                    and rigid_prim.IsValid()
                    and rigid_prim.HasAPI(UsdPhysics.RigidBodyAPI)
                )
            except Exception as rigid_exc:  # noqa: BLE001 - 非物理场景走脚本自由落体
                LOGGER.warning(
                    "会话 %s 检测 %s RigidBodyAPI 失败，按非刚体处理：%s",
                    self._session_id,
                    prim_path,
                    rigid_exc,
                )
                has_rigid = False
            scripted_fall = bool(params.get("scripted_fall"))
            if slip or scripted_fall or not has_rigid:
                self._falls.append(
                    {
                        "prim_path": prim_path,
                        "position": drop_start,
                        "velocity": slip_velocity if slip_velocity is not None else 0.0,
                        "floor": floor_z,
                        "quat": orientation,
                        "restitution": float(params.get("restitution", 0.0) or 0.0),
                    }
                )
            if job is not None:
                job["result_extra"].update(
                    {
                        "target": target,
                        "prim_path": prim_path,
                        "requested_position": position,
                        "orientation": orientation,
                        "released": bool(slip or holding or near),
                        "slip": slip,
                        "slip_velocity": slip_velocity,
                        "random_offset": random_offset if raw_offset is not None else None,
                        "floor_z": floor_z,
                    }
                )
            LOGGER.info(
                "会话 %s 执行物体掉落：%s 起点 %s 高度 %.3fm（物理=%s, slip=%s, offset=%s）",
                self._session_id,
                prim_path,
                drop_start,
                height,
                has_rigid,
                slip,
                random_offset if raw_offset is not None else [0.0, 0.0],
            )
            return None
        if kind == "object.reset_pose":
            self._require_prim(prim_path, target)
            initial = self._initial_poses.get(target)
            if initial is None:
                for item in (self._config or {}).get("objects") or []:
                    if isinstance(item, dict) and str(item.get("id") or "") == target:
                        pose_raw = (
                            item.get("initial_pose")
                            if isinstance(item.get("initial_pose"), dict)
                            else {}
                        )
                        initial = {
                            "position": _vector(
                                pose_raw.get("position"), 3, (0.0, 0.0, 0.025)
                            ),
                            "orientation": _vector(
                                pose_raw.get("orientation"), 4, (1.0, 0.0, 0.0, 0.0)
                            ),
                            "prim_path": prim_path,
                        }
                        break
            if initial is None:
                raise CommandError(
                    "initial_pose_not_found", f"物体 {target} 没有可用的 initial_pose"
                )
            pose_position = [
                float(v) for v in _vector(initial.get("position"), 3, (0.0, 0.0, 0.025))
            ]
            pose_orientation = [
                float(v)
                for v in _vector(initial.get("orientation"), 4, (1.0, 0.0, 0.0, 0.0))
            ]
            if (
                self._grasped_object is not None
                and str(self._grasped_object.get("prim_path")) == prim_path
            ):
                self._grasped_object = None
            self._motions = [
                motion
                for motion in self._motions
                if str(motion.get("prim_path")) != prim_path
            ]
            self._falls = [
                fall for fall in self._falls if str(fall.get("prim_path")) != prim_path
            ]
            if not self._set_prim_pose(prim_path, pose_position, pose_orientation):
                raise CommandError("pose_set_failed", f"设置物体 {target} 位姿失败")
            return {
                "target": target,
                "pose": {"position": pose_position, "orientation": pose_orientation},
            }
        if kind == "object.get_pose":
            self._require_prim(prim_path, target)
            current_position = self._prim_position(prim_path)
            if current_position is None:
                raise CommandError(
                    "prim_not_found", f"无法读取物体位姿：{target or prim_path}"
                )
            return {
                "target": target,
                "position": [float(v) for v in current_position],
                "orientation": self._prim_orientation(prim_path),
            }
        if kind == "robot.get_state":
            return {
                "target": target,
                "joints": [float(v) for v in self._arm_q.tolist()]
                if self._arm_q is not None
                else [],
                "gripper": float(self._gripper_value),
                "grasped": self._grasped_id(),
                "tool_pose": self._tool_world_pose_dict(),
            }
        if kind == "scene.get_state":
            raw_ids = command.get("ids")
            if raw_ids is None:
                raw_ids = params.get("ids")
            ids_filter = (
                {str(item) for item in raw_ids}
                if isinstance(raw_ids, (list, tuple))
                else None
            )
            assets: dict[str, Any] = {}
            cfg = self._config or {}
            for key in ("robots", "objects", "cameras"):
                for item in cfg.get(key) or []:
                    if not isinstance(item, dict):
                        continue
                    asset_id = str(item.get("id") or "")
                    if not asset_id or (
                        ids_filter is not None and asset_id not in ids_filter
                    ):
                        continue
                    path = str(
                        item.get("prim_path") or self._prim_paths.get(asset_id) or ""
                    )
                    pos = self._prim_position(path) if path else None
                    assets[asset_id] = {
                        "id": asset_id,
                        "kind": str(item.get("kind") or key[:-1]),
                        "prim_path": path,
                        "position": [float(v) for v in pos] if pos is not None else None,
                        "orientation": self._prim_orientation(path) if path else None,
                    }
            return {
                "assets": assets,
                "paused": bool(self._paused),
                "simulation_time": float(self._sim_time),
                "phase": "paused" if self._paused else "running",
            }
        if kind == "camera.capture":
            return self._capture_camera(command)
        if kind == "camera.configure":
            return self._configure_camera_target(target, params)
        if kind == "sensor.read":
            return self._read_sensor(target, params)
        if kind == "world.pause":
            self._paused = True
            try:
                import omni.timeline

                omni.timeline.get_timeline_interface().pause()
            except Exception:  # noqa: BLE001 - 非 Kit 环境无 timeline
                pass
            return {"paused": True}
        if kind == "world.resume":
            self._paused = False
            try:
                import omni.timeline

                omni.timeline.get_timeline_interface().play()
            except Exception:  # noqa: BLE001
                pass
            return {"paused": False}
        if kind == "world.step":
            frames_raw = command.get("frames")
            if frames_raw is None:
                frames_raw = params.get("frames", 1)
            frames = max(1, int(self._number(frames_raw, 1.0)))
            scene_cfg = (self._config or {}).get("scene")
            if not isinstance(scene_cfg, dict):
                scene_cfg = {}
            dt = self._number(scene_cfg.get("physics_dt"), 1.0 / 60.0, minimum=1e-4)
            for _ in range(frames):
                self._sim_time += dt
                self._advance_motions(self._sim_time, dt)
            return {
                "stepped_frames": frames,
                "physics_dt": dt,
                "simulation_time": float(self._sim_time),
                "paused": bool(self._paused),
            }
        if kind == "world.reset":
            scene_name = command.get("scene")
            if scene_name is None:
                scene_name = params.get("scene")
            self._paused = False
            timeline = None
            try:
                import omni.timeline

                timeline = omni.timeline.get_timeline_interface()
                # 先停止时间轴：PhysX 回到初始作者态（速度/穿模/刚体休眠全部清除），
                # 同时不重启 Isaac Sim 进程、不重新加载 USD。
                timeline.stop()
            except Exception:  # noqa: BLE001 - 无时间轴接口（纯脚本模式）时仍执行脚本复位
                timeline = None
            # 再复位脚本态：清空动画/落体/夹持，并把物体与机械臂显式写回初始位姿。
            self._reset_scene_state()
            try:
                if timeline is not None:
                    timeline.play()
            except Exception:  # noqa: BLE001
                pass
            return {
                "reset": True,
                "timeline": "stop-reset-play",
                "scene": str(scene_name or ""),
                "simulation_time": float(self._sim_time),
            }
        if kind == "world.load_scene":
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
        raise CommandError("unknown_command_kind", f"未知控制命令类型：{kind}")

    def _advance_motions(self, now: float, dt: float) -> None:
        # 恶作剧「快速松开再闭合」的二段闭合：在预定仿真时刻启动闭合补间。
        if (
            self._pending_gripper_close_at is not None
            and now >= self._pending_gripper_close_at
            and self._gripper_motion is None
        ):
            self._pending_gripper_close_at = None
            # 打滑定时闭合只是空手动作：此时物体已脱手并交由脚本落体接管，
            # 绝不重新建立夹持；仅在闭合扫掠会穿过近邻物体时中止闭合以防穿模。
            pending_tool_pose = self._arm_tool_pose()
            pending_blocker = (
                self._find_close_blocker(pending_tool_pose, 0.0)
                if pending_tool_pose is not None
                else None
            )
            if pending_blocker is not None:
                LOGGER.warning(
                    "会话 %s 打滑后自动闭合被碰撞保护中止（close_sweep_blocked_by:%s），保持开合度 %.2f",
                    self._session_id,
                    pending_blocker.get("id") or pending_blocker["prim_path"],
                    float(self._gripper_value),
                )
            else:
                self._set_gripper_motion(0.0, 0.12, now)
        self._advance_arm_motion(now)
        # 夹持期间无条件钉住物体：即使机械臂动画已结束或处于两条命令之间的间隙，
        # 也要每帧把物体固定在工具中心 + 抓取偏移，避免动态刚体被 PhysX 重力拉回地面。
        self._pin_grasped_object()
        if self._motions:
            remaining: list[dict[str, Any]] = []
            for motion in self._motions:
                start_at = float(motion["start"])
                if now < start_at:
                    remaining.append(motion)
                    continue
                duration = max(1e-3, float(motion["duration"]))
                t = min(1.0, (now - start_at) / duration)
                eased = t * t * (3.0 - 2.0 * t)
                source = motion["from"]
                target = motion["to"]
                position = [
                    source[i] + (target[i] - source[i]) * eased for i in range(3)
                ]
                self._set_prim_pose(motion["prim_path"], position, motion.get("quat"))
                if t < 1.0:
                    remaining.append(motion)
            self._motions = remaining
        if self._falls:
            still_falling: list[dict[str, Any]] = []
            for fall in self._falls:
                position = list(fall["position"])
                velocity = fall.get("velocity")
                floor_z = float(fall["floor"])
                if isinstance(velocity, (list, tuple)):
                    # 3D 速度：滑落/随机扰动时带水平初速度，重力只作用于 Z。
                    vx = float(velocity[0]) if len(velocity) > 0 else 0.0
                    vy = float(velocity[1]) if len(velocity) > 1 else 0.0
                    vz = (float(velocity[2]) if len(velocity) > 2 else 0.0) - GRAVITY_MPS2 * dt
                    position[0] = float(position[0]) + vx * dt
                    position[1] = float(position[1]) + vy * dt
                    position[2] = float(position[2]) + vz * dt
                    if position[2] <= floor_z:
                        position[2] = floor_z
                        self._set_prim_pose(fall["prim_path"], position, fall.get("quat"))
                        restitution = float(fall.get("restitution") or 0.0)
                        if restitution > 0.0 and abs(vz) > 0.25:
                            # 可选的一次简单弹跳（挑战场景默认 restitution=0 落地即停）。
                            fall["position"] = position
                            fall["velocity"] = [vx * 0.4, vy * 0.4, -vz * restitution]
                            still_falling.append(fall)
                        continue
                    fall["position"] = position
                    fall["velocity"] = [vx, vy, vz]
                    self._set_prim_pose(fall["prim_path"], position, fall.get("quat"))
                    still_falling.append(fall)
                    continue
                # 兼容旧的标量 Z 速度落体（张开夹爪释放等路径）。
                fall["velocity"] = float(velocity) - GRAVITY_MPS2 * dt
                position[2] = float(position[2]) + float(fall["velocity"]) * dt
                if position[2] <= floor_z:
                    position[2] = floor_z
                    self._set_prim_pose(fall["prim_path"], position, fall.get("quat"))
                    continue
                fall["position"] = position
                self._set_prim_pose(fall["prim_path"], position, fall.get("quat"))
                still_falling.append(fall)
            self._falls = still_falling

    def _prim_position(self, prim_path: str) -> list[float] | None:
        try:
            from pxr import Usd, UsdGeom

            stage = self._stage
            prim = stage.GetPrimAtPath(prim_path) if stage is not None else None
            if prim is None or not prim.IsValid():
                return None
            xformable = UsdGeom.Xformable(prim)
            for op in xformable.GetOrderedXformOps():
                if op.GetOpName() == "xformOp:translate":
                    value = op.Get()
                    return [float(value[0]), float(value[1]), float(value[2])]
            matrix = xformable.ComputeLocalToWorldTransform(Usd.TimeCode.Default())
            translation = matrix.ExtractTranslation()
            return [float(translation[0]), float(translation[1]), float(translation[2])]
        except Exception:  # noqa: BLE001
            return None

    def _set_prim_pose(
        self, prim_path: str, position: list[float], orientation: list[float] | None
    ) -> bool:
        try:
            from pxr import Gf, UsdGeom

            stage = self._stage
            prim = stage.GetPrimAtPath(prim_path) if stage is not None else None
            if prim is None or not prim.IsValid():
                return False
            xformable = UsdGeom.Xformable(prim)
            translate_op = None
            orient_op = None
            for op in xformable.GetOrderedXformOps():
                name = op.GetOpName()
                if name == "xformOp:translate" and translate_op is None:
                    translate_op = op
                elif name == "xformOp:orient" and orient_op is None:
                    orient_op = op
            if translate_op is None:
                translate_op = xformable.AddTranslateOp()
            translate_op.Set(
                Gf.Vec3d(float(position[0]), float(position[1]), float(position[2]))
            )
            if orientation is not None:
                if orient_op is None:
                    orient_op = xformable.AddOrientOp()
                try:
                    orient_op.Set(
                        Gf.Quatf(
                            float(orientation[0]),
                            Gf.Vec3f(
                                float(orientation[1]),
                                float(orientation[2]),
                                float(orientation[3]),
                            ),
                        )
                    )
                except Exception:  # noqa: BLE001 - 双精度 orient op 回退
                    orient_op.Set(
                        Gf.Quatd(
                            float(orientation[0]),
                            Gf.Vec3d(
                                float(orientation[1]),
                                float(orientation[2]),
                                float(orientation[3]),
                            ),
                        )
                    )
            for attr_name in ("physics:velocity", "physics:angularVelocity"):
                attr = prim.GetAttribute(attr_name)
                if attr and attr.IsValid():
                    try:
                        attr.Set(Gf.Vec3f(0.0, 0.0, 0.0))
                    except Exception:  # noqa: BLE001
                        pass
            return True
        except Exception as exc:  # noqa: BLE001
            LOGGER.warning("设置 Prim %s 位姿失败：%s", prim_path, exc)
            return False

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
