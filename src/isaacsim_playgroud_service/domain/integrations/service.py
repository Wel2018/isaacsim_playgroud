"""集成中心服务层：原子命令 / 机器人资源 / 生成预览与 YAML 导出。

节点类型不再独立 CRUD，而是由原子命令目录 1:1 投影生成；历史 node_types 表与
旧端点保留只读兼容，但生成/预览一律走投影。
"""

from __future__ import annotations

import logging
import re
import threading
import time
from pathlib import Path
from typing import Any

from pydantic import ValidationError

from ...config import package_seeds_dir
from ..commands.catalog import (
    catalog_payload,
    get_catalog,
    reload_catalog,
)
from ..scenes import references as step_references
from ..scenes import resource_types as resource_types_store
from ..scenes.resource_types import load_resource_types, reload_resource_types
from . import yaml_docs
from .db import (
    SETTING_NODE_GROUP,
    SETTING_ROBOT_DEFINITION,
    IntegrationDB,
    integration_db,
)
from .models import (
    ATOMIC_COMMANDS_FILENAME,
    NODE_TYPES_FILENAME,
    RESOURCE_TYPES_FILENAME,
    ROBOT_RESOURCES_FILENAME,
    AtomicCommandCreate,
    AtomicCommandUpdate,
    GenerateRequest,
    GenerateResponse,
    GeneratedDocument,
    NodeTypeCreate,
    NodeTypeFields,
    NodeTypeGroup,
    NodeTypeUpdate,
    ResourceOpCreate,
    ResourceOpUpdate,
    RobotDefinition,
    RobotResourceCreate,
    RobotResourceFields,
    RobotResourceSyncRequest,
    RobotResourceUpdate,
)

logger = logging.getLogger(__name__)

_DEFAULT_GROUP = {
    "name": "Isaac Sim 原子命令节点",
    "description": "由原子命令目录 1:1 自动生成（ISAACSIM_<KIND>），统一 REST 执行入口",
    "is_pinned": True,
    "is_default": False,
}

#: 生成预览 target -> configs 相对路径。
TARGET_FILENAMES: dict[str, str] = {
    "node_types": NODE_TYPES_FILENAME,
    "robot_resources": ROBOT_RESOURCES_FILENAME,
    "atomic_commands": ATOMIC_COMMANDS_FILENAME,
    "resource_types": RESOURCE_TYPES_FILENAME,
}


