"""集成中心的 SQLModel/SQLite 持久化（复用 ``data/playgroud.db``）。

与 :mod:`isaacsim_playgroud_service.domain.scenes.db` 共用同一套
SQLModel 元数据、引擎与会话工厂（见
:mod:`isaacsim_playgroud_service.domain.db`）。表模型见
:mod:`isaacsim_playgroud_service.domain.integrations.db_models`：

- ``atomic_commands``：底层原子命令目录（Python 目录为内置种子，可覆盖展示字段）；
- ``node_types``：对外节点类型（UUID 是外部管理器中的稳定身份）；
- ``robot_resources``：机器人资源实例；
- ``integration_settings``：分组元数据、servers/models 文档等单例 JSON。
"""

from __future__ import annotations

import json
import threading
import time
from typing import Any

from sqlalchemy import text
from sqlmodel import select

from ..db import dispose_engine, init_db, session_scope
from .db_models import (
    AtomicCommandRow,
    IntegrationSettingRow,
    NodeTypeRow,
    RobotResourceRow,
)

#: integration_settings 中使用的键。
SETTING_NODE_GROUP = "node_types_group"
SETTING_ROBOT_DEFINITION = "robot_definition"
#: 命令目录的非行级 meta（flags_meta/category_meta/field_docs）。
SETTING_COMMAND_META = "command_catalog_meta_v1"


def _dumps(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False)


def _loads(text_value: str | None, default: Any) -> Any:
    if not text_value:
        return default
    try:
        return json.loads(text_value)
    except (TypeError, json.JSONDecodeError):
        return default


