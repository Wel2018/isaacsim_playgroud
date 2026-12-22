"""场景、watch 资源、资源类型与操作指令的数据模型。"""

from __future__ import annotations

import re
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

SCENE_SCHEMA = "isaacsim-scene/v1"
RESOURCE_TYPES_SCHEMA = "isaacsim-resource-types/v1"
SCENE_ID_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")
IDENT_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:-]*")


def _check_ident(value: str, label: str) -> str:
    text = str(value or "").strip()
    if not IDENT_RE.fullmatch(text):
        raise ValueError(f"{label} 非法（仅允许字母、数字与 . _ - :）：{value!r}")
    return text


class MatchSpec(BaseModel):
    model_config = ConfigDict(extra="forbid")

    prim_name_patterns: list[str] = Field(default_factory=list)
    prim_types: list[str] = Field(default_factory=list)


class ParamSpec(BaseModel):
    """业务原子操作的单个参数定义（供网页动态生成表单）。"""

    model_config = ConfigDict(extra="forbid")

    id: str
    label: str = ""
    description: str = ""
    type: Literal["number", "string", "bool", "enum", "resource"] = "string"
    unit: str = ""
    default: Any = None
    min: float | None = None
    max: float | None = None
    enum: list[Any] = Field(default_factory=list)
    resource_type: str | None = None
    required: bool = False

    @field_validator("id")
    @classmethod
    def _check_id(cls, value: str) -> str:
        return _check_ident(value, "参数 id")


class AtomicOpSpec(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    label: str = ""
    description: str = ""
    params: list[ParamSpec] = Field(default_factory=list)
    command: dict[str, Any] = Field(default_factory=dict)

    @field_validator("id")
    @classmethod
    def _check_id(cls, value: str) -> str:
        return _check_ident(value, "原子操作 id")

    def param(self, name: str) -> ParamSpec | None:
        for item in self.params:
            if item.id == name:
                return item
        return None


class ResourceTypeSpec(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    label: str = ""
    description: str = ""
    match: MatchSpec = Field(default_factory=MatchSpec)
    ops: list[AtomicOpSpec] = Field(default_factory=list)

    @field_validator("id")
    @classmethod
    def _check_id(cls, value: str) -> str:
        return _check_ident(value, "资源类型 id")

    def op(self, op_id: str) -> AtomicOpSpec | None:
        for item in self.ops:
            if item.id == op_id:
                return item
        return None


class ResourceTypesResponse(BaseModel):
    schema_name: str = Field(alias="schema", default=RESOURCE_TYPES_SCHEMA)
    description: str = ""
    warning: str | None = None
    types: list[ResourceTypeSpec] = Field(default_factory=list)

    model_config = ConfigDict(populate_by_name=True)


class ResourceModel(BaseModel):
    """一个 watch 资源：从 USD Prim 中选出、赋予类型并赋能原子操作。"""

    model_config = ConfigDict(extra="forbid")

    id: str
    prim_path: str
    type: str
    label: str = ""
    ops: list[str] = Field(default_factory=list)
    position_hint: list[float] | None = None

    @field_validator("id")
    @classmethod
    def _check_id(cls, value: str) -> str:
        return _check_ident(value, "资源 id")

    @field_validator("prim_path")
    @classmethod
    def _check_prim_path(cls, value: str) -> str:
        text = str(value or "").strip()
        if not text.startswith("/"):
            raise ValueError(f"prim_path 必须以 / 开头：{value!r}")
        return text


class RetrySpec(BaseModel):
    model_config = ConfigDict(extra="forbid")

    max_attempts: int = Field(default=1, ge=1, le=5)
    backoff_s: float = Field(default=0.5, ge=0.0)


class InstructionStep(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    name: str = ""
    resource: str
    op: str
    params: dict[str, Any] = Field(default_factory=dict)
    duration: float | None = Field(default=None, ge=0.0)
    timeout_s: float | None = Field(default=None, gt=0.0)
    retry: RetrySpec | None = None

    @field_validator("id", "resource", "op")
    @classmethod
    def _check_fields(cls, value: str) -> str:
        return _check_ident(value, "步骤字段")


class InstructionModel(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    name: str = ""
    description: str = ""
    steps: list[InstructionStep] = Field(default_factory=list)

    @field_validator("id")
    @classmethod
    def _check_id(cls, value: str) -> str:
        return _check_ident(value, "指令 id")


class SceneConfigPayload(BaseModel):
    """场景配置（SQLite 持久化 / YAML 导入导出结构）。"""

    model_config = ConfigDict(populate_by_name=True)

    schema_name: str = Field(alias="schema", default=SCENE_SCHEMA)
    id: str | None = None
    name: str = ""
    description: str = ""
    usd: str = ""
    session_id: str = ""
    resources: list[ResourceModel] = Field(default_factory=list)
    instructions: list[InstructionModel] = Field(default_factory=list)

    @field_validator("schema_name")
    @classmethod
    def _check_schema(cls, value: str) -> str:
        if value != SCENE_SCHEMA:
            raise ValueError(f"不支持的场景配置 schema：{value}（需要 {SCENE_SCHEMA}）")
        return value

    @field_validator("session_id")
    @classmethod
    def _check_session_id(cls, value: str) -> str:
        text = str(value or "").strip()
        if text and not SCENE_ID_RE.fullmatch(text):
            raise ValueError(f"session_id 非法：{text!r}")
        return text


class SceneSummary(BaseModel):
    id: str
    name: str = ""
    description: str = ""
    usd: str
    configured: bool = False
    resources_count: int = 0
    instructions_count: int = 0
    session_id: str = ""
    size: int = 0
    updated_at: float = 0.0


class CandidateModel(BaseModel):
    prim_path: str
    name: str
    type: str = ""
    suggested_type: str = ""
    confidence: float = 0.0
    suggested_id: str = ""
    watched: bool = False
    resource_id: str = ""


class SceneDetail(SceneConfigPayload):
    usd_path: str = ""
    configured: bool = False
    tree: dict[str, Any] | None = None
    tree_error: str | None = None
    prim_count: int = 0
    truncated: bool = False
    candidates: list[CandidateModel] = Field(default_factory=list)
    resource_types: ResourceTypesResponse = Field(default_factory=ResourceTypesResponse)


class CompileRequest(BaseModel):
    """编译可选传入未保存的临时指令，供网页实时预览。"""

    model_config = ConfigDict(extra="forbid")

    instruction: InstructionModel | None = None


class CompileResponse(BaseModel):
    valid: bool
    errors: list[dict[str, str]] = Field(default_factory=list)
    warnings: list[dict[str, str]] = Field(default_factory=list)
    task_id: str = ""
    yaml: str = ""
    commands: list[dict[str, Any]] = Field(default_factory=list)
    plan: list[dict[str, Any]] = Field(default_factory=list)
    inputs: dict[str, Any] = Field(default_factory=dict)
    session_id: str = ""
