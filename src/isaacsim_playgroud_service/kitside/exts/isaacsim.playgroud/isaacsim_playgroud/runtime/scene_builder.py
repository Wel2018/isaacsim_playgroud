# -*- coding: utf-8 -*-
"""会话舞台装配：读取会话配置后创建地面/灯光、机器人、物体与相机 USD 引用。"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import numpy as np

from ..commands.parsing import vector_values as _vector
from .constants import (
    LOGGER,
    DEFAULT_HORIZONTAL_APERTURE,
    DEFAULT_NEAR_CLIP,
    DEFAULT_FAR_CLIP,
    GROUND_PATH,
    DOME_LIGHT_PATH,
    KEY_LIGHT_PATH,
    VIEWPORT_CAMERA_ID,
    MAIN_VIEW_CAMERA_OFFSET,
)
from .usd_utils import (
    _look_at_quaternion,
    _reference_with_pose,
)
from .host import RuntimeHost


class SceneBuilderMixin(RuntimeHost):
    """舞台装配 Mixin：``_build`` 主流程与 robots/objects/cameras 的 USD 装配、销毁及场景复位。"""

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
