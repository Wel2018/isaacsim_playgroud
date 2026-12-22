"""两份对外 YAML 的种子导入与数据库 -> YAML 生成。

生成结果必须能直接通过 ros2-arm-task-manager 管理面板的 Zod 导入校验：

- ``node-types.isaacsim.yaml``：``group`` + ``node_types``，字段集合见
  外部 ``nodeTypeYaml.ts``；
- ``robot-resources.isaacsim.yaml``：严格顶层 ``name/description/
  definition_uuid/servers/models/resources``，models 内 endpoints/capabilities
  结构见外部 ``robotResourceYaml.ts``。

渲染时刻意把 servers、model endpoints、capabilities 的小映射输出为 flow style
（``{ endpoint: command, ... }``），既贴近随仓库提供的原始模板，也保持
``/configs`` 既有契约测试中的关键文本断言。
"""

from __future__ import annotations

import shutil
from pathlib import Path
from typing import Any

import yaml

from ...config import configs_dir
from ..commands.catalog import catalog_payload
from .db import SETTING_NODE_GROUP, SETTING_ROBOT_DEFINITION, IntegrationDB
from .models import (
    NODE_TYPES_FILENAME,
    ROBOT_RESOURCES_FILENAME,
    NodeTypeFields,
    RobotResourceFields,
)

_NODE_HEADER = (
    "# 由 Isaac Sim Playgroud 集成中心根据数据库自动生成，请勿手工维护；\n"
    "# 在网页「集成中心」编辑后重新生成即可。可直接导入 ros2-arm-task-manager 节点类型管理。\n"
)
_RESOURCE_HEADER = (
    "# 由 Isaac Sim Playgroud 集成中心根据数据库自动生成，请勿手工维护；\n"
    "# 在网页「集成中心」编辑后重新生成即可。可直接导入 ros2-arm-task-manager 资源管理。\n"
)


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
# 种子：Python 命令目录 -> DB
# ---------------------------------------------------------------------------

def seed_builtin_commands(db: IntegrationDB) -> int:
    """把代码内命令目录同步进库；只插入缺失 kind，永不覆盖用户在网页上的修改。

    后续版本新增的 kind 会在重启/同步时自动补齐。
    """
    payload = catalog_payload()
    inserted = 0
    for order, item in enumerate(payload["commands"]):
        kind = item["kind"]
        if db.get_command(kind) is not None:
            continue
        db.upsert_command(
            {
                "kind": kind,
                "display_name": item.get("label") or kind,
                "category": item.get("category", ""),
                "description": item.get("description", ""),
                "aliases": item.get("aliases", []),
                "capabilities": item.get("capabilities", []),
                "read_only": item.get("read_only", False),
                "animated": item.get("animated", False),
                "control": item.get("control", False),
                "interrupt": item.get("interrupt", False),
                "default_timeout_s": item.get("default_timeout_s", 10.0),
                "required": item.get("required", []),
                "fields": item.get("fields", {}),
                "param_fields": item.get("params", {}),
                "is_active": True,
                "is_builtin": True,
                "sort_order": order,
            }
        )
        inserted += 1
    return inserted


# ---------------------------------------------------------------------------
# 种子：YAML -> DB（仅在对应表/设置为空时执行，保证用户编辑不被覆盖）
# ---------------------------------------------------------------------------

def seed_node_types_from_yaml(db: IntegrationDB, path: Path | None = None) -> int:
    if db.list_node_types():
        return 0
    path = path or (configs_dir() / NODE_TYPES_FILENAME)
    if not path.is_file():
        return 0
    try:
        doc = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    except yaml.YAMLError:
        return 0
    if not isinstance(doc, dict) or not isinstance(doc.get("node_types"), list):
        return 0

    group = doc.get("group") if isinstance(doc.get("group"), dict) else {}
    db.set_setting(
        SETTING_NODE_GROUP,
        {
            "name": str(group.get("name") or "Isaac Sim 节点类型"),
            "description": str(group.get("description") or ""),
            "is_pinned": bool(group.get("is_pinned", False)),
            "is_default": bool(group.get("is_default", False)),
        },
    )

    count = 0
    for order, raw in enumerate(doc["node_types"]):
        if not isinstance(raw, dict) or not raw.get("name"):
            continue
        try:
            fields = NodeTypeFields.model_validate(raw)
        except Exception:  # noqa: BLE001 - 种子文件中单条损坏不应阻断启动
            continue
        item = fields.model_dump()
        item["sort_order"] = order
        db.insert_node_type(item)
        count += 1
    return count


def seed_robot_resources_from_yaml(db: IntegrationDB, path: Path | None = None) -> int:
    if db.list_robot_resources() or db.get_setting(SETTING_ROBOT_DEFINITION):
        return 0
    path = path or (configs_dir() / ROBOT_RESOURCES_FILENAME)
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


def seed_all(db: IntegrationDB) -> dict[str, int]:
    """幂等初始化全部集成数据；返回各类新增数量。"""
    return {
        "commands_inserted": seed_builtin_commands(db),
        "node_types_inserted": seed_node_types_from_yaml(db),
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


def write_generated_file(filename: str, content: str) -> tuple[Path, Path | None]:
    """把生成内容写回 ``configs/<filename>``；首次覆盖已有文件时留存 .bak。

    备份只在 ``<filename>.bak`` 尚不存在时创建，因此保留的是「数据库化之前」
    的原始手工模板，而不是每次生成的上一版。
    """
    directory = configs_dir()
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / filename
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
