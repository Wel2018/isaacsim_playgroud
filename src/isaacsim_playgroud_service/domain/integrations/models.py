"""集成中心的 Pydantic 模型。

字段与 ``ros2-arm-task-manager`` 管理面板的 YAML 导入契约严格对齐：
- 节点类型：``frontend/src/composables/nodeTypeYaml.ts`` 的 ``entrySchema``；
- 机器人资源：``frontend/src/composables/robotResourceYaml.ts`` 的
  ``modelDocumentSchema``（models + 紧凑 resources）。

枚举字面值必须与外部 ``frontend/src/types/workflow.ts``、
``frontend/src/types/robotResource.ts`` 保持一致，否则生成的 YAML 会被 Zod 拒绝。
"""

from __future__ import annotations

import re
import uuid
from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator

#: 外部要求规范小写 UUID（CANONICAL_UUID）。
CANONICAL_UUID_RE = re.compile(
    r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$"
)

# 与 ros2-arm-task-manager 前端枚举逐字对齐。
NODE_CATEGORIES = (
    "general",
    "perception",
    "manipulation",
    "navigation",
    "motion",
    "control",
    "legacy",
)
NODE_REQUEST_TYPES = ("ros2", "restful")
RESOURCE_BINDINGS = ("fixed", "required", "optional")
REST_METHODS = ("GET", "POST", "PUT", "PATCH", "DELETE")
ROS2_CALL_TYPES = ("service", "action", "topic", "topic_pub")
RESOURCE_KINDS = ("robot_arm", "agv", "eu_motor", "end_effector", "camera", "sensor")

NodeCategory = Literal[
    "general", "perception", "manipulation", "navigation", "motion", "control", "legacy"
]
NodeRequestType = Literal["ros2", "restful"]
ResourceBinding = Literal["fixed", "required", "optional"]
RestMethod = Literal["GET", "POST", "PUT", "PATCH", "DELETE"]
Ros2CallType = Literal["service", "action", "topic", "topic_pub"]
ResourceKind = Literal["robot_arm", "agv", "eu_motor", "end_effector", "camera", "sensor"]

#: 两份对外 YAML 的固定文件名（同时是 /configs 白名单内的既有文件）。
NODE_TYPES_FILENAME = "node-types.isaacsim.yaml"
ROBOT_RESOURCES_FILENAME = "robot-resources.isaacsim.yaml"
#: DB 权威导出的命令目录 / 资源类型文件（configs 下的生成物）。
ATOMIC_COMMANDS_FILENAME = "commands/atomic-commands.yaml"
RESOURCE_TYPES_FILENAME = "scenes/resource-types.yaml"

#: 生成预览支持的四类文档。
GENERATE_TARGETS = (
    "node_types",
    "robot_resources",
    "atomic_commands",
    "resource_types",
)


def new_uuid() -> str:
    """生成规范小写 UUID。"""
    return str(uuid.uuid4())


def ensure_canonical_uuid(value: str | None) -> str:
    """校验/补全 UUID；空值自动生成，非法值抛 ValueError。"""
    text = str(value or "").strip().lower()
    if not text:
        return new_uuid()
    if not CANONICAL_UUID_RE.fullmatch(text):
        raise ValueError(f"UUID 必须是规范的小写格式：{value!r}")
    return text


class NodeTypeFields(BaseModel):
    """节点类型的完整可编辑字段（与外部 YAML entry 一一对应）。"""

    uuid: str = ""
    name: str = Field(min_length=1)
    display_name: str = ""
    category: NodeCategory = "general"
    description: str = ""
    request_type: NodeRequestType = "restful"
    default_inputs: dict[str, Any] = Field(default_factory=dict)
    default_outputs: dict[str, Any] = Field(default_factory=dict)
    default_config: dict[str, Any] = Field(default_factory=dict)
    allowed_robots: list[str] = Field(default_factory=list)
    resource_kind: ResourceKind | None = None
    resource_binding: ResourceBinding = "fixed"
    endpoint_capability: str | None = None
    allowed_resources: list[str] = Field(default_factory=list)
    ros2_endpoint: str = ""
    ros2_service_interface: str = ""
    ros2_call_type: Ros2CallType = "service"
    rest_method: RestMethod = "POST"
    rest_url: str = ""
    rest_headers: dict[str, Any] = Field(default_factory=dict)
    is_active: bool = True
    #: 本地扩展字段：由哪个原子命令 kind 生成（不写入对外 YAML）。
    source_kind: str | None = None

    @field_validator("uuid")
    @classmethod
    def _valid_uuid(cls, value: str) -> str:
        return ensure_canonical_uuid(value)

    @field_validator("name", "display_name")
    @classmethod
    def _strip(cls, value: str) -> str:
        return value.strip()


