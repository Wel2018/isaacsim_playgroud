"""出厂种子导入、旧 kind 迁移，以及数据库 -> YAML 生成。

运行时唯一事实源是 SQLite；``configs/`` 下全部 YAML 都是本模块写出的生成物。
生成结果必须能直接通过 ros2-arm-task-manager 管理面板的 Zod 导入校验：

- ``node-types.isaacsim.yaml``：由原子命令目录 **1:1 投影**生成
  （``arm.move_by`` -> ``ISAACSIM_ARM_MOVE_BY``，参数对齐）；
- ``robot-resources.isaacsim.yaml``：严格顶层 ``name/description/
  definition_uuid/servers/models/resources``；
- ``commands/atomic-commands.yaml``、``scenes/resource-types.yaml``：
  数据库内容的同构导出。
"""

from __future__ import annotations

import re
import shutil
import uuid
from pathlib import Path
from typing import Any

import yaml

from ...config import configs_dir, package_seeds_dir
from ..commands.catalog import (
    COMMAND_META_SETTING_KEY,
    catalog_export_document,
    catalog_payload,
    compile_seed_catalog,
)
from .db import SETTING_NODE_GROUP, SETTING_ROBOT_DEFINITION, IntegrationDB
from .models import (
    NODE_TYPES_FILENAME,
    ROBOT_RESOURCES_FILENAME,
    NodeTypeFields,
    RobotResourceFields,
)

_NODE_HEADER = (
    "# 由 Isaac Sim Playgroud 根据数据库原子命令目录 1:1 自动生成，请勿手工维护；\n"
    "# 命名规则：ISAACSIM_<KIND 大写，非字母数字转下划线>，可直接导入\n"
    "# ros2-arm-task-manager 节点类型管理；统一走 /api/v1/orchestrator/execute。\n"
)
_RESOURCE_HEADER = (
    "# 由 Isaac Sim Playgroud 集成中心根据数据库自动生成，请勿手工维护；\n"
    "# 在网页「集成中心」编辑后重新生成即可。可直接导入 ros2-arm-task-manager 资源管理。\n"
)
_COMMANDS_HEADER = (
    "# 由 Isaac Sim Playgroud 根据数据库 atomic_commands 表自动导出，请勿手工维护；\n"
    "# 出厂种子位于 Python 包 seeds/commands/atomic-commands.yaml。\n"
)
_RESOURCE_TYPES_HEADER = (
    "# 由 Isaac Sim Playgroud 根据数据库 resource_types 表自动导出，请勿手工维护；\n"
    "# 出厂种子位于 Python 包 seeds/scenes/resource-types.yaml。\n"
)

#: 旧 kind -> 新规范 kind（一次性数据迁移；新设计不保留任何别名）。
KIND_RENAMES: dict[str, tuple[str, str | None]] = {
    "plan_arm": ("arm.move_pose", "arm"),
    "set_gripper": ("arm.set_gripper", "arm"),
    "move_object": ("object.move", None),
    "drop_object": ("object.drop", None),
}

#: 命令 category -> 对外节点 category。
_NODE_CATEGORY_MAP = {
    "arm": "manipulation",
    "gripper": "manipulation",
    "object": "manipulation",
    "query": "perception",
    "sensor": "perception",
    "camera": "perception",
    "world": "control",
}

#: 无默认值必填字段的占位示例（仅用于生成节点 default_inputs 模板）。
_FIELD_PLACEHOLDERS: dict[str, Any] = {
    "target": "arm_l",
    "position": [0.45, 0.0, 0.35],
    "orientation": [1.0, 0.0, 0.0, 0.0],
    "joints": [0.0, -0.5, 0.0, -2.0, 0.0, 1.5, 0.0],
    "value": 1.0,
    "height": 0.1,
    "distance": 0.1,
    "delta": [0.0, 0.0, 0.1],
    "scene_id": "franka_cell",
    "path": "/World/Franka",
    "prim_path": "/World/Franka",
    "name": "block_a",
}


class _FlowMap(dict[str, Any]):
    """标记该映射以 YAML flow style（{}）输出。"""


