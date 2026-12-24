# -*- coding: utf-8 -*-
"""object.reset_pose：把物体（及夹持/动画状态）恢复到会话初始位姿。

初始位姿优先取运行期缓存 ``self._initial_poses``；缓存缺失时从会话配置
``objects[].initial_pose`` 解析（位置缺省 z=0.025，姿态缺省单位四元数）；两者都
没有时抛 ``initial_pose_not_found``。复位会同步清除该物体的夹持登记、相关
``_motions`` 补间与 ``_falls`` 落体，再立即写回初始位姿（写失败抛
``pose_set_failed``）。返回 ``{"target", "pose": {"position", "orientation"}}``。
"""

from __future__ import annotations

from ..errors import CommandError
from ..parsing import vector_values as _vector
from typing import Any

from ..context import CommandContext
from ..host import StageHost


class ResetPoseMixin(StageHost):
    """物体位姿复位 Mixin，提供 ``object.reset_pose`` 处理器。"""

    def _cmd_object_reset_pose(self, ctx: CommandContext) -> dict[str, Any] | None:
        """查找初始位姿、清除关联运动状态并立即写回。

        缺少初始位姿抛 ``initial_pose_not_found``，写 prim 位姿失败抛
        ``pose_set_failed``；成功时返回含 position/orientation 的结果字典。
        """
        target = ctx.target
        prim_path = ctx.prim_path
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