class IntegrationDB:
    """线程安全的集成资源库；引擎按 ``db_path()`` 惰性建立并可换库。"""

    def __init__(self) -> None:
        self._lock = threading.RLock()

    # ---- 连接/初始化 -------------------------------------------------------

    def init(self) -> None:
        with self._lock:
            init_db()
            self.ensure_columns()

    def ensure_columns(self) -> None:
        """对已存在的旧库做轻量补列（create_all 不会给老表加列）。幂等。"""
        required = {
            "atomic_commands": {
                "label": "ALTER TABLE atomic_commands ADD COLUMN label VARCHAR DEFAULT ''",
                "timeout_per_duration_s": (
                    "ALTER TABLE atomic_commands "
                    "ADD COLUMN timeout_per_duration_s FLOAT DEFAULT 0.0"
                ),
            },
        }
        with self._lock, session_scope() as session:
            for table, columns in required.items():
                existing = {
                    str(row[1])
                    for row in session.exec(text(f"PRAGMA table_info({table})")).all()
                }
                if not existing:
                    # 表尚不存在（create_all 已建新表，理论上不会走到）；跳过。
                    continue
                for name, ddl in columns.items():
                    if name not in existing:
                        session.exec(text(ddl))

    def rename_command_kind(
        self, old_kind: str, new_kind: str, *, category: str | None = None
    ) -> bool:
        """命令 kind 主键迁移（旧名 -> 新名，一次性数据迁移）。

        同时清空 aliases_json：新设计不保留命令别名。可选地把 category 一并改派
        （如 set_gripper 从 gripper 并入 arm）。返回是否实际更新。
        """
        with self._lock, session_scope() as session:
            row = session.get(AtomicCommandRow, old_kind)
            if row is None or session.get(AtomicCommandRow, new_kind) is not None:
                return False
            row.kind = new_kind
            if category is not None:
                row.category = category
            row.updated_at = time.time()
            return True

    def close(self) -> None:
        with self._lock:
            dispose_engine()

    # ---- 通用 KV 设置 ------------------------------------------------------

    def get_setting(self, key: str, default: Any = None) -> Any:
        with self._lock, session_scope() as session:
            row = session.get(IntegrationSettingRow, key)
            value_json = row.value_json if row else None
        return _loads(value_json, default)

    def set_setting(self, key: str, value: Any) -> None:
        with self._lock, session_scope() as session:
            session.merge(
                IntegrationSettingRow(
                    key=key,
                    value_json=_dumps(value),
                    updated_at=time.time(),
                )
            )

    # ---- 原子命令 ----------------------------------------------------------

    def list_commands(self) -> list[dict[str, Any]]:
        with self._lock, session_scope() as session:
            rows = session.exec(
                select(AtomicCommandRow).order_by(
                    AtomicCommandRow.sort_order, AtomicCommandRow.kind
                )
            ).all()
            return [self._command_row(row) for row in rows]

    def get_command(self, kind: str) -> dict[str, Any] | None:
        with self._lock, session_scope() as session:
            row = session.get(AtomicCommandRow, kind)
            return self._command_row(row) if row else None

    def upsert_command(self, item: dict[str, Any]) -> None:
        """插入或整体覆盖一条命令（种子同步与编辑共用）。"""
        now = time.time()
        row = AtomicCommandRow(
            kind=item["kind"],
            label=item.get("label", ""),
            display_name=item.get("display_name", ""),
            category=item.get("category", ""),
            description=item.get("description", ""),
            capabilities_json=_dumps(item.get("capabilities", [])),
            read_only=int(item.get("read_only", False)),
            animated=int(item.get("animated", False)),
            control=int(item.get("control", False)),
            interrupt=int(item.get("interrupt", False)),
            default_timeout_s=float(item.get("default_timeout_s", 10.0)),
            timeout_per_duration_s=float(item.get("timeout_per_duration_s", 0.0)),
            required_json=_dumps(item.get("required", [])),
            fields_json=_dumps(item.get("fields", {})),
            param_fields_json=_dumps(item.get("param_fields", {})),
            is_active=int(item.get("is_active", True)),
            is_builtin=int(item.get("is_builtin", True)),
            sort_order=int(item.get("sort_order", 0)),
            updated_at=now,
        )
        with self._lock, session_scope() as session:
            session.merge(row)

    def update_command_fields(self, kind: str, patch: dict[str, Any]) -> bool:
        """只更新网页可编辑字段；返回是否命中行。"""
        if not patch:
            return self.get_command(kind) is not None
        json_fields = {
            "required": "required_json",
            "fields": "fields_json",
            "param_fields": "param_fields_json",
        }
        scalar_fields = {
            "label": "label",
            "display_name": "display_name",
            "category": "category",
            "description": "description",
            "default_timeout_s": "default_timeout_s",
            "timeout_per_duration_s": "timeout_per_duration_s",
            "is_active": "is_active",
        }
        with self._lock, session_scope() as session:
            row = session.get(AtomicCommandRow, kind)
            if row is None:
                return False
            changed = False
            for key, column in scalar_fields.items():
                if key in patch and patch[key] is not None:
                    value = patch[key]
                    setattr(row, column, int(value) if key == "is_active" else value)
                    changed = True
            for key, column in json_fields.items():
                if key in patch and patch[key] is not None:
                    setattr(row, column, _dumps(patch[key]))
                    changed = True
            if changed:
                row.updated_at = time.time()
        return True

    def delete_command(self, kind: str) -> bool:
        """删除一条原子命令行；返回是否命中。"""
        with self._lock, session_scope() as session:
            row = session.get(AtomicCommandRow, kind)
            if row is None:
                return False
            session.delete(row)
            return True

    @staticmethod
    def _command_row(row: AtomicCommandRow) -> dict[str, Any]:
        return {
            "kind": row.kind,
            "label": row.label,
            "display_name": row.display_name,
            "category": row.category,
            "description": row.description,
            "capabilities": _loads(row.capabilities_json, []),
            "read_only": bool(row.read_only),
            "animated": bool(row.animated),
            "control": bool(row.control),
            "interrupt": bool(row.interrupt),
            "default_timeout_s": row.default_timeout_s,
            "timeout_per_duration_s": row.timeout_per_duration_s,
            "required": _loads(row.required_json, []),
            "fields": _loads(row.fields_json, {}),
            "param_fields": _loads(row.param_fields_json, {}),
            "is_active": bool(row.is_active),
            "is_builtin": bool(row.is_builtin),
            "sort_order": row.sort_order,
            "updated_at": row.updated_at,
        }

    # ---- 节点类型 ----------------------------------------------------------

    def list_node_types(self) -> list[dict[str, Any]]:
        with self._lock, session_scope() as session:
            rows = session.exec(
                select(NodeTypeRow).order_by(NodeTypeRow.sort_order, text("rowid"))
            ).all()
            return [self._node_row(row) for row in rows]

    def get_node_type(self, uuid: str) -> dict[str, Any] | None:
        with self._lock, session_scope() as session:
            row = session.get(NodeTypeRow, uuid)
            return self._node_row(row) if row else None

    def node_name_exists(self, name: str, exclude_uuid: str | None = None) -> bool:
        with self._lock, session_scope() as session:
            stmt = select(NodeTypeRow.uuid).where(NodeTypeRow.name == name)
            if exclude_uuid:
                stmt = stmt.where(NodeTypeRow.uuid != exclude_uuid)
            return session.exec(stmt).first() is not None

    def insert_node_type(self, item: dict[str, Any]) -> None:
        self._write_node(item, update=False)

    def update_node_type(self, uuid: str, item: dict[str, Any]) -> bool:
        """用完整字段对象替换一行（可空字段允许显式写为 None）。"""
        if self.get_node_type(uuid) is None:
            return False
        item["uuid"] = uuid
        self._write_node(item, update=True)
        return True

    def delete_node_type(self, uuid: str) -> bool:
        with self._lock, session_scope() as session:
            row = session.get(NodeTypeRow, uuid)
            if row is None:
                return False
            session.delete(row)
            return True

    def _write_node(self, item: dict[str, Any], *, update: bool) -> None:
        now = time.time()
        row = NodeTypeRow(
            uuid=item["uuid"],
            name=item["name"],
            display_name=item.get("display_name", ""),
            category=item.get("category", "general"),
            description=item.get("description", ""),
            request_type=item.get("request_type", "restful"),
            default_inputs_json=_dumps(item.get("default_inputs", {})),
            default_outputs_json=_dumps(item.get("default_outputs", {})),
            default_config_json=_dumps(item.get("default_config", {})),
            allowed_robots_json=_dumps(item.get("allowed_robots", [])),
            resource_kind=item.get("resource_kind"),
            resource_binding=item.get("resource_binding", "fixed"),
            endpoint_capability=item.get("endpoint_capability"),
            allowed_resources_json=_dumps(item.get("allowed_resources", [])),
            ros2_endpoint=item.get("ros2_endpoint", ""),
            ros2_service_interface=item.get("ros2_service_interface", ""),
            ros2_call_type=item.get("ros2_call_type", "service"),
            rest_method=item.get("rest_method", "POST"),
            rest_url=item.get("rest_url", ""),
            rest_headers_json=_dumps(item.get("rest_headers", {})),
            is_active=int(item.get("is_active", True)),
            source_kind=item.get("source_kind"),
            sort_order=int(item.get("sort_order", 0)),
            updated_at=now,
        )
        with self._lock, session_scope() as session:
            if update:
                session.merge(row)
            else:
                session.add(row)

    @staticmethod
    def _node_row(row: NodeTypeRow) -> dict[str, Any]:
        return {
            "uuid": row.uuid,
            "name": row.name,
            "display_name": row.display_name,
            "category": row.category,
            "description": row.description,
            "request_type": row.request_type,
            "default_inputs": _loads(row.default_inputs_json, {}),
            "default_outputs": _loads(row.default_outputs_json, {}),
            "default_config": _loads(row.default_config_json, {}),
            "allowed_robots": _loads(row.allowed_robots_json, []),
            "resource_kind": row.resource_kind,
            "resource_binding": row.resource_binding,
            "endpoint_capability": row.endpoint_capability,
            "allowed_resources": _loads(row.allowed_resources_json, []),
            "ros2_endpoint": row.ros2_endpoint,
            "ros2_service_interface": row.ros2_service_interface,
            "ros2_call_type": row.ros2_call_type,
            "rest_method": row.rest_method,
            "rest_url": row.rest_url,
            "rest_headers": _loads(row.rest_headers_json, {}),
            "is_active": bool(row.is_active),
            "source_kind": row.source_kind,
            "sort_order": row.sort_order,
            "updated_at": row.updated_at,
        }

    # ---- 机器人资源 --------------------------------------------------------

    def list_robot_resources(self) -> list[dict[str, Any]]:
        with self._lock, session_scope() as session:
            rows = session.exec(
                select(RobotResourceRow).order_by(
                    RobotResourceRow.sort_order, text("rowid")
                )
            ).all()
            return [self._resource_row(row) for row in rows]

    def get_robot_resource(self, uuid: str) -> dict[str, Any] | None:
        with self._lock, session_scope() as session:
            row = session.get(RobotResourceRow, uuid)
            return self._resource_row(row) if row else None

    def insert_robot_resource(self, item: dict[str, Any]) -> None:
        self._write_resource(item, update=False)

    def update_robot_resource(self, uuid: str, item: dict[str, Any]) -> bool:
        """用完整字段对象替换一行。"""
        if self.get_robot_resource(uuid) is None:
            return False
        item["uuid"] = uuid
        self._write_resource(item, update=True)
        return True

    def delete_robot_resource(self, uuid: str) -> bool:
        with self._lock, session_scope() as session:
            row = session.get(RobotResourceRow, uuid)
            if row is None:
                return False
            session.delete(row)
            return True

    def _write_resource(self, item: dict[str, Any], *, update: bool) -> None:
        now = time.time()
        row = RobotResourceRow(
            uuid=item["uuid"],
            code=item["code"],
            display_name=item["display_name"],
            model=item["model"],
            description=item.get("description", ""),
            is_enabled=int(item.get("is_enabled", True)),
            endpoints_json=_dumps(item.get("endpoints", {})),
            sort_order=int(item.get("sort_order", 0)),
            updated_at=now,
        )
        with self._lock, session_scope() as session:
            if update:
                session.merge(row)
            else:
                session.add(row)

    @staticmethod
    def _resource_row(row: RobotResourceRow) -> dict[str, Any]:
        return {
            "uuid": row.uuid,
            "code": row.code,
            "display_name": row.display_name,
            "model": row.model,
            "description": row.description,
            "is_enabled": bool(row.is_enabled),
            "endpoints": _loads(row.endpoints_json, {}),
            "sort_order": row.sort_order,
            "updated_at": row.updated_at,
        }


#: 进程内单例（与 scene_db 一致）。
integration_db = IntegrationDB()