class _Dumper(yaml.SafeDumper):
    """SafeDumper + 与随仓库模板一致的 flow 花括号内侧空格（``{ key: val }``）。"""

    def write_indicator(  # type: ignore[override]
        self, indicator: str, need_whitespace: bool,
        whitespace: bool = False, indention: bool = False,
    ) -> None:
        if indicator == "}":
            # 收尾花括号前若尚无空格则补一个（空映射会输出为 { }）。
            need_whitespace = True
        super().write_indicator(indicator, need_whitespace, whitespace, indention)
        if indicator == "{":
            # 起始花括号后补空格；保持 whitespace=True，避免标量写出时重复补空格。
            self.stream.write(" ")
            self.column += 1
            self.whitespace = True


def _flow_map_representer(dumper: _Dumper, data: _FlowMap) -> yaml.nodes.MappingNode:
    return dumper.represent_mapping(
        "tag:yaml.org,2002:map", data.items(), flow_style=True
    )


_Dumper.add_representer(_FlowMap, _flow_map_representer)


# ---------------------------------------------------------------------------
# 旧 kind 迁移 + 出厂种子：包内 seeds -> DB
# ---------------------------------------------------------------------------

def migrate_command_kinds(db: IntegrationDB) -> list[dict[str, str]]:
    """把真实库中的旧 kind 主键一次性改名为新规范名（幂等，无别名）。"""
    changed: list[dict[str, str]] = []
    for old_kind, (new_kind, category) in KIND_RENAMES.items():
        if db.get_command(old_kind) is None:
            continue
        if db.get_command(new_kind) is not None:
            # 新旧并存（理论上不会）时不做合并，避免误删用户数据。
            continue
        if db.rename_command_kind(old_kind, new_kind, category=category):
            changed.append({"from": old_kind, "to": new_kind})
    return changed


def _command_seed_item(item: dict[str, Any], order: int) -> dict[str, Any]:
    return {
        "kind": item["kind"],
        "label": item.get("label") or item["kind"],
        "display_name": item.get("label") or item["kind"],
        "category": item.get("category", ""),
        "description": item.get("description", ""),
        "capabilities": item.get("capabilities", []),
        "read_only": item.get("read_only", False),
        "animated": item.get("animated", False),
        "control": item.get("control", False),
        "interrupt": item.get("interrupt", False),
        "default_timeout_s": item.get("default_timeout_s", 10.0),
        "timeout_per_duration_s": item.get("timeout_per_duration_s", 0.0),
        "required": item.get("required", []),
        "fields": item.get("fields", {}),
        "param_fields": item.get("params", {}),
        "is_active": True,
        "is_builtin": True,
        "sort_order": order,
    }


#: 用户在网页显式删除的内置命令 kind 墓碑；自动补种/启动种子会跳过，
#: 只有用户显式执行「同步内置命令」（修复动作）时才清除并恢复。
COMMAND_TOMBSTONE_SETTING_KEY = "command_tombstones_v1"


def get_command_tombstones(db: IntegrationDB) -> set[str]:
    value = db.get_setting(COMMAND_TOMBSTONE_SETTING_KEY, [])
    if not isinstance(value, list):
        return set()
    return {str(kind) for kind in value if isinstance(kind, str)}


def seed_builtin_commands(db: IntegrationDB, *, include_tombstoned: bool = False) -> int:
    """把包内出厂命令种子同步进库；只插入缺失 kind，不覆盖用户网页编辑。

    对已存在但缺新列内容的行（如旧库迁移后的 label / 超时系数）做最小回填。
    meta（flags/category/field_docs）是纯出厂元数据，始终对齐种子。
    ``include_tombstoned=True`` 用于用户显式触发的「同步内置命令」修复动作，
    会先清空墓碑再全量补齐。
    """
    seed_catalog = compile_seed_catalog()
    payload = catalog_payload(seed_catalog)
    db.set_setting(
        COMMAND_META_SETTING_KEY,
        {
            "flags_meta": payload["flags_meta"],
            "category_meta": payload["category_meta"],
            "field_docs": payload["field_docs"],
        },
    )

    tombstones: set[str] = set()
    if include_tombstoned:
        db.set_setting(COMMAND_TOMBSTONE_SETTING_KEY, [])
    else:
        tombstones = get_command_tombstones(db)

    inserted = 0
    for order, item in enumerate(payload["commands"]):
        kind = item["kind"]
        if kind in tombstones:
            continue
        existing = db.get_command(kind)
        if existing is None:
            db.upsert_command(_command_seed_item(item, order))
            inserted += 1
            continue
        patch: dict[str, Any] = {}
        if not existing.get("label"):
            patch["label"] = item.get("label") or kind
        if not existing.get("timeout_per_duration_s") and item.get(
            "timeout_per_duration_s"
        ):
            patch["timeout_per_duration_s"] = item["timeout_per_duration_s"]
        if patch:
            db.update_command_fields(kind, patch)
    return inserted


