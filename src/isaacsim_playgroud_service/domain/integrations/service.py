"""集成中心服务层：原子命令 / 节点类型 / 机器人资源的 CRUD 与 YAML 生成。"""

from __future__ import annotations

import re
import threading
from typing import Any

from pydantic import ValidationError

from ..commands.catalog import catalog_payload, get_catalog
from . import yaml_docs
from .db import (
    SETTING_NODE_GROUP,
    SETTING_ROBOT_DEFINITION,
    IntegrationDB,
    integration_db,
)
from .models import (
    NODE_TYPES_FILENAME,
    ROBOT_RESOURCES_FILENAME,
    AtomicCommandUpdate,
    GenerateRequest,
    GenerateResponse,
    GeneratedDocument,
    NodeTypeCreate,
    NodeTypeFields,
    NodeTypeGroup,
    NodeTypeUpdate,
    RobotDefinition,
    RobotResourceCreate,
    RobotResourceFields,
    RobotResourceSyncRequest,
    RobotResourceUpdate,
)

_DEFAULT_GROUP = {
    "name": "Isaac Sim 抓放",
    "description": "Isaac Sim 仿真抓放、掉落与夹爪控制节点（REST 控制 + WS 回执）",
    "is_pinned": True,
    "is_default": False,
}


class IntegrationError(Exception):
    """集成中心业务错误；code 作为 API 稳定错误标识。"""

    def __init__(self, code: str, message: str, status_code: int = 422) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.status_code = status_code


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

    def ensure(self) -> None:
        """建表并把 Python 命令目录 / 既有 YAML 模板幂等导入数据库。"""
        if self._seeded:
            return
        with self._seed_lock:
            if self._seeded:
                return
            self.db.init()
            yaml_docs.seed_all(self.db)
            self._seeded = True

    def sync_builtin_commands(self) -> dict[str, int]:
        """重新同步内置命令目录（补齐新增 kind，不覆盖已有编辑）。"""
        self.ensure()
        inserted = yaml_docs.seed_builtin_commands(self.db)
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

    def update_command(self, kind: str, payload: AtomicCommandUpdate) -> dict[str, Any]:
        self.ensure()
        self.get_command(kind)
        patch = payload.model_dump(exclude_unset=True)
        if not patch:
            raise IntegrationError("empty_update", "没有需要更新的字段", 400)
        if "default_timeout_s" in patch and patch["default_timeout_s"] is not None:
            if patch["default_timeout_s"] <= 0:
                raise IntegrationError("invalid_timeout", "default_timeout_s 必须大于 0")
        self.db.update_command_fields(kind, patch)
        return self.get_command(kind)

    def catalog_with_overrides(self) -> dict[str, Any]:
        """供 /commands/catalog 使用：YAML 权威目录为底，叠加网页可编辑字段。

        字段定义采用逐键合并而非整体替换：即使 DB 行是旧版种子（缺少 label/unit），
        YAML 中的中文 label、单位与范围等元数据也不会丢失。
        """
        self.ensure()
        payload = catalog_payload()
        rows = {item["kind"]: item for item in self.db.list_commands()}
        for item in payload["commands"]:
            row = rows.get(item["kind"])
            if row is None:
                continue
            item["display_name"] = row["display_name"]
            item["category"] = row["category"] or item["category"]
            item["description"] = row["description"]
            item["default_timeout_s"] = row["default_timeout_s"]
            item["required"] = row["required"]
            item["fields"] = _merge_field_docs(item["fields"], row["fields"])
            item["params"] = _merge_field_docs(item["params"], row["param_fields"])
            item["is_active"] = row["is_active"]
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
        return self.get_robot_resource(uuid)

    def delete_robot_resource(self, uuid: str) -> None:
        self.ensure()
        if not self.db.delete_robot_resource(uuid):
            raise IntegrationError("unknown_robot_resource", f"机器人资源不存在：{uuid}", 404)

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

    # ---- YAML 生成 ---------------------------------------------------------

    def build_node_types_yaml(self) -> tuple[str, int]:
        group = self.get_group()
        items = self.list_node_types()
        # 生成前再做一次完整校验，避免历史脏数据产出无法导入的文件。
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

    def generate(self, request: GenerateRequest) -> GenerateResponse:
        self.ensure()
        targets = request.targets or ["node_types", "robot_resources"]
        documents: list[GeneratedDocument] = []
        if "node_types" in targets:
            text, count = self.build_node_types_yaml()
            path_str: str | None = None
            backup_str: str | None = None
            if request.write:
                path, backup = yaml_docs.write_generated_file(NODE_TYPES_FILENAME, text)
                path_str = str(path)
                backup_str = str(backup) if backup else None
            documents.append(
                GeneratedDocument(
                    target="node_types",
                    filename=NODE_TYPES_FILENAME,
                    count=count,
                    yaml=text,
                    path=path_str,
                    backup_path=backup_str,
                )
            )
        if "robot_resources" in targets:
            text, count = self.build_robot_resources_yaml()
            path_str = None
            backup_str = None
            if request.write:
                path, backup = yaml_docs.write_generated_file(
                    ROBOT_RESOURCES_FILENAME, text
                )
                path_str = str(path)
                backup_str = str(backup) if backup else None
            documents.append(
                GeneratedDocument(
                    target="robot_resources",
                    filename=ROBOT_RESOURCES_FILENAME,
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
