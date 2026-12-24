# -*- coding: utf-8 -*-
"""舞台侧无状态纯函数：四元数/齐次矩阵运算、USD 局部位姿读取与带位姿引用装配。

从原 ``session_stage.py`` 模块级函数原样迁移；不持有 ``self`` 状态，可被任意
runtime Mixin 或其它模块直接导入复用。
"""

from __future__ import annotations

import math
from typing import Any

import numpy as np

from ..commands.parsing import vector_values as _vector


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