# ---------------------------------------------------------------------------
# 节点类型：原子命令 -> 对外节点类型的 1:1 投影（不落 node_types 表）
# ---------------------------------------------------------------------------

def node_type_name_for_kind(kind: str) -> str:
    """``arm.move_by`` -> ``ISAACSIM_ARM_MOVE_BY``。"""
    normalized = re.sub(r"[^A-Za-z0-9]+", "_", kind).strip("_").upper()
    return f"ISAACSIM_{normalized}"


def node_type_uuid_for_kind(kind: str) -> str:
    """由 kind 派生稳定 UUIDv5，保证重复导出/多次导入幂等。"""
    return str(uuid.uuid5(uuid.NAMESPACE_URL, f"isaacsim-playgroud:node-type:{kind}"))


def _placeholder_for_field(name: str, doc: dict[str, Any] | None) -> Any:
    if name in _FIELD_PLACEHOLDERS:
        return _FIELD_PLACEHOLDERS[name]
    doc = doc or {}
    field_type = str(doc.get("type") or "")
    if doc.get("enum"):
        return list(doc["enum"])[0]
    if field_type in {"vector3", "position"}:
        return [0.0, 0.0, 0.0]
    if field_type in {"vector4", "quaternion", "orientation"}:
        return [1.0, 0.0, 0.0, 0.0]
    if field_type in {"integer", "int"}:
        return 1
    if field_type in {"number", "float"}:
        return 0.0
    if field_type == "boolean":
        return False
    return ""


def _default_inputs_for_command(command: dict[str, Any]) -> dict[str, Any]:
    """按命令字段/参数声明生成对齐的 default_inputs 模板。"""
    kind = command["kind"]
    inputs: dict[str, Any] = {"session_id": "scene.franka_cell", "kind": kind}
    fields: dict[str, Any] = command.get("fields") or {}
    param_fields: dict[str, Any] = command.get("param_fields") or command.get("params") or {}
    required = set(command.get("required") or [])

    for name, doc in fields.items():
        if name == "kind" or name in inputs:
            continue
        if isinstance(doc, dict) and "default" in doc and doc["default"] is not None:
            inputs[name] = doc["default"]
        elif name in required:
            inputs[name] = _placeholder_for_field(name, doc if isinstance(doc, dict) else None)

    params: dict[str, Any] = {}
    for name, doc in param_fields.items():
        if isinstance(doc, dict) and "default" in doc and doc["default"] is not None:
            params[name] = doc["default"]
        elif name in required:
            params[name] = _placeholder_for_field(name, doc if isinstance(doc, dict) else None)
    if params:
        inputs["params"] = params
    return inputs


def project_node_type(command: dict[str, Any], order: int = 0) -> dict[str, Any]:
    """一条原子命令 -> 一个对外节点类型条目（参数对齐、稳定命名/UUID）。"""
    kind = command["kind"]
    category = _NODE_CATEGORY_MAP.get(command.get("category", ""), "general")
    timeout = command.get("default_timeout_s", 10.0)
    return {
        "uuid": node_type_uuid_for_kind(kind),
        "name": node_type_name_for_kind(kind),
        "display_name": command.get("display_name") or command.get("label") or kind,
        "category": category,
        "description": command.get("description", ""),
        "request_type": "restful",
        "default_inputs": _default_inputs_for_command(command),
        "default_outputs": {
            "success": False,
            "message": "",
            "status": "",
            "job_id": "",
        },
        "default_config": {"timeout": timeout},
        "allowed_robots": [],
        "resource_kind": None,
        "resource_binding": "fixed",
        "endpoint_capability": None,
        "allowed_resources": [],
        "ros2_endpoint": "",
        "ros2_service_interface": "",
        "ros2_call_type": "service",
        "rest_method": "POST",
        "rest_url": "/api/v1/orchestrator/execute",
        "rest_headers": {"Content-Type": "application/json"},
        "is_active": bool(command.get("is_active", True)),
        # 以下为内部溯源字段（渲染时 _ordered_node_entry 会过滤掉）。
        "source_kind": kind,
        "sort_order": order,
    }


