# -*- coding: utf-8 -*-
"""会话舞台的模块级常量、路径与日志器。

从原 ``session_stage.py`` 顶部原样迁移；跨子系统共享的调参/路径/超时常量统一放这里，
避免各 Mixin 模块各自定义产生漂移。
"""

from __future__ import annotations

import logging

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