class NodeTypeCreate(BaseModel):
    """新建节点类型；uuid 缺省时自动生成。"""

    uuid: str | None = None
    name: str = Field(min_length=1)
    display_name: str | None = None
    category: NodeCategory = "general"
    description: str = ""
    request_type: NodeRequestType = "restful"
    default_inputs: dict[str, Any] = Field(default_factory=dict)
    default_outputs: dict[str, Any] = Field(default_factory=dict)
    default_config: dict[str, Any] = Field(default_factory=dict)
    allowed_robots: list[str] = Field(default_factory=list)
    resource_kind: ResourceKind | None = None
    resource_binding: ResourceBinding = "fixed"
    endpoint_capability: str | None = None
    allowed_resources: list[str] = Field(default_factory=list)
    ros2_endpoint: str = ""
    ros2_service_interface: str = ""
    ros2_call_type: Ros2CallType = "service"
    rest_method: RestMethod = "POST"
    rest_url: str = ""
    rest_headers: dict[str, Any] = Field(default_factory=dict)
    is_active: bool = True
    source_kind: str | None = None

    def to_fields(self) -> NodeTypeFields:
        data = self.model_dump()
        data["uuid"] = ensure_canonical_uuid(self.uuid)
        if not (self.display_name or "").strip():
            data["display_name"] = self.name.strip()
        return NodeTypeFields.model_validate(data)


class NodeTypeUpdate(BaseModel):
    """节点类型局部更新；uuid/name 身份字段也允许改名（UUID 保持不变）。"""

    name: str | None = Field(default=None, min_length=1)
    display_name: str | None = None
    category: NodeCategory | None = None
    description: str | None = None
    request_type: NodeRequestType | None = None
    default_inputs: dict[str, Any] | None = None
    default_outputs: dict[str, Any] | None = None
    default_config: dict[str, Any] | None = None
    allowed_robots: list[str] | None = None
    resource_kind: ResourceKind | None = None
    resource_binding: ResourceBinding | None = None
    endpoint_capability: str | None = None
    allowed_resources: list[str] | None = None
    ros2_endpoint: str | None = None
    ros2_service_interface: str | None = None
    ros2_call_type: Ros2CallType | None = None
    rest_method: RestMethod | None = None
    rest_url: str | None = None
    rest_headers: dict[str, Any] | None = None
    is_active: bool | None = None
    source_kind: str | None = None


class NodeTypeGroup(BaseModel):
    """node-types YAML 顶层 group 元数据。"""

    name: str = Field(min_length=1)
    description: str = ""
    is_pinned: bool = False
    is_default: bool = False


class RobotResourceFields(BaseModel):
    """机器人资源实例（modelResourceSchema 紧凑形态）。"""

    uuid: str = ""
    code: str = Field(min_length=1)
    display_name: str = Field(min_length=1)
    model: str = Field(min_length=1)
    description: str = ""
    is_enabled: bool = True
    #: 逻辑端点名 -> 实际 REST 路径或 ROS2 端点字符串。
    endpoints: dict[str, str] = Field(default_factory=dict)

    @field_validator("uuid")
    @classmethod
    def _valid_uuid(cls, value: str) -> str:
        return ensure_canonical_uuid(value)

    @field_validator("code", "display_name", "model")
    @classmethod
    def _strip_required(cls, value: str) -> str:
        return value.strip()


class RobotResourceCreate(BaseModel):
    uuid: str | None = None
    code: str = Field(min_length=1)
    display_name: str = Field(min_length=1)
    model: str = Field(min_length=1)
    description: str = ""
    is_enabled: bool = True
    endpoints: dict[str, str] = Field(default_factory=dict)

    def to_fields(self) -> RobotResourceFields:
        data = self.model_dump()
        data["uuid"] = ensure_canonical_uuid(self.uuid)
        return RobotResourceFields.model_validate(data)


class RobotResourceUpdate(BaseModel):
    code: str | None = Field(default=None, min_length=1)
    display_name: str | None = Field(default=None, min_length=1)
    model: str | None = Field(default=None, min_length=1)
    description: str | None = None
    is_enabled: bool | None = None
    endpoints: dict[str, str] | None = None