def project_node_types(commands: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [project_node_type(command, index) for index, command in enumerate(commands)]


# ---------------------------------------------------------------------------
# 种子：机器人资源 YAML -> DB（仅在对应表/设置为空时执行）
# ---------------------------------------------------------------------------

def seed_robot_resources_from_yaml(db: IntegrationDB, path: Path | None = None) -> int:
    if db.list_robot_resources() or db.get_setting(SETTING_ROBOT_DEFINITION):
        return 0
    path = path or (package_seeds_dir() / ROBOT_RESOURCES_FILENAME)
    if not path.is_file():
        return 0
    try:
        doc = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    except yaml.YAMLError:
        return 0
    if not isinstance(doc, dict) or not isinstance(doc.get("resources"), list):
        return 0

    definition = {
        "name": str(doc.get("name") or ""),
        "description": str(doc.get("description") or ""),
        "definition_uuid": doc.get("definition_uuid"),
        "servers": doc.get("servers") if isinstance(doc.get("servers"), dict) else {},
        "models": doc.get("models") if isinstance(doc.get("models"), dict) else {},
    }
    db.set_setting(SETTING_ROBOT_DEFINITION, definition)

    count = 0
    for order, raw in enumerate(doc["resources"]):
        if not isinstance(raw, dict) or not raw.get("code"):
            continue
        try:
            fields = RobotResourceFields.model_validate(raw)
        except Exception:  # noqa: BLE001 - 种子文件中单条损坏不应阻断启动
            continue
        item = fields.model_dump()
        item["sort_order"] = order
        db.insert_robot_resource(item)
        count += 1
    return count


def seed_resource_types_to_db() -> int:
    """资源类型（L1）种子：包内 YAML -> resource_types 表。"""
    from ..scenes.resource_types import seed_resource_types

    return seed_resource_types()


def seed_all(db: IntegrationDB) -> dict[str, Any]:
    """幂等初始化全部数据；返回迁移/新增统计。"""
    migrated = migrate_command_kinds(db)
    return {
        "kinds_migrated": migrated,
        "commands_inserted": seed_builtin_commands(db),
        "resource_types_inserted": seed_resource_types_to_db(),
        "robot_resources_inserted": seed_robot_resources_from_yaml(db),
    }


# ---------------------------------------------------------------------------
# 生成：DB -> YAML 文本
# ---------------------------------------------------------------------------

#: 节点条目字段的固定输出顺序（与随仓库模板一致，便于 diff）。
_NODE_FIELD_ORDER = (
    "uuid",
    "name",
    "display_name",
    "category",
    "description",
    "request_type",
    "default_inputs",
    "default_outputs",
    "default_config",
    "allowed_robots",
    "resource_kind",
    "resource_binding",
    "endpoint_capability",
    "allowed_resources",
    "ros2_endpoint",
    "ros2_service_interface",
    "ros2_call_type",
    "rest_method",
    "rest_url",
    "rest_headers",
    "is_active",
)


def _ordered_node_entry(item: dict[str, Any]) -> dict[str, Any]:
    return {key: item.get(key) for key in _NODE_FIELD_ORDER}


def render_node_types(group: dict[str, Any], items: list[dict[str, Any]]) -> str:
    """生成 node-types YAML 文本（含头部注释）。"""
    document = {
        "group": {
            "name": group.get("name") or "Isaac Sim 节点类型",
            "description": group.get("description", ""),
            "is_pinned": bool(group.get("is_pinned", False)),
            "is_default": bool(group.get("is_default", False)),
        },
        "node_types": [_ordered_node_entry(item) for item in items],
    }
    body = yaml.dump(
        document,
        Dumper=_Dumper,
        allow_unicode=True,
        sort_keys=False,
        default_flow_style=False,
        width=4096,
    )
    return _NODE_HEADER + body


def _flow_model(definition: dict[str, Any]) -> dict[str, Any]:
    """把 servers/models 中的小映射标记为 flow style，其余保持 block。"""
    rendered: dict[str, Any] = {}
    servers = definition.get("servers") or {}
    if isinstance(servers, dict) and servers:
        rendered["servers"] = {
            name: _FlowMap(
                ip=str(server.get("ip", "")),
                port=int(server.get("port", 0)),
            )
            for name, server in servers.items()
            if isinstance(server, dict)
        }

    models = definition.get("models") or {}
    flow_models: dict[str, Any] = {}
    if isinstance(models, dict):
        for model_name, model in models.items():
            if not isinstance(model, dict):
                continue
            endpoints = model.get("endpoints") or {}
            capabilities = model.get("capabilities") or {}
            flow_models[model_name] = {
                "kind": model.get("kind", "robot_arm"),
                "description": model.get("description", ""),
                "endpoints": {
                    ep_name: _FlowMap(
                        protocol=str(ep.get("protocol", "rest")),
                        method=str(ep.get("method", "GET")),
                        server=str(ep.get("server", "")),
                        service_interface=str(ep.get("service_interface", "")),
                        call_type=str(ep.get("call_type", "service")),
                    )
                    for ep_name, ep in endpoints.items()
                    if isinstance(ep, dict)
                },
                "capabilities": {
                    cap_name: _FlowMap(
                        endpoint=str(cap.get("endpoint", "")),
                        request_params=cap.get("request_params", {}) or {},
                        description=str(cap.get("description", "")),
                    )
                    for cap_name, cap in capabilities.items()
                    if isinstance(cap, dict)
                },
            }
    if flow_models:
        rendered["models"] = flow_models
    return rendered


def render_robot_resources(
    definition: dict[str, Any], items: list[dict[str, Any]]
) -> str:
    """生成 robot-resources YAML 文本（含头部注释，严格顶层键集合）。"""
    document: dict[str, Any] = {}
    if definition.get("name"):
        document["name"] = definition["name"]
    if definition.get("description"):
        document["description"] = definition["description"]
    if definition.get("definition_uuid"):
        document["definition_uuid"] = definition["definition_uuid"]
    document.update(_flow_model(definition))
    document["resources"] = [
        {
            "uuid": item["uuid"],
            "code": item["code"],
            "display_name": item["display_name"],
            "model": item["model"],
            "description": item.get("description", ""),
            "is_enabled": bool(item.get("is_enabled", True)),
            "endpoints": dict(item.get("endpoints") or {}),
        }
        for item in items
    ]
    body = yaml.dump(
        document,
        Dumper=_Dumper,
        allow_unicode=True,
        sort_keys=False,
        default_flow_style=False,
        width=4096,
    )
    return _RESOURCE_HEADER + body


def render_atomic_commands() -> tuple[str, int]:
    """数据库 atomic_commands -> configs 导出 YAML 文本。"""
    document = catalog_export_document()
    body = yaml.dump(
        document,
        Dumper=_Dumper,
        allow_unicode=True,
        sort_keys=False,
        default_flow_style=False,
        width=4096,
    )
    return _COMMANDS_HEADER + body, len(document.get("commands") or [])


def render_resource_types() -> tuple[str, int]:
    """数据库 resource_types -> configs 导出 YAML 文本。"""
    from ..scenes.resource_types import resource_types_export_document

    document = resource_types_export_document()
    body = yaml.dump(
        document,
        Dumper=_Dumper,
        allow_unicode=True,
        sort_keys=False,
        default_flow_style=False,
        width=4096,
    )
    return _RESOURCE_TYPES_HEADER + body, len(document.get("types") or [])


def write_generated_file(filename: str, content: str) -> tuple[Path, Path | None]:
    """把生成内容写回 ``configs/<filename>``（支持子目录）；首次覆盖留存 .bak。

    备份只在 ``<filename>.bak`` 尚不存在时创建，因此保留的是「数据库化之前」
    的原始手工模板，而不是每次生成的上一版。
    """
    path = configs_dir() / filename
    path.parent.mkdir(parents=True, exist_ok=True)
    backup_path: Path | None = None
    if path.is_file():
        try:
            previous = path.read_text(encoding="utf-8")
        except OSError:
            previous = ""
        if previous != content:
            backup = path.with_name(path.name + ".bak")
            if not backup.exists():
                shutil.copy2(path, backup)
                backup_path = backup
    path.write_text(content, encoding="utf-8", newline="\n")
    return path, backup_path
