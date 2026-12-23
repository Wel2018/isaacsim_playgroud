"""集成中心域的 SQLModel 表模型（与历史 SQLite DDL 同构）。

四类资源：

- ``integration_settings``：分组元数据、servers/models 文档等单例 JSON KV；
- ``atomic_commands``：底层原子命令目录（Python 目录为内置种子，可覆盖展示字段）；
- ``node_types``：对外节点类型（UUID 是外部管理器中的稳定身份）；
- ``robot_resources``：机器人资源实例。

布尔标志在历史 DDL 中为 INTEGER 0/1，这里沿用 ``int`` 映射以保证
新建库的列类型与默认值和旧库一致；仓储层负责与 ``bool`` 互转。
所有复杂结构均以 ``*_json`` TEXT 列保存 JSON 字符串。
"""

from __future__ import annotations

from sqlalchemy import Index
from sqlmodel import Field

from ..db import AppSQLModel


class IntegrationSettingRow(AppSQLModel, table=True):
    __tablename__ = "integration_settings"

    key: str = Field(primary_key=True)
    value_json: str
    updated_at: float


class AtomicCommandRow(AppSQLModel, table=True):
    __tablename__ = "atomic_commands"

    kind: str = Field(primary_key=True)
    #: 中文短名（与出厂种子 label 对齐；网页可通过 display_name 覆盖展示名）。
    label: str = Field(default="")
    display_name: str = Field(default="")
    category: str = Field(default="")
    description: str = Field(default="")
    capabilities_json: str = Field(default="[]")
    read_only: int = Field(default=0)
    animated: int = Field(default=0)
    control: int = Field(default=0)
    interrupt: int = Field(default=0)
    default_timeout_s: float = Field(default=10.0)
    #: 运动类超时随 duration 放宽系数（0 表示不放宽）。
    timeout_per_duration_s: float = Field(default=0.0)
    required_json: str = Field(default="[]")
    fields_json: str = Field(default="{}")
    param_fields_json: str = Field(default="{}")
    is_active: int = Field(default=1)
    is_builtin: int = Field(default=1)
    sort_order: int = Field(default=0)
    updated_at: float


class NodeTypeRow(AppSQLModel, table=True):
    __tablename__ = "node_types"
    __table_args__ = (Index("idx_node_types_name", "name"),)

    uuid: str = Field(primary_key=True)
    name: str
    display_name: str = Field(default="")
    category: str = Field(default="general")
    description: str = Field(default="")
    request_type: str = Field(default="restful")
    default_inputs_json: str = Field(default="{}")
    default_outputs_json: str = Field(default="{}")
    default_config_json: str = Field(default="{}")
    allowed_robots_json: str = Field(default="[]")
    resource_kind: str | None = Field(default=None)
    resource_binding: str = Field(default="fixed")
    endpoint_capability: str | None = Field(default=None)
    allowed_resources_json: str = Field(default="[]")
    ros2_endpoint: str = Field(default="")
    ros2_service_interface: str = Field(default="")
    ros2_call_type: str = Field(default="service")
    rest_method: str = Field(default="POST")
    rest_url: str = Field(default="")
    rest_headers_json: str = Field(default="{}")
    is_active: int = Field(default=1)
    source_kind: str | None = Field(default=None)
    sort_order: int = Field(default=0)
    updated_at: float


class RobotResourceRow(AppSQLModel, table=True):
    __tablename__ = "robot_resources"
    __table_args__ = (Index("idx_robot_resources_code", "code"),)

    uuid: str = Field(primary_key=True)
    code: str
    display_name: str
    model: str
    description: str = Field(default="")
    is_enabled: int = Field(default=1)
    endpoints_json: str = Field(default="{}")
    sort_order: int = Field(default=0)
    updated_at: float
