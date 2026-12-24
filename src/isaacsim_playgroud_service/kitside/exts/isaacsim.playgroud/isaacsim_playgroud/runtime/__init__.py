# -*- coding: utf-8 -*-
"""舞台控制器宿主实现包：按职责域拆分自原单体 ``session_stage.py``。

组合关系：各域 Mixin 继承 :class:`~isaacsim_playgroud.runtime.host.RuntimeHost`
获得 ``self`` 类型契约；:class:`StageRuntimeMixin` 聚合全部域，再由
``SessionStageController(StageRuntimeMixin, AllCommandsMixin)`` 与命令层组合。
"""

from __future__ import annotations

from .scene_builder import SceneBuilderMixin
from .viewport import ViewportMixin
from .jobs import JobMixin
from .prim_ops import PrimOpsMixin
from .arm_kinematics import ArmKinematicsMixin
from .motion import MotionMixin
from .grasp import GraspMixin
from .perception import PerceptionMixin
from .telemetry import TelemetryMixin


class StageRuntimeMixin(
    SceneBuilderMixin,
    ViewportMixin,
    JobMixin,
    PrimOpsMixin,
    ArmKinematicsMixin,
    MotionMixin,
    GraspMixin,
    PerceptionMixin,
    TelemetryMixin,
):
    """聚合全部舞台内部职责 Mixin（装配/视口/作业/Prim/运动学/运动/抓取/感知/遥测）。"""


__all__ = ["StageRuntimeMixin", 'SceneBuilderMixin', 'ViewportMixin', 'JobMixin', 'PrimOpsMixin', 'ArmKinematicsMixin', 'MotionMixin', 'GraspMixin', 'PerceptionMixin', 'TelemetryMixin']
