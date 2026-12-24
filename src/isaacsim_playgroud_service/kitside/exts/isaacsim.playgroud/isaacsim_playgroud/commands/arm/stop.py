# -*- coding: utf-8 -*-
"""arm.stop：立即停止机械臂与夹爪的全部进行中运动。

清空所有补间/动画状态（``_clear_motions``），并同步返回停止瞬间的状态快照：
``joints`` 为当前关节角列表（运动学未绑定时为空数组），``gripper`` 为当前开合度。
属于即时命令，始终返回结果字典。
"""

from __future__ import annotations


from typing import Any

from ..context import CommandContext
from ..host import StageHost


class StopMixin(StageHost):
    """停止机械臂/夹爪运动 Mixin，提供 ``arm.stop`` 处理器。"""

    def _cmd_arm_stop(self, ctx: CommandContext) -> dict[str, Any] | None:
        """清空全部运动补间，并返回停止时刻的关节角与夹爪开合度快照。"""
        self._clear_motions()
        return {
            "stopped_at": {
                "joints": [float(v) for v in self._arm_q.tolist()]
                if self._arm_q is not None
                else [],
                "gripper": float(self._gripper_value),
            }
        }
