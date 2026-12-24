# -*- coding: utf-8 -*-
"""USD Prim 通用操作：目标解析、存在性校验、世界矩阵/位姿读写。"""

from __future__ import annotations

import math
from typing import Any

import numpy as np

from ..commands.errors import CommandError
from .constants import (
    LOGGER,
)
from .usd_utils import (
    _gf_quat_to_array,
)
from .host import RuntimeHost


class PrimOpsMixin(RuntimeHost):
    """Prim 与位姿访问 Mixin：命令层与其它子系统共用的 USD 读写底层。"""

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
