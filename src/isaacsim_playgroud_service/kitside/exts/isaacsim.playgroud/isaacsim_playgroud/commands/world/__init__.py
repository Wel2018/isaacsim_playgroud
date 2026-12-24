# -*- coding: utf-8 -*-
"""仿真世界 / 时间 / 场景加载域命令聚合：组装以下 5 个处理器 Mixin。

- ``world.pause`` / ``world.resume``：暂停 / 恢复 timeline 与脚本推进；
- ``world.step``：暂停状态下手动推进若干物理帧；
- ``world.reset``：timeline stop → 脚本态/初始位姿复位 → play 的整世界复位；
- ``world.load_scene``：热替换场景 USD 子层并复位。

各命令的参数、返回与异常见对应模块的 docstring。
"""

from __future__ import annotations

from .pause import PauseMixin
from .resume import ResumeMixin
from .step import StepMixin
from .reset import ResetMixin
from .load_scene import LoadSceneMixin


class WorldCommandsMixin(PauseMixin, ResumeMixin, StepMixin, ResetMixin, LoadSceneMixin):
    """仿真世界域的命令组合 Mixin，供包级 ``AllCommandsMixin`` 多继承组装。"""
