"""场景配置域的 SQLModel 表模型。

四张表与历史原生 ``sqlite3`` 实现的 DDL 保持同名、同列、同主键、同外键
级联与同索引：

- ``scene_configs``：场景主表（一个场景一行）；
- ``watch_resources``：场景监控资源，复合主键 ``(scene_id, id)``；
- ``instructions``：指令，复合主键 ``(scene_id, id)``；
- ``instruction_steps``：指令步骤，复合主键
  ``(scene_id, instruction_id, id)``，并通过复合外键级联到指令。

JSON 结构（``ops`` / ``position_hint`` / ``params`` / ``retry``）仍以
TEXT 列存储，由仓储层负责 ``json.dumps/loads``，从而与既有数据库文件
逐字节兼容。
"""

from __future__ import annotations

from sqlalchemy import ForeignKeyConstraint, Index
from sqlmodel import Field

from ..db import AppSQLModel


class SceneConfigRow(AppSQLModel, table=True):
    __tablename__ = "scene_configs"

    scene_id: str = Field(primary_key=True)
    name: str = Field(default="")
    description: str = Field(default="")
    usd: str = Field(default="")
    session_id: str = Field(default="")
    updated_at: float


class WatchResourceRow(AppSQLModel, table=True):
    __tablename__ = "watch_resources"
    __table_args__ = (
        ForeignKeyConstraint(
            ["scene_id"],
            ["scene_configs.scene_id"],
            ondelete="CASCADE",
        ),
        Index("idx_watch_resources_scene", "scene_id"),
    )

    scene_id: str = Field(primary_key=True)
    id: str = Field(primary_key=True)
    seq: int = Field(default=0)
    prim_path: str
    type: str
    label: str = Field(default="")
    ops_json: str = Field(default="[]")
    position_hint_json: str | None = Field(default=None)


class InstructionRow(AppSQLModel, table=True):
    __tablename__ = "instructions"
    __table_args__ = (
        ForeignKeyConstraint(
            ["scene_id"],
            ["scene_configs.scene_id"],
            ondelete="CASCADE",
        ),
        Index("idx_instructions_scene", "scene_id"),
    )

    scene_id: str = Field(primary_key=True)
    id: str = Field(primary_key=True)
    seq: int = Field(default=0)
    name: str = Field(default="")
    description: str = Field(default="")


class InstructionStepRow(AppSQLModel, table=True):
    __tablename__ = "instruction_steps"
    __table_args__ = (
        ForeignKeyConstraint(
            ["scene_id", "instruction_id"],
            ["instructions.scene_id", "instructions.id"],
            ondelete="CASCADE",
        ),
        Index("idx_steps_instruction", "scene_id", "instruction_id"),
    )

    scene_id: str = Field(primary_key=True)
    instruction_id: str = Field(primary_key=True)
    id: str = Field(primary_key=True)
    seq: int = Field(default=0)
    name: str = Field(default="")
    resource: str
    op: str
    params_json: str = Field(default="{}")
    duration: float | None = Field(default=None)
    timeout_s: float | None = Field(default=None)
    retry_json: str | None = Field(default=None)


class ResourceTypeRow(AppSQLModel, table=True):
    """资源类型（L1 业务原子命令语义层）：出厂种子导入，运行时数据库权威。"""

    __tablename__ = "resource_types"

    type_id: str = Field(primary_key=True)
    label: str = Field(default="")
    description: str = Field(default="")
    match_json: str = Field(default="{}")
    ops_json: str = Field(default="[]")
    sort_order: int = Field(default=0)
    updated_at: float