class RobotResourceSyncRequest(BaseModel):
    """以场景配置为准，对账/同步集成中心机器人资源。

    - ``scene_id`` 缺省时自动选择最近配置过的场景；
    - ``on_extra`` 决定如何处理「集成中心存在、但场景 robot_arm 资源中不存在」
      的机械臂资源：停用（默认，安全可恢复）/ 删除 / 保留；
    - ``update_matched`` 用场景 label 刷新同 code 资源的显示名；
    - ``model`` 指定新建资源使用的型号；缺省取定义中第一个 robot_arm 型号。
    """

    scene_id: str | None = None
    on_extra: Literal["disable", "delete", "keep"] = "disable"
    update_matched: bool = True
    model: str | None = None


class RobotDefinition(BaseModel):
    """robot-resources YAML 的文档级元数据 + servers + models。

    servers/models 结构复杂且属于导入契约的一部分，整体以 JSON 文档编辑，
    生成时再做跨引用校验（能力引用的逻辑端点必须在 model.endpoints 中声明）。
    """

    name: str = ""
    description: str = ""
    definition_uuid: str | None = None
    servers: dict[str, Any] = Field(default_factory=dict)
    models: dict[str, Any] = Field(default_factory=dict)

    @field_validator("definition_uuid")
    @classmethod
    def _valid_definition_uuid(cls, value: str | None) -> str | None:
        if value is None or not str(value).strip():
            return None
        return ensure_canonical_uuid(value)


class AtomicCommandUpdate(BaseModel):
    """原子命令的可编辑展示/文档字段；kind 是与 Kit handler 绑定的稳定身份，不可改。"""

    display_name: str | None = None
    category: str | None = None
    description: str | None = None
    default_timeout_s: float | None = Field(default=None, gt=0.0)
    required: list[str] | None = None
    fields: dict[str, Any] | None = None
    param_fields: dict[str, Any] | None = None
    is_active: bool | None = None
    #: 保存后是否把字段默认值回填到引用该命令（直接或经 L1 操作）的已保存步骤。
    backfill_step_defaults: bool | None = None


class AtomicCommandCreate(BaseModel):
    """新增底层原子命令（L2）；kind 为稳定身份，创建后不可修改。"""

    kind: str = Field(min_length=1)
    display_name: str = ""
    category: str = ""
    description: str = ""
    default_timeout_s: float = Field(default=10.0, gt=0.0)
    required: list[str] = Field(default_factory=list)
    fields: dict[str, Any] = Field(default_factory=dict)
    param_fields: dict[str, Any] = Field(default_factory=dict)
    is_active: bool = True

    @field_validator("kind")
    @classmethod
    def _valid_kind(cls, value: str) -> str:
        text = value.strip()
        if not re.fullmatch(r"[a-z][a-z0-9_]*(?:\.[a-z0-9_]+)+", text):
            raise ValueError(
                "kind 必须是点分小写标识，形如 arm.move_pose（小写字母/数字/下划线，至少一段点分）"
            )
        return text

    @field_validator("display_name", "category", "description")
    @classmethod
    def _strip_text(cls, value: str) -> str:
        return value.strip()


class ResourceOpUpdate(BaseModel):
    """资源类型业务原子命令（L1 op）的可编辑字段；id/所属资源类型为稳定身份，不可改。"""

    label: str | None = None
    description: str | None = None
    params: list[dict[str, Any]] | None = None
    command: dict[str, Any] | None = None
    #: 保存后是否把参数默认值回填到使用该 L1 操作的已保存步骤。
    backfill_step_defaults: bool | None = None


class ResourceOpCreate(BaseModel):
    """新增业务原子命令（L1 op）；id 在所属资源类型内为稳定身份，创建后不可改。"""

    id: str = Field(min_length=1)
    label: str = ""
    description: str = ""
    params: list[dict[str, Any]] = Field(default_factory=list)
    command: dict[str, Any] = Field(default_factory=dict)

    @field_validator("id")
    @classmethod
    def _valid_op_id(cls, value: str) -> str:
        text = value.strip()
        if not re.fullmatch(r"[a-z][a-z0-9_]*", text):
            raise ValueError("操作 id 必须是小写字母开头的小写字母/数字/下划线组合")
        return text

    @field_validator("label", "description")
    @classmethod
    def _strip_op_text(cls, value: str) -> str:
        return value.strip()


class GenerateRequest(BaseModel):
    """生成 YAML 请求；targets 为空表示全部生成。"""

    targets: list[
        Literal["node_types", "robot_resources", "atomic_commands", "resource_types"]
    ] = Field(default_factory=lambda: list(GENERATE_TARGETS))
    write: bool = True


class GeneratedDocument(BaseModel):
    target: str
    filename: str
    count: int
    yaml: str
    path: str | None = None
    backup_path: str | None = None


class GenerateResponse(BaseModel):
    documents: list[GeneratedDocument]