class IntegrationError(Exception):
    """集成中心业务错误；code 作为 API 稳定错误标识。"""

    def __init__(
        self,
        code: str,
        message: str,
        status_code: int = 422,
        details: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.status_code = status_code
        #: 随错误响应下发的结构化附加上下文（如引用明细 references）。
        self.details = details or {}


def _merge_field_docs(
    yaml_fields: dict[str, Any] | None, db_fields: dict[str, Any] | None
) -> dict[str, Any]:
    """合并 YAML 权威字段文档与 DB 覆盖行。

    YAML 提供 label/中文说明/单位/范围等完整语义；DB 中同名字段定义逐键覆盖，
    但不会丢失 YAML 独有的 ``label`` / ``unit`` 等只读元数据。
    """
    merged: dict[str, Any] = {}
    for name, meta in (yaml_fields or {}).items():
        merged[str(name)] = dict(meta) if isinstance(meta, dict) else {"description": str(meta)}
    for name, meta in (db_fields or {}).items():
        key = str(name)
        if not isinstance(meta, dict):
            merged[key] = meta
            continue
        base = merged.get(key)
        merged[key] = {**base, **meta} if isinstance(base, dict) else dict(meta)
    return merged


class IntegrationService:
    def __init__(self, db: IntegrationDB | None = None) -> None:
        self.db = db or integration_db
        self._seed_lock = threading.Lock()
        self._seeded = False

    # ---- 初始化与种子 ------------------------------------------------------

    def ensure(self) -> dict[str, Any]:
        """建表、补列、迁移旧 kind 并把出厂种子幂等导入数据库。"""
        if self._seeded:
            return {}
        with self._seed_lock:
            if self._seeded:
                return {}
            self.db.init()
            stats = yaml_docs.seed_all(self.db)
            # 种子/迁移可能直接改表，丢弃导入期回退生成的内存目录。
            reload_catalog()
            reload_resource_types()
            self._seeded = True
            return stats

    def sync_builtin_commands(self) -> dict[str, Any]:
        """重新同步内置命令目录（显式修复动作：清空删除墓碑并补齐缺失 kind）。"""
        self.ensure()
        inserted = yaml_docs.seed_builtin_commands(self.db, include_tombstoned=True)
        reload_catalog()
        self._auto_export("atomic_commands", "node_types")
        return {"inserted": inserted, "total": len(self.db.list_commands())}

    # ---- 原子命令 ----------------------------------------------------------

    def _enrich_command(self, row: dict[str, Any]) -> dict[str, Any]:
        """给 DB 命令行附加来自 YAML 权威目录的只读中文元数据。"""
        catalog = get_catalog()
        spec = catalog.by_kind.get(row.get("kind", ""))
        view = dict(row)
        view["label"] = spec.label if spec else row.get("display_name", "")
        view["field_docs"] = _merge_field_docs(
            spec.fields if spec else {}, row.get("fields") or {}
        )
        view["param_docs"] = _merge_field_docs(
            spec.param_fields if spec else {}, row.get("param_fields") or {}
        )
        return view

    def list_commands(self) -> list[dict[str, Any]]:
        self.ensure()
        return [self._enrich_command(row) for row in self.db.list_commands()]

    def get_command(self, kind: str) -> dict[str, Any]:
        self.ensure()
        item = self.db.get_command(kind)
        if item is None:
            raise IntegrationError("unknown_command_kind", f"原子命令不存在：{kind}", 404)
        return self._enrich_command(item)

    def create_command(self, payload: AtomicCommandCreate) -> dict[str, Any]:
        """新增一条自定义底层原子命令（L2）；kind 冲突返回 409。"""
        self.ensure()
        kind = payload.kind
        if self.db.get_command(kind) is not None or kind in get_catalog().by_kind:
            raise IntegrationError(
                "command_exists", f"原子命令标识已存在：{kind}", 409
            )
        data = payload.model_dump()
        display_name = data.get("display_name") or kind
        item = {
            "kind": kind,
            "label": display_name,
            "display_name": display_name,
            "category": data.get("category") or "custom",
            "description": data.get("description") or "",
            "capabilities": [],
            "read_only": False,
            "animated": False,
            "control": False,
            "interrupt": False,
            "default_timeout_s": data.get("default_timeout_s") or 10.0,
            "required": data.get("required") or [],
            "fields": data.get("fields") or {},
            "param_fields": data.get("param_fields") or {},
            "is_active": bool(data.get("is_active", True)),
            "is_builtin": False,
            "sort_order": 10_000,
        }
        self.db.upsert_command(item)
        reload_catalog()
        result = self.get_command(kind)
        self._auto_export("atomic_commands", "node_types")
        return result

    # ---- 引用分析（L2 命令 / L1 操作 -> 已保存指令步骤） --------------------

    def _command_l1_ops(self, kind: str) -> list[dict[str, Any]]:
        return [
            {
                "resource_type": item["resource_type"],
                "op": item["op"],
                "label": item.get("label") or item["op"],
            }
            for item in self.list_resource_ops()
            if item.get("target_kind") == kind
        ]

    def command_references(self, kind: str) -> dict[str, Any]:
        """返回 L2 命令被 L1 业务原子命令与已保存指令步骤引用的完整明细。"""
        self.ensure()
        self.get_command(kind)
        l1_ops = self._command_l1_ops(kind)
        l1_keys = {(item["resource_type"], item["op"]) for item in l1_ops}
        steps = step_references.find_command_step_refs(kind, l1_keys)
        return {
            "kind": kind,
            "l1_ops": l1_ops,
            "l1_op_count": len(l1_ops),
            "steps": steps,
            "step_count": len(steps),
        }

    def op_references(self, type_id: str, op_id: str) -> dict[str, Any]:
        """返回 L1 业务原子命令被已保存指令步骤引用的明细。"""
        self.ensure()
        exists = any(
            item["resource_type"] == type_id and item["op"] == op_id
            for item in self.list_resource_ops()
        )
        if not exists:
            raise IntegrationError(
                "unknown_resource_op",
                f"资源类型 {type_id} 不存在操作：{op_id}",
                404,
            )
        steps = step_references.find_op_step_refs(type_id, op_id)
        return {
            "resource_type": type_id,
            "op": op_id,
            "steps": steps,
            "step_count": len(steps),
        }

    def update_command(self, kind: str, payload: AtomicCommandUpdate) -> dict[str, Any]:
        self.ensure()
        self.get_command(kind)
        patch = payload.model_dump(exclude_unset=True)
        backfill = bool(patch.pop("backfill_step_defaults", False))
        if not patch:
            raise IntegrationError("empty_update", "没有需要更新的字段", 400)
        if "default_timeout_s" in patch and patch["default_timeout_s"] is not None:
            if patch["default_timeout_s"] <= 0:
                raise IntegrationError("invalid_timeout", "default_timeout_s 必须大于 0")
        self.db.update_command_fields(kind, patch)
        reload_catalog()
        result = self.get_command(kind)
        if backfill:
            result["backfill"] = self._backfill_command_steps(kind, result)
        # 节点类型是命令的 1:1 投影，命令改动会同时影响两份导出。
        self._auto_export("atomic_commands", "node_types")
        return result

    def _backfill_command_steps(
        self, kind: str, command_view: dict[str, Any]
    ) -> dict[str, Any]:
        """用命令当前字段文档中的 default 回填引用步骤缺失的参数。"""
        defaults: dict[str, Any] = {}
        for docs_key in ("field_docs", "param_docs"):
            for name, doc in (command_view.get(docs_key) or {}).items():
                if isinstance(doc, dict) and doc.get("default") is not None:
                    defaults[str(name)] = doc["default"]
        l1_keys = {
            (item["resource_type"], item["op"])
            for item in self._command_l1_ops(kind)
        }
        return step_references.backfill_steps(
            defaults, kind=kind, l1_op_keys=l1_keys
        )

    def delete_command(
        self,
        kind: str,
        *,
        cascade_steps: bool = False,
        cascade_ops: bool = False,
    ) -> dict[str, Any]:
        """删除一条 L2 原子命令。

        引用保护与级联策略：

        - 仍被 L1 业务原子命令引用且未传 ``cascade_ops`` → 409 + 引用明细；
        - 仍被已保存指令步骤引用且未传 ``cascade_steps`` → 409 + 引用明细；
        - 显式级联时先删步骤、再删 L1 操作（含资源赋能摘除），最后删命令并写墓碑。
        """
        self.ensure()
        self.get_command(kind)
        l1_ops = self._command_l1_ops(kind)
        l1_keys = {(item["resource_type"], item["op"]) for item in l1_ops}
        step_refs = step_references.find_command_step_refs(kind, l1_keys)

        references_payload = {
            "l1_ops": l1_ops,
            "l1_op_count": len(l1_ops),
            "steps": step_refs,
            "step_count": len(step_refs),
        }
        if l1_ops and not cascade_ops:
            raise IntegrationError(
                "command_in_use",
                f"原子命令 {kind} 仍被 {len(l1_ops)} 个业务原子命令引用，"
                "请选择级联删除业务原子命令，或先手动解除引用",
                409,
                details={"references": references_payload},
            )
        if step_refs and not cascade_steps:
            raise IntegrationError(
                "command_steps_in_use",
                f"原子命令 {kind} 仍被 {len(step_refs)} 个已保存指令步骤引用，"
                "请选择级联删除对应步骤，或先在操作指令页处理",
                409,
                details={"references": references_payload},
            )

        deleted_steps = (
            step_references.delete_steps(step_refs)
            if cascade_steps and step_refs
            else 0
        )
        deleted_ops: list[str] = []
        cleaned_scenes: set[str] = set()
        # 步骤已按 kind 维度统一删除；这里级联删 L1 操作时再做一次幂等清理。
        for item in l1_ops:
            result = self._delete_resource_op(
                item["resource_type"], item["op"], cascade_steps=True
            )
            deleted_ops.append(f"{item['resource_type']}.{item['op']}")
            cleaned_scenes.update(result.get("cleaned_scenes", []))

        # 记录删除墓碑，防止重启/ensure 的内置种子把该 kind 自动补回；
        # 用户显式点击「同步内置命令」可恢复。
        tombstones = yaml_docs.get_command_tombstones(self.db)
        tombstones.add(kind)
        self.db.set_setting(yaml_docs.COMMAND_TOMBSTONE_SETTING_KEY, sorted(tombstones))
        self.db.delete_command(kind)
        reload_catalog()
        self._auto_export("atomic_commands", "node_types")
        return {
            "deleted": kind,
            "deleted_steps": deleted_steps,
            "deleted_ops": deleted_ops,
            "cleaned_scenes": sorted(cleaned_scenes),
        }

    def catalog_with_overrides(self) -> dict[str, Any]:
        """供 /commands/catalog 使用：目录本身已由数据库权威编译。

        保留方法名以兼容既有路由；DB 行中的展示覆盖（display_name/is_active）
        叠加到 payload 上。
        """
        self.ensure()
        payload = catalog_payload()
        rows = {item["kind"]: item for item in self.db.list_commands()}
        for item in payload["commands"]:
            row = rows.get(item["kind"])
            if row is None:
                continue
            item["display_name"] = row.get("display_name") or item.get("label")
            item["is_active"] = row.get("is_active", True)
        return payload

    def command_node_template(self, kind: str) -> dict[str, Any]:
        """基于原子命令生成一个节点类型创建草稿（不落库，供网页表单预填）。"""
        command = self.get_command(kind)
        normalized = re.sub(r"[^A-Za-z0-9]+", "_", kind).strip("_").upper()
        name = f"ISAACSIM_{normalized}"
        category = {
            "query": "perception",
            "sensor": "perception",
            "world": "control",
        }.get(command["category"], "manipulation")
        default_inputs: dict[str, Any] = {
            "session_id": "scene.franka_cell",
            "kind": kind,
        }
        if "target" in command.get("required", []) or "target" in command.get("fields", {}):
            default_inputs["target"] = "arm_l"
        for field_name, meta in (command.get("param_fields") or {}).items():
            if isinstance(meta, dict) and "default" in meta:
                default_inputs[field_name] = meta["default"]
        return {
            "name": name,
            "display_name": command.get("display_name") or kind,
            "category": category,
            "description": command.get("description", ""),
            "request_type": "restful",
            "default_inputs": default_inputs,
            "default_outputs": {
                "success": False,
                "status": "queued",
                "message": "",
                "job_id": "",
                "result": {},
            },
            "default_config": {"timeout": command.get("default_timeout_s", 10.0)},
            "resource_kind": None,
            "resource_binding": "fixed",
            "endpoint_capability": None,
            "rest_method": "POST",
            "rest_url": "/api/v1/orchestrator/execute",
            "rest_headers": {},
            "source_kind": kind,
        }

    # ---- 节点类型 ----------------------------------------------------------

    def list_node_types(self) -> list[dict[str, Any]]:
        self.ensure()
        return self.db.list_node_types()

    def get_node_type(self, uuid: str) -> dict[str, Any]:
        self.ensure()
        item = self.db.get_node_type(uuid)
        if item is None:
            raise IntegrationError("unknown_node_type", f"节点类型不存在：{uuid}", 404)
        return item

    def create_node_type(self, payload: NodeTypeCreate) -> dict[str, Any]:
        self.ensure()
        try:
            fields = payload.to_fields()
        except ValidationError as exc:
            raise IntegrationError("invalid_node_type", self._first_error(exc)) from exc
        if self.db.get_node_type(fields.uuid) is not None:
            raise IntegrationError(
                "duplicate_uuid", f"节点类型 UUID 已存在：{fields.uuid}", 409
            )
        item = fields.model_dump()
        existing = self.db.list_node_types()
        item["sort_order"] = len(existing)
        self.db.insert_node_type(item)
        return self.db.get_node_type(fields.uuid)  # type: ignore[return-value]

    def update_node_type(self, uuid: str, payload: NodeTypeUpdate) -> dict[str, Any]:
        self.ensure()
        current = self.get_node_type(uuid)
        patch = payload.model_dump(exclude_unset=True)
        if not patch:
            return current
        merged = {**current, **patch, "uuid": uuid}
        try:
            fields = NodeTypeFields.model_validate(merged)
        except ValidationError as exc:
            raise IntegrationError("invalid_node_type", self._first_error(exc)) from exc
        self.db.update_node_type(uuid, fields.model_dump())
        return self.get_node_type(uuid)

    def delete_node_type(self, uuid: str) -> None:
        self.ensure()
        if not self.db.delete_node_type(uuid):
            raise IntegrationError("unknown_node_type", f"节点类型不存在：{uuid}", 404)

    def get_group(self) -> dict[str, Any]:
        self.ensure()
        stored = self.db.get_setting(SETTING_NODE_GROUP)
        return {**_DEFAULT_GROUP, **(stored if isinstance(stored, dict) else {})}

    def update_group(self, group: NodeTypeGroup) -> dict[str, Any]:
        self.ensure()
        value = group.model_dump()
        self.db.set_setting(SETTING_NODE_GROUP, value)
        return value

    # ---- 机器人资源 --------------------------------------------------------

    def list_robot_resources(self) -> list[dict[str, Any]]:
        self.ensure()
        return self.db.list_robot_resources()

    def get_robot_resource(self, uuid: str) -> dict[str, Any]:
        self.ensure()
        item = self.db.get_robot_resource(uuid)
        if item is None:
            raise IntegrationError("unknown_robot_resource", f"机器人资源不存在：{uuid}", 404)
        return item

    def create_robot_resource(self, payload: RobotResourceCreate) -> dict[str, Any]:
        self.ensure()
        try:
            fields = payload.to_fields()
        except ValidationError as exc:
            raise IntegrationError("invalid_robot_resource", self._first_error(exc)) from exc
        if self.db.get_robot_resource(fields.uuid) is not None:
            raise IntegrationError(
                "duplicate_uuid", f"机器人资源 UUID 已存在：{fields.uuid}", 409
            )
        item = fields.model_dump()
        item["sort_order"] = len(self.db.list_robot_resources())
        self.db.insert_robot_resource(item)
        self._auto_export("robot_resources")
        return self.db.get_robot_resource(fields.uuid)  # type: ignore[return-value]

    def update_robot_resource(
        self, uuid: str, payload: RobotResourceUpdate
    ) -> dict[str, Any]:
        self.ensure()
        current = self.get_robot_resource(uuid)
        patch = payload.model_dump(exclude_unset=True)
        if not patch:
            return current
        merged = {**current, **patch, "uuid": uuid}
        try:
            fields = RobotResourceFields.model_validate(merged)
        except ValidationError as exc:
            raise IntegrationError("invalid_robot_resource", self._first_error(exc)) from exc
        self.db.update_robot_resource(uuid, fields.model_dump())
        self._auto_export("robot_resources")
        return self.get_robot_resource(uuid)

    def delete_robot_resource(self, uuid: str) -> None:
        self.ensure()
        if not self.db.delete_robot_resource(uuid):
            raise IntegrationError("unknown_robot_resource", f"机器人资源不存在：{uuid}", 404)
        self._auto_export("robot_resources")

    # ---- 场景 -> 机器人资源联动 --------------------------------------------

    #: 由场景同步新建机械臂资源时的默认 REST 端点（与随仓库模板一致）。
    SYNC_DEFAULT_ENDPOINTS: dict[str, str] = {
        "command": "/api/v1/runtime/command",
        "gripper": "/api/v1/runtime/command",
    }

    def list_scene_options(self) -> list[dict[str, Any]]:
        """联动弹窗的场景下拉数据（id/名称/是否已配置/资源数）。"""
        self.ensure()
        from ..scenes.service import list_scenes

        return [
            {
                "id": summary.id,
                "name": summary.name or summary.id,
                "configured": summary.configured,
                "resources_count": summary.resources_count,
                "session_id": summary.session_id,
            }
            for summary in list_scenes()
        ]

    def _load_scene_arms(self, scene_id: str | None) -> tuple[Any, list[dict[str, str]]]:
        """选择目标场景并取出其中 type=robot_arm 的资源；无机械臂时拒绝对账。"""
        from ..scenes.service import SceneError, list_scenes, load_scene_config

        summaries = list_scenes()
        if not summaries:
            raise IntegrationError(
                "no_scene", "未发现任何场景（scenes/*.usd / *.usda）", 404
            )
        if scene_id:
            target = next((item for item in summaries if item.id == scene_id), None)
            if target is None:
                raise IntegrationError("unknown_scene", f"场景不存在：{scene_id}", 404)
        else:
            configured = [item for item in summaries if item.configured]
            target = sorted(
                configured or summaries, key=lambda item: item.updated_at, reverse=True
            )[0]
        try:
            config = load_scene_config(target.id)
        except SceneError as exc:
            raise IntegrationError("scene_load_failed", str(exc), 422) from exc

        arms = [
            {
                "code": resource.id,
                "display_name": resource.label or resource.id,
                "prim_path": resource.prim_path,
            }
            for resource in config.resources
            if resource.type == "robot_arm"
        ]
        if not arms:
            raise IntegrationError(
                "scene_has_no_robot_arm",
                f"场景 {target.id} 未配置 robot_arm 类型资源；为避免误停用/删除现有资源，已取消联动。"
                "请先在「场景」页把机械臂 Prim 标记为 robot_arm 并保存。",
                422,
            )
        return target, arms

    @staticmethod
    def _arm_model_names(models: dict[str, Any]) -> set[str]:
        return {
            name
            for name, model in models.items()
            if isinstance(model, dict) and model.get("kind") == "robot_arm"
        }

    def _is_arm_row(self, row: dict[str, Any], arm_models: set[str], models: dict[str, Any]) -> bool:
        model_name = str(row.get("model") or "")
        if arm_models:
            return model_name in arm_models
        # 型号定义缺失或没有任何 robot_arm 型号时，无法区分资源种类，按机械臂候选处理。
        return not models or model_name in models

    def preview_robot_resource_sync(self, scene_id: str | None = None) -> dict[str, Any]:
        """计算场景机械臂资源与集成中心资源的三方差异（不写库）。"""
        self.ensure()
        target, arms = self._load_scene_arms(scene_id)
        rows = self.db.list_robot_resources()
        by_code = {str(row.get("code")): row for row in rows}
        models = self.get_definition().get("models") or {}
        arm_models = self._arm_model_names(models)
        default_model = next(iter(sorted(arm_models)), next(iter(models), "franka-sim"))

        items: list[dict[str, Any]] = []
        for arm in arms:
            row = by_code.get(arm["code"])
            if row is None:
                items.append(
                    {
                        "status": "create",
                        "code": arm["code"],
                        "display_name": arm["display_name"],
                        "prim_path": arm["prim_path"],
                        "uuid": None,
                        "is_enabled": None,
                    }
                )
            else:
                items.append(
                    {
                        "status": "matched",
                        "code": arm["code"],
                        "display_name": arm["display_name"],
                        "prim_path": arm["prim_path"],
                        "uuid": row["uuid"],
                        "is_enabled": bool(row.get("is_enabled", True)),
                        "current_display_name": row.get("display_name", ""),
                    }
                )

        scene_codes = {arm["code"] for arm in arms}
        for row in rows:
            code = str(row.get("code") or "")
            if code in scene_codes or not self._is_arm_row(row, arm_models, models):
                continue
            items.append(
                {
                    "status": "extra",
                    "code": code,
                    "display_name": row.get("display_name", code),
                    "prim_path": "",
                    "uuid": row["uuid"],
                    "is_enabled": bool(row.get("is_enabled", True)),
                    "model": row.get("model", ""),
                }
            )

        return {
            "scene_id": target.id,
            "scene_name": target.name or target.id,
            "default_model": default_model,
            "items": items,
            "create_count": sum(item["status"] == "create" for item in items),
            "matched_count": sum(item["status"] == "matched" for item in items),
            "extra_count": sum(item["status"] == "extra" for item in items),
        }

    def sync_robot_resources_from_scene(
        self, payload: RobotResourceSyncRequest
    ) -> dict[str, Any]:
        """按场景对账结果应用创建/改名/停用/删除；返回应用后的最新差异预览。"""
        self.ensure()
        preview = self.preview_robot_resource_sync(payload.scene_id)
        scene_id = preview["scene_id"]
        model_name = (payload.model or "").strip() or preview["default_model"]
        created = updated = disabled = deleted = 0

        for item in preview["items"]:
            status = item["status"]
            if status == "create":
                self.create_robot_resource(
                    RobotResourceCreate(
                        code=item["code"],
                        display_name=item["display_name"],
                        model=model_name,
                        description=f"由场景 {scene_id} 联动创建（Prim：{item['prim_path']}）",
                        is_enabled=True,
                        endpoints=dict(self.SYNC_DEFAULT_ENDPOINTS),
                    )
                )
                created += 1
            elif status == "matched" and payload.update_matched:
                # 只对齐显示名；描述/端点/启停等用户编辑保持不动。
                self.update_robot_resource(
                    item["uuid"],
                    RobotResourceUpdate(display_name=item["display_name"]),
                )
                updated += 1
            elif status == "extra":
                if payload.on_extra == "disable" and item["is_enabled"]:
                    self.update_robot_resource(
                        item["uuid"], RobotResourceUpdate(is_enabled=False)
                    )
                    disabled += 1
                elif payload.on_extra == "delete":
                    self.delete_robot_resource(item["uuid"])
                    deleted += 1

        result = self.preview_robot_resource_sync(scene_id)
        result["applied"] = {
            "created": created,
            "updated": updated,
            "disabled": disabled,
            "deleted": deleted,
            "on_extra": payload.on_extra,
        }
        return result

    def get_definition(self) -> dict[str, Any]:
        self.ensure()
        stored = self.db.get_setting(SETTING_ROBOT_DEFINITION)
        if isinstance(stored, dict):
            return {
                "name": "",
                "description": "",
                "definition_uuid": None,
                "servers": {},
                "models": {},
                **stored,
            }
        return {
            "name": "Isaac Sim 仿真设备",
            "description": "Isaac Sim 仿真机械臂与夹爪的型号、端点、能力及实例",
            "definition_uuid": None,
            "servers": {},
            "models": {},
        }

    def update_definition(self, payload: RobotDefinition) -> dict[str, Any]:
        self.ensure()
        value = payload.model_dump()
        self._validate_definition(value)
        self.db.set_setting(SETTING_ROBOT_DEFINITION, value)
        self._auto_export("robot_resources")
        return value

    @staticmethod
    def _validate_definition(definition: dict[str, Any]) -> None:
        """跨引用校验：能力引用的逻辑端点必须在 model.endpoints 中声明。"""
        models = definition.get("models") or {}
        if not isinstance(models, dict):
            raise IntegrationError("invalid_robot_definition", "models 必须是对象")
        for model_name, model in models.items():
            if not isinstance(model, dict):
                raise IntegrationError(
                    "invalid_robot_definition", f"型号 {model_name} 必须是对象"
                )
            endpoints = model.get("endpoints") or {}
            capabilities = model.get("capabilities") or {}
            if not isinstance(endpoints, dict) or not isinstance(capabilities, dict):
                raise IntegrationError(
                    "invalid_robot_definition",
                    f"型号 {model_name} 的 endpoints/capabilities 必须是对象",
                )
            for ep_name, ep in endpoints.items():
                if not isinstance(ep, dict):
                    raise IntegrationError(
                        "invalid_robot_definition", f"端点 {ep_name} 定义必须是对象"
                    )
                if ep.get("protocol") == "rest" and not str(ep.get("server", "")).strip():
                    raise IntegrationError(
                        "invalid_robot_definition",
                        f"型号 {model_name} 的 REST 端点 {ep_name} 必须引用 server",
                    )
            for cap_name, cap in capabilities.items():
                if not isinstance(cap, dict):
                    raise IntegrationError(
                        "invalid_robot_definition", f"能力 {cap_name} 定义必须是对象"
                    )
                ep_name = str(cap.get("endpoint") or "")
                if ep_name not in endpoints:
                    raise IntegrationError(
                        "invalid_robot_definition",
                        f"型号 {model_name} 的能力 {cap_name} 引用了未声明端点：{ep_name!r}",
                    )

    # ---- 生成预览 / YAML 导出 ----------------------------------------------

    def projected_node_types(self) -> list[dict[str, Any]]:
        """原子命令 1:1 投影出的节点类型条目（含内部溯源字段）。"""
        commands = self.list_commands()
        return yaml_docs.project_node_types(commands)

    def build_node_types_yaml(self) -> tuple[str, int]:
        group = self.get_group()
        items = self.projected_node_types()
        # 生成前再做一次完整校验，避免投影缺陷产出无法导入的文件。
        for item in items:
            NodeTypeFields.model_validate(item)
        return yaml_docs.render_node_types(group, items), len(items)

    def build_robot_resources_yaml(self) -> tuple[str, int]:
        definition = self.get_definition()
        self._validate_definition(definition)
        items = self.list_robot_resources()
        for item in items:
            RobotResourceFields.model_validate(item)
        return yaml_docs.render_robot_resources(definition, items), len(items)

    def build_atomic_commands_yaml(self) -> tuple[str, int]:
        self.ensure()
        return yaml_docs.render_atomic_commands()

    def build_resource_types_yaml(self) -> tuple[str, int]:
        self.ensure()
        return yaml_docs.render_resource_types()

    def _build_target(self, target: str) -> tuple[str, int, list[dict[str, Any]]]:
        """返回 (yaml 文本, 条数, 表格行)。"""
        if target == "node_types":
            text, count = self.build_node_types_yaml()
            return text, count, self.projected_node_types()
        if target == "robot_resources":
            text, count = self.build_robot_resources_yaml()
            return text, count, self.list_robot_resources()
        if target == "atomic_commands":
            text, count = self.build_atomic_commands_yaml()
            return text, count, self.list_commands()
        if target == "resource_types":
            text, count = self.build_resource_types_yaml()
            from ..scenes.resource_types import load_resource_types

            rows: list[dict[str, Any]] = []
            for rt in load_resource_types().types:
                for op in rt.ops:
                    data = op.model_dump(mode="json", exclude_none=True)
                    rows.append(
                        {
                            "resource_type": rt.id,
                            "resource_type_label": rt.label,
                            "op": op.id,
                            "label": op.label or op.id,
                            "description": op.description or "",
                            "target_kind": (op.command or {}).get("kind", ""),
                            "params_count": len(data.get("params") or []),
                        }
                    )
            return text, count, rows
        raise IntegrationError("unknown_target", f"未知生成目标：{target}", 400)

    def preview_document(self, target: str) -> dict[str, Any]:
        """生成预览弹窗数据：表格行 + YAML 双视图。"""
        self.ensure()
        if target not in TARGET_FILENAMES:
            raise IntegrationError("unknown_target", f"未知生成目标：{target}", 400)
        yaml_text, yaml_count, items = self._build_target(target)
        result: dict[str, Any] = {
            "target": target,
            "filename": TARGET_FILENAMES[target],
            # 表格行数（resource_types 展平为 op 行；其余与 YAML 条目数一致）。
            "count": len(items),
            "yaml_count": yaml_count,
            "items": items,
            "yaml": yaml_text,
        }
        if target == "robot_resources":
            result["definition"] = self.get_definition()
        if target == "node_types":
            result["group"] = self.get_group()
        return result

    def list_resource_ops(self) -> list[dict[str, Any]]:
        """L1 业务原子命令（资源类型 op）展平，供原子命令页两层统一展示。"""
        self.ensure()
        from ..scenes.resource_types import load_resource_types

        ops: list[dict[str, Any]] = []
        for rt in load_resource_types().types:
            for op in rt.ops:
                data = op.model_dump(mode="json", exclude_none=True)
                command = data.get("command") or {}
                ops.append(
                    {
                        "layer": "L1",
                        "resource_type": rt.id,
                        "resource_type_label": rt.label,
                        "op": op.id,
                        "label": op.label or op.id,
                        "description": op.description or "",
                        "params": data.get("params") or [],
                        "command": command,
                        "target_kind": command.get("kind", ""),
                    }
                )
        return ops

    def create_resource_op(
        self, type_id: str, payload: ResourceOpCreate
    ) -> dict[str, Any]:
        """在指定资源类型下新增 L1 业务原子命令；类型缺失 404、op id 冲突 409。"""
        self.ensure()
        exists_type = any(rt.id == type_id for rt in load_resource_types().types)
        if not exists_type:
            raise IntegrationError(
                "unknown_resource_type", f"资源类型不存在：{type_id}", 404
            )
        data = payload.model_dump()
        try:
            op = resource_types_store.create_resource_op(type_id, data)
        except KeyError as exc:
            raise IntegrationError("unknown_resource_type", str(exc), 404) from exc
        except ValueError as exc:
            raise IntegrationError("resource_op_exists", str(exc), 409) from exc
        result: dict[str, Any] = {"resource_type": type_id, **op}
        self._auto_export("resource_types")
        return result

    def update_resource_op(
        self, type_id: str, op_id: str, payload: ResourceOpUpdate
    ) -> dict[str, Any]:
        """编辑 L1 业务原子命令（中文名/说明/参数声明/command 模板）并导出 resource_types。"""
        self.ensure()
        patch = payload.model_dump(exclude_unset=True)
        backfill = bool(patch.pop("backfill_step_defaults", False))
        if not patch:
            raise IntegrationError("empty_update", "没有需要更新的字段", 400)
        try:
            op = resource_types_store.update_resource_op(type_id, op_id, patch)
        except KeyError as exc:
            raise IntegrationError("unknown_resource_op", str(exc), 404) from exc
        result: dict[str, Any] = {"resource_type": type_id, **op}
        if backfill:
            defaults = {
                str(param["id"]): param["default"]
                for param in op.get("params", [])
                if isinstance(param, dict) and param.get("default") is not None
            }
            result["backfill"] = step_references.backfill_steps(
                defaults, type_id=type_id, op_id=op_id
            )
        self._auto_export("resource_types")
        return result

    def delete_resource_op(
        self,
        type_id: str,
        op_id: str,
        *,
        cascade_steps: bool = False,
    ) -> dict[str, Any]:
        """删除 L1 业务原子命令（HTTP 入口，支持步骤级联策略）。"""
        return self._delete_resource_op(type_id, op_id, cascade_steps=cascade_steps)

    def _delete_resource_op(
        self,
        type_id: str,
        op_id: str,
        *,
        cascade_steps: bool,
    ) -> dict[str, Any]:
        """删除 L1 业务原子命令，同时从所有场景资源的赋能列表中摘除，避免保存校验失败。

        仍被已保存指令步骤引用且未显式 ``cascade_steps`` 时返回 409 + 引用明细。
        """
        self.ensure()
        exists = any(
            item["resource_type"] == type_id and item["op"] == op_id
            for item in self.list_resource_ops()
        )
        if not exists:
            raise IntegrationError(
                "unknown_resource_op",
                f"资源类型 {type_id} 不存在操作：{op_id}",
                404,
            )
        step_refs = step_references.find_op_step_refs(type_id, op_id)
        if step_refs and not cascade_steps:
            raise IntegrationError(
                "op_steps_in_use",
                f"业务原子命令 {type_id}.{op_id} 仍被 {len(step_refs)} 个已保存指令步骤引用，"
                "请选择级联删除对应步骤，或先在操作指令页改选其他操作",
                409,
                details={"references": {"steps": step_refs, "step_count": len(step_refs)}},
            )
        deleted_steps = (
            step_references.delete_steps(step_refs)
            if cascade_steps and step_refs
            else 0
        )
        try:
            removed = resource_types_store.delete_resource_op(type_id, op_id)
        except KeyError as exc:
            raise IntegrationError("unknown_resource_type", str(exc), 404) from exc
        if not removed:
            raise IntegrationError(
                "unknown_resource_op",
                f"资源类型 {type_id} 不存在操作：{op_id}",
                404,
            )
        cleaned_scenes = self._detach_op_from_scene_resources(type_id, op_id)
        self._auto_export("resource_types")
        return {
            "deleted": f"{type_id}.{op_id}",
            "cleaned_scenes": cleaned_scenes,
            "deleted_steps": deleted_steps,
        }

    @staticmethod
    def _detach_op_from_scene_resources(type_id: str, op_id: str) -> list[str]:
        """从所有场景配置的同类型资源 ``ops`` 赋能列表移除已删除操作。"""
        from ..scenes.db import scene_db

        cleaned: list[str] = []
        for scene_id in scene_db.list_ids():
            config = scene_db.load(scene_id)
            if config is None:
                continue
            changed = False
            for resource in config.resources:
                if resource.type == type_id and op_id in resource.ops:
                    resource.ops = [item for item in resource.ops if item != op_id]
                    changed = True
            if changed:
                scene_db.save(scene_id, config, updated_at=time.time())
                cleaned.append(scene_id)
        return cleaned

    def _auto_export(self, *targets: str) -> None:
        """写操作后尽力自动重写 configs 对应 YAML；失败只记日志，不阻断写。"""
        try:
            self.generate(GenerateRequest(targets=list(targets), write=True))
        except Exception:  # noqa: BLE001 - 导出是副作用，不能影响主写操作
            logger.warning("自动导出 configs 失败：%s", ", ".join(targets), exc_info=True)

    def export_all_to_configs(self) -> list[dict[str, Any]]:
        """启动时/手动：把四类 DB 文档全量写入 configs，并镜像场景种子。"""
        self.ensure()
        documents = self.generate(
            GenerateRequest(targets=list(TARGET_FILENAMES), write=True)
        ).documents
        written = [
            {"target": doc.target, "filename": doc.filename, "path": doc.path, "count": doc.count}
            for doc in documents
        ]
        # 场景种子（franka_cell.yaml 等）是包内只读种子，镜像一份到 configs 生成物目录，
        # 保证 configs 下的目录自洽完整；运行时仍以包内种子 + scene DB 为准。
        seeds_dir = package_seeds_dir() / "scenes" / "seeds"
        if seeds_dir.is_dir():
            for seed_file in sorted(seeds_dir.glob("*.yaml")):
                target_rel = Path("scenes") / "seeds" / seed_file.name
                content = seed_file.read_text(encoding="utf-8")
                path, _backup = yaml_docs.write_generated_file(str(target_rel), content)
                written.append(
                    {
                        "target": "scene_seed",
                        "filename": str(target_rel).replace("\\", "/"),
                        "path": str(path),
                        "count": 1,
                    }
                )
        return written

    def generate(self, request: GenerateRequest) -> GenerateResponse:
        self.ensure()
        targets = request.targets or list(TARGET_FILENAMES)
        unknown = [target for target in targets if target not in TARGET_FILENAMES]
        if unknown:
            raise IntegrationError(
                "unknown_target", f"未知生成目标：{', '.join(unknown)}", 400
            )
        documents: list[GeneratedDocument] = []
        for target in targets:
            text, count, _items = self._build_target(target)
            filename = TARGET_FILENAMES[target]
            path_str: str | None = None
            backup_str: str | None = None
            if request.write:
                path, backup = yaml_docs.write_generated_file(filename, text)
                path_str = str(path)
                backup_str = str(backup) if backup else None
            documents.append(
                GeneratedDocument(
                    target=target,
                    filename=filename,
                    count=count,
                    yaml=text,
                    path=path_str,
                    backup_path=backup_str,
                )
            )
        return GenerateResponse(documents=documents)

    @staticmethod
    def _first_error(exc: ValidationError) -> str:
        errors = exc.errors()
        if not errors:
            return "参数校验失败"
        first = errors[0]
        location = ".".join(str(part) for part in first.get("loc", []) if part != "model")
        prefix = f"{location}: " if location else ""
        return f"{prefix}{first.get('msg', '参数校验失败')}"


#: 进程内单例。
integration_service = IntegrationService()
